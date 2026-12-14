"""Point-in-time fundamentals.

Golden tests run on recorded EDGAR documents (tests/fixtures/sec, recorded by
jobs/record_sec_fixtures.py) and compare with the figures printed in each 10-K; the
revenue figures are the ones Lumina's golden tests use. Synthetic facts cover the timing
rules: availability boundaries, amendments and restatements.
"""

from __future__ import annotations

import gzip
import json
from datetime import UTC, date, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from praxis import calendar
from praxis.fundamentals import CompanyFacts, Snapshot, snapshot
from praxis.ingest.sec_facts import (
    SecData,
    SecError,
    facts_from_companyfacts,
    filings_from_submissions,
    header_url,
    ingest_company,
    parse_header,
)
from praxis.ingest.sec_index import (
    IndexEntry,
    business_days,
    index_url,
    parse_master_index,
    refresh,
)
from praxis.store.facts import Fact, FactStore, Filing, assumed_acceptance
from praxis.store.schema import connect

FIXTURES = Path(__file__).parent / "fixtures" / "sec"
APPLE, MICROSOFT, NVIDIA = "0000320193", "0000789019", "0001045810"
SINCE = date(2019, 1, 1)
NOW = datetime(2026, 12, 12, tzinfo=UTC)


@cache
def fixture(cik: str) -> dict[str, Any]:
    with gzip.open(FIXTURES / f"CIK{cik}.json.gz", "rt", encoding="utf-8") as fh:
        doc: dict[str, Any] = json.load(fh)
    return doc


@cache
def filings(cik: str) -> tuple[Filing, ...]:
    return tuple(filings_from_submissions(cik, [fixture(cik)["submissions"]], SINCE))


@cache
def facts(cik: str) -> tuple[Fact, ...]:
    by_accn = {f.accn: f for f in filings(cik)}
    out, extra = facts_from_companyfacts(cik, fixture(cik)["companyfacts"], by_accn, SINCE)
    assert extra == []  # every fact's filing is in the index
    return tuple(out)


def m(x: float | None) -> float | None:
    return None if x is None else round(x / 1e6, 1)


# --- golden figures from the 10-Ks ----------------------------------------------------

# Revenue, $ millions, fiscal years ending in 2021..2026 (as in Lumina's golden tests).
GOLDEN_REVENUE = {
    APPLE: [365_817, 394_328, 383_285, 391_035, 416_161, 478_834],
    MICROSOFT: [168_088, 198_270, 211_915, 245_122, 281_724, 331_839],
    NVIDIA: [16_675, 26_914, 26_974, 60_922, 130_497, 215_938],
}

# One fiscal year each: operating income, net income, operating cash flow, total assets
# and shareholders' equity at year end, $ millions.
GOLDEN_YEAR = {
    APPLE: (date(2024, 9, 28), 123_216, 93_736, 118_254, 364_980, 56_950),
    MICROSOFT: (date(2024, 6, 30), 109_433, 88_136, 118_548, 512_163, 268_477),
    NVIDIA: (date(2025, 1, 26), 81_453, 72_880, 64_089, 111_601, 79_327),
}


@pytest.mark.parametrize("cik", list(GOLDEN_REVENUE))
def test_golden_revenue(cik: str) -> None:
    s = snapshot(facts(cik), NOW)
    recent = [a for a in s.annual if a.period_end.year >= 2021]
    assert [m(a.revenue) for a in recent] == GOLDEN_REVENUE[cik]


@pytest.mark.parametrize("cik", list(GOLDEN_YEAR))
def test_golden_income_cash_flow_and_balance_sheet(cik: str) -> None:
    end, op_income, net_income, cfo, assets, equity = GOLDEN_YEAR[cik]
    year = snapshot(facts(cik), NOW).year(end)
    assert year is not None
    assert (m(year.operating_income), m(year.net_income), m(year.operating_cash_flow)) == (
        op_income, net_income, cfo,
    )  # fmt: skip
    assert (m(year.total_assets), m(year.total_equity)) == (assets, equity)


def test_golden_latest_balance_sheet_debt() -> None:
    # Total debt at the latest balance-sheet date, as in Lumina's golden tests.
    apple = snapshot(facts(APPLE), NOW)
    assert (apple.balance_date, m(apple.total_debt)) == (date(2026, 9, 26), 80_111)
    msft = snapshot(facts(MICROSOFT), NOW)
    assert (msft.balance_date, m(msft.total_debt)) == (date(2026, 9, 30), 35_481)


# --- availability of real filings ------------------------------------------------------


def test_apple_10k_counts_from_the_next_session() -> None:
    # FY2024 10-K accepted 2024-11-01 06:01:36 New York time, before that day's close.
    tenk = next(f for f in filings(APPLE) if f.accn == "0000320193-24-000123")
    assert tenk.accepted_at == datetime(2024, 11, 1, 10, 1, 36, tzinfo=UTC)
    close = calendar.session_close(date(2024, 11, 1))
    assert tenk.available_at == close
    before = snapshot(facts(APPLE), close - timedelta(seconds=1)).latest
    after = snapshot(facts(APPLE), close).latest
    assert before is not None
    assert after is not None
    assert before.period_end == date(2023, 9, 30)
    assert after.period_end == date(2024, 9, 28)
    assert m(after.revenue) == 391_035


def test_apple_after_close_10q_counts_from_the_session_after_next() -> None:
    # Q3 FY2024 10-Q accepted Thursday 2024-08-01 at 18:03 New York time, after the close:
    # first usable at Friday's close, so it trades from Monday 2024-08-05.
    q = next(f for f in filings(APPLE) if f.accn == "0000320193-24-000081")
    assert q.available_at == calendar.session_close(date(2024, 8, 2))
    friday_close = calendar.session_close(date(2024, 8, 2))
    assert snapshot(facts(APPLE), friday_close - timedelta(seconds=1)).balance_date == date(
        2024, 3, 30
    )
    assert snapshot(facts(APPLE), friday_close).balance_date == date(2024, 6, 29)


@pytest.mark.parametrize("cik", [APPLE, MICROSOFT, NVIDIA])
def test_header_times_agree_with_the_index(cik: str) -> None:
    """EDGAR's index gives acceptance in UTC; headers give it in New York time."""
    by_accn = {f.accn: f for f in filings(cik)}
    headers = fixture(cik)["headers"]
    assert headers
    for accn, text in headers.items():
        accepted, sic = parse_header(text)
        assert accepted == by_accn[accn].accepted_at
        assert sic is not None


def test_no_fact_is_visible_before_its_filing() -> None:
    for cik in (APPLE, MICROSOFT, NVIDIA):
        for f in facts(cik):
            accepted = next(x for x in filings(cik) if x.accn == f.accn).accepted_at
            assert f.available_at > accepted


# --- synthetic timing cases -----------------------------------------------------------


def filing(accn: str, form: str, accepted: datetime) -> Filing:
    return Filing(accn, "1", form, accepted.date(), None, accepted, "edgar")


def fact(
    f: Filing,
    tag: str,
    val: float,
    end: date,
    start: date | None = None,
) -> Fact:
    return Fact(
        "us-gaap", tag, "USD", start, end, val, None, None, f.form, f.filed, f.accn, f.available_at
    )


def annual_revenue(f: Filing, val: float, end: date) -> Fact:
    return fact(f, "Revenues", val, end, start=end - timedelta(days=364))


FY = date(2023, 12, 31)
ORIGINAL = filing("o", "10-K", datetime(2024, 2, 20, 15, 0, tzinfo=UTC))  # 10:00 New York
AMENDED = filing("a", "10-K/A", datetime(2024, 4, 2, 22, 0, tzinfo=UTC))  # 18:00, after close
NEXT_YEAR = filing("n", "10-K", datetime(2025, 2, 18, 15, 0, tzinfo=UTC))
FY2 = date(2024, 12, 31)


def revenue_at(xs: list[Fact], t: datetime, end: date = FY) -> float | None:
    year = snapshot(xs, t).year(end)
    return year.revenue if year else None


def test_original_and_amendment_each_side_of_their_boundaries() -> None:
    xs = [annual_revenue(ORIGINAL, 100.0, FY), annual_revenue(AMENDED, 110.0, FY)]
    o, a = ORIGINAL.available_at, AMENDED.available_at
    assert o == calendar.session_close(date(2024, 2, 20))
    assert a == calendar.session_close(date(2024, 4, 3))  # accepted after close on 4/2
    tick = timedelta(seconds=1)
    assert revenue_at(xs, o - tick) is None
    assert revenue_at(xs, o) == 100.0
    assert revenue_at(xs, a - tick) == 100.0
    assert revenue_at(xs, a) == 110.0


def test_a_restated_comparative_wins_only_once_available() -> None:
    xs = [
        annual_revenue(ORIGINAL, 100.0, FY),
        annual_revenue(NEXT_YEAR, 95.0, FY),  # restated as a comparative a year later
        annual_revenue(NEXT_YEAR, 120.0, FY2),
    ]
    n = NEXT_YEAR.available_at
    assert revenue_at(xs, n - timedelta(seconds=1)) == 100.0
    assert revenue_at(xs, n) == 95.0
    latest = snapshot(xs, n).latest
    assert latest is not None
    assert latest.period_end == FY2


def test_missing_is_missing_not_zero() -> None:
    xs = [annual_revenue(ORIGINAL, 100.0, FY)]
    year = snapshot(xs, NOW).year(FY)
    assert year is not None
    assert (year.gross_profit, year.operating_income, year.net_income) == (None, None, None)


def test_gross_profit_from_cost_of_revenue_when_not_reported() -> None:
    start = FY - timedelta(days=364)
    xs = [
        annual_revenue(ORIGINAL, 100.0, FY),
        fact(ORIGINAL, "CostOfRevenue", 60.0, FY, start),
    ]
    year = snapshot(xs, NOW).year(FY)
    assert year is not None
    assert year.gross_profit == 40.0


def test_quarterly_rows_do_not_count_as_annual() -> None:
    q = filing("q", "10-Q", datetime(2024, 5, 1, 15, 0, tzinfo=UTC))
    xs = [fact(q, "Revenues", 30.0, date(2024, 3, 31), start=date(2024, 1, 1))]
    assert snapshot(xs, NOW).annual == ()


def test_fiscal_year_end_change_keeps_the_later_period() -> None:
    xs = [
        annual_revenue(ORIGINAL, 100.0, FY),
        annual_revenue(NEXT_YEAR, 105.0, FY + timedelta(days=200)),
    ]
    assert [a.period_end for a in snapshot(xs, NOW).annual] == [FY + timedelta(days=200)]


def test_a_fact_missing_from_the_index_is_dated_at_the_latest_acceptance() -> None:
    doc = {
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            {"start": "2023-01-01", "end": "2023-12-31", "val": 5, "form": "10-K",
                             "filed": "2024-02-20", "accn": "missing"},
                        ]
                    }
                }
            }
        }
    }  # fmt: skip
    out, extra = facts_from_companyfacts("1", doc, {}, SINCE)
    assert [e.acceptance_source for e in extra] == ["filed_date"]
    # 17:30 New York time on the filing date: after the close, so the next session's close.
    assert assumed_acceptance(date(2024, 2, 20)) == datetime(2024, 2, 20, 22, 30, tzinfo=UTC)
    assert out[0].available_at == calendar.session_close(date(2024, 2, 21))


def test_company_facts_cache_matches_a_fresh_snapshot() -> None:
    cf = CompanyFacts(facts(APPLE))
    for t in [
        calendar.session_close(date(2020, 1, 31)),
        calendar.session_close(date(2024, 11, 1)),
        calendar.session_close(date(2024, 11, 4)),
        NOW,
    ]:
        assert cf.snapshot(t) == snapshot(facts(APPLE), t)


# --- store and ingest -------------------------------------------------------------------


def test_store_filters_by_availability() -> None:
    store = FactStore(connect(":memory:"))
    store.write_filings([ORIGINAL, AMENDED], NOW)
    store.write_facts(
        "1", [annual_revenue(ORIGINAL, 100.0, FY), annual_revenue(AMENDED, 110.0, FY)]
    )
    mid = AMENDED.available_at - timedelta(seconds=1)
    assert [f.val for f in store.facts("1", mid)] == [100.0]
    assert [f.accn for f in store.filings("1", mid)] == ["o"]
    assert len(store.facts("1")) == 2


class FixtureFetch:
    """Serves the recorded documents at their EDGAR URLs."""

    def __init__(self, cik: str):
        self.cik = cik
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        doc = fixture(self.cik)
        if url.endswith(f"/submissions/CIK{self.cik}.json"):
            return json.dumps(doc["submissions"]).encode()
        if url.endswith(f"/companyfacts/CIK{self.cik}.json"):
            return json.dumps(doc["companyfacts"]).encode()
        for accn, text in doc["headers"].items():
            if url == header_url(self.cik, accn):
                return str(text).encode("latin-1")
        raise AssertionError(f"unexpected URL {url}")


def test_ingest_round_trip_matches_direct_parsing() -> None:
    store = FactStore(connect(":memory:"))
    fetch = FixtureFetch(APPLE)
    stats = ingest_company(SecData(fetch), store, APPLE, SINCE)
    assert stats["dated_from_filing_date"] == 0
    assert stats["sic_headers"] == len(fixture(APPLE)["headers"])
    stored: Snapshot = snapshot(store.facts(APPLE, NOW), NOW)
    assert stored == snapshot(facts(APPLE), NOW)
    assert {sic for _, sic in store.sic_history(APPLE)} == {3571}


def test_a_second_ingest_reads_no_filing_header_again() -> None:
    store = FactStore(connect(":memory:"))
    ingest_company(SecData(FixtureFetch(APPLE)), store, APPLE, SINCE)
    again = FixtureFetch(APPLE)
    ingest_company(SecData(again), store, APPLE, SINCE)
    assert not [u for u in again.urls if u.endswith(".hdr.sgml")]
    assert {sic for _, sic in store.sic_history(APPLE)} == {3571}


# --- daily index refresh ------------------------------------------------------------------


def master_index(rows: list[tuple[str, str, str]]) -> bytes:
    head = (
        "Description:           Daily Index of EDGAR Dissemination Feed\n"
        "CIK|Company Name|Form Type|Date Filed|File Name\n" + "-" * 80 + "\n"
    )
    body = "".join(
        f"{int(cik)}|SOME CO|{form}|20261104|edgar/data/{int(cik)}/{accn}.txt\n"
        for cik, form, accn in rows
    )
    return (head + body).encode("latin-1")


def test_the_daily_index_is_parsed() -> None:
    entries = parse_master_index(
        master_index([(APPLE, "10-Q", "0000320193-26-000101"), ("12", "8-K", "x-1")]).decode()
    )
    assert entries == [
        IndexEntry(APPLE, "10-Q", date(2026, 11, 4), "0000320193-26-000101"),
        IndexEntry("0000000012", "8-K", date(2026, 11, 4), "x-1"),
    ]
    assert index_url(date(2026, 11, 4)).endswith("/2026/QTR4/master.20261104.idx")
    # Weekdays only, ending on (and including) the given day.
    assert business_days(date(2026, 11, 9), 3) == [
        date(2026, 11, 5), date(2026, 11, 6), date(2026, 11, 9)
    ]  # fmt: skip


def test_refresh_re_ingests_only_companies_with_unstored_reports() -> None:
    store = FactStore(connect(":memory:"))
    ingest_company(SecData(FixtureFetch(APPLE)), store, APPLE, SINCE)
    stored = sorted(store.accessions_with_facts())[0]

    class IndexFetch(FixtureFetch):
        def __init__(self, indexes: dict[str, bytes]):
            super().__init__(APPLE)
            self.indexes = indexes

        def __call__(self, url: str) -> bytes:
            if url.endswith("/QTR4/index.json"):
                self.urls.append(url)
                names = [{"name": u.rsplit("/", 1)[-1]} for u in self.indexes]
                return json.dumps({"directory": {"item": names}}).encode()
            if "/daily-index/" in url:
                self.urls.append(url)
                if url not in self.indexes:
                    raise SecError(f"HTTP 403 for {url}")  # what EDGAR sends
                return self.indexes[url]
            return super().__call__(url)

    monday, tuesday = date(2026, 11, 2), date(2026, 11, 3)
    unchanged = IndexFetch({
        index_url(monday): master_index([(APPLE, "10-Q", stored), (MICROSOFT, "8-K", "m-1")]),
    })  # fmt: skip
    stats = refresh(SecData(unchanged), store, {APPLE}, tuesday, 2, SINCE)
    # Tuesday's index is not posted yet: skipped, not fetched, and counted.
    assert stats == {"reports": 1, "companies": 0, "unposted_days": 1}
    assert not [u for u in unchanged.urls if u.endswith(f"{tuesday:%Y%m%d}.idx")]
    assert all("/daily-index/" in u for u in unchanged.urls)  # nothing else was fetched

    new = IndexFetch({
        index_url(tuesday): master_index(
            [(APPLE, "10-Q", "0000320193-26-000101"), (MICROSOFT, "10-Q", "m-2")]
        ),
    })  # fmt: skip
    stats = refresh(SecData(new), store, {APPLE}, tuesday, 2, SINCE)
    assert stats == {"reports": 1, "companies": 1, "unposted_days": 1}  # Microsoft: not ours

    class ListedButRefused(IndexFetch):
        def __call__(self, url: str) -> bytes:
            if url.endswith(f"{monday:%Y%m%d}.idx"):
                raise SecError(f"HTTP 403 for {url}")
            return super().__call__(url)

    with pytest.raises(SecError, match="HTTP 403"):  # listed, so a refusal is an error
        refresh(
            SecData(ListedButRefused({index_url(monday): b""})), store, {APPLE}, tuesday, 2, SINCE
        )
    assert any(u.endswith(f"/companyfacts/CIK{APPLE}.json") for u in new.urls)
