"""Fund data: parsing, availability, revisions, the leverage table and the saved copies."""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from praxis import calendar
from praxis.funds import direxion, edgar, leverage, nport, proshares, snapshots
from praxis.funds.fund_day import (
    AvailabilitySource,
    FundDay,
    FundVersion,
    assets_error,
    missing_sessions,
)
from praxis.store.funds import FundStore, MissingFundDataError
from praxis.store.schema import connect
from praxis.timeutil import LookAheadError

HEAD = ",".join(proshares.COLUMNS)
NOW = datetime(2026, 12, 23, 6, tzinfo=UTC)


def history(*rows: str) -> bytes:
    return "\n".join([HEAD, *rows]).encode()


def row(day: str, nav: float, thousands: float, assets: float, ticker: str = "TQQQ") -> str:
    return f"{day},Some Fund,{ticker},{nav},1,0,0,{thousands},{assets}"


# --- leverage ---------------------------------------------------------------------------


def test_multipliers_match_the_formula() -> None:
    assert [leverage.multiplier(x) for x in (3, 2, -1, -2, -3)] == [6, 2, 2, 6, 12]


def test_the_table_holds_the_planned_funds() -> None:
    day = date(2023, 12, 29)
    only = frozenset({"proshares"})
    for traded, want in {
        "QQQ": {"TQQQ": 3, "QLD": 2, "PSQ": -1, "QID": -2, "SQQQ": -3},
        "SPY": {"UPRO": 3, "SSO": 2, "SH": -1, "SDS": -2, "SPXU": -3},
        "IWM": {"URTY": 3, "UWM": 2, "RWM": -1, "TWM": -2, "SRTY": -3},
        "DIA": {"UDOW": 3, "DDM": 2, "DOG": -1, "DXD": -2, "SDOW": -3},
        "MDY": {"UMDD": 3, "MVV": 2, "MYY": -1, "MZZ": -2, "SMDD": -3},
    }.items():
        assert {t.ticker: t.leverage for t in leverage.funds_for(traded, day, only)} == want
    both = leverage.funds_for("SPY", day, frozenset({"proshares", "direxion"}))
    assert {t.ticker for t in both} >= {"SPXL", "SPXS"}
    assert len(both) == 7


def test_soxl_counts_for_soxx_only_after_its_index_changed() -> None:
    issuers = frozenset({"direxion"})
    with pytest.raises(leverage.NoTermsError):
        leverage.funds_for("SOXX", date(2021, 8, 24), issuers)
    assert [t.ticker for t in leverage.funds_for("SOXX", date(2021, 8, 25), issuers)] == [
        "SOXL",
        "SOXS",
    ]
    assert leverage.terms_on("SOXL", date(2023, 11, 2)).index == "ICE Semiconductor"
    assert leverage.terms_on("SOXL", date(2023, 11, 3)).index == "NYSE Semiconductor"


def test_a_day_outside_the_table_raises() -> None:
    with pytest.raises(leverage.NoTermsError):
        leverage.terms_on("TQQQ", date(2014, 12, 31))
    with pytest.raises(leverage.NoTermsError):
        leverage.terms_on("SPY", date(2020, 1, 2))


def test_overlapping_rows_are_refused() -> None:
    head = "ticker,issuer,cik,series_id,index,traded,leverage,start,end\n"
    good = "A,x,1,S1,I,T,3,2015-01-01,2019-12-31\nA,x,1,S1,I,T,2,2020-01-01,\n"
    assert len(leverage.parse_table(head + good)) == 2
    with pytest.raises(ValueError, match="overlapping"):
        leverage.parse_table(head + good.replace("2019-12-31", "2020-01-01"))
    with pytest.raises(ValueError, match="overlapping"):
        leverage.parse_table(head + good.replace("2019-12-31", ""))


# --- ProShares --------------------------------------------------------------------------


def test_history_is_read_oldest_first_in_plain_units() -> None:
    days = proshares.parse_history(
        "TQQQ",
        history(
            row("12/21/2026", 54.2386, 654350, 35491027910),
            row("12/18/2026", 53.8372, 644600, 34703459120),
        ),
    )
    assert [d.session for d in days] == [date(2026, 12, 18), date(2026, 12, 21)]
    assert days[1].shares == 654_350_000
    assert days[1].assets == 35_491_027_910
    assert assets_error(days[1]) < 1e-6


def test_rows_before_the_sample_are_skipped_even_if_bad() -> None:
    body = history(row("12/01/2015", 10, 1, 10000), row("08/27/2010", 10, 0, 0))
    assert [d.session for d in proshares.parse_history("TQQQ", body)] == [date(2015, 12, 1)]


@pytest.mark.parametrize(
    "bad",
    [
        history(row("12/21/2026", 54, 1, 54000, ticker="SQQQ")),
        history(row("12/19/2026", 54, 1, 54000)),  # a Saturday
        history(row("12/21/2026", 54, 1, 0)),
        history(row("12/21/2026", float("nan"), 1, 54000)),
        history(row("12/21/2026", 54, 1, 54000), row("12/21/2026", 54, 1, 54000)),
        history("12/21/2026,Some Fund,TQQQ,n/a,1,0,0,1,54000"),
        history("12/21/2026,Some Fund,TQQQ"),
        history(row("12/21/2026", 54, 1, 54000) + ",extra"),
        history(),
        b"<html>Not found</html>",
    ],
)
def test_an_unexpected_file_raises(bad: bytes) -> None:
    with pytest.raises(proshares.ProSharesError):
        proshares.parse_history("TQQQ", bad)


def test_missing_sessions_are_grouped_into_runs() -> None:
    # 25 December 2026 is a holiday, so it is not missing.
    have = [date(2026, 12, 21), date(2026, 12, 24)]
    runs = missing_sessions(have, date(2026, 12, 21), date(2026, 12, 30))
    assert runs == [
        [date(2026, 12, 22), date(2026, 12, 23)],
        [date(2026, 12, 28), date(2026, 12, 29), date(2026, 12, 30)],
    ]


# --- Direxion ---------------------------------------------------------------------------

PUBLISHED = datetime(2026, 12, 22, 10, 0, 51, tzinfo=UTC)


def holdings(*rows: tuple[str, str, str], shares: str = "1000", ticker: str = "SPXS") -> bytes:
    cols = ",".join(f'"{c}"' for c in direxion.COLUMNS)
    lines = ["Direxion Daily S&P 500 Bear 3X ETF", ticker, f"Shares Outstanding:{shares}", "", ""]
    lines.append(cols)
    for day, value, percent in rows:
        lines.append(f'"{day} 12:00:00 AM","{ticker}","","CASH","1","1","{value}","X","{percent}"')
    return "\n".join(lines).encode()


def test_direxion_assets_belong_to_the_close_before_the_trade_date() -> None:
    body = holdings(("12/22/2026", "50000", "50"), ("12/22/2026", "-250000", "-250"),
                    ("12/22/2026", "3", "0.0029"))  # fmt: skip
    day = direxion.parse_holdings("SPXS", body, PUBLISHED)
    assert (day.session, day.assets, day.nav) == (date(2026, 12, 21), 100_000, 100)


def test_direxion_files_that_make_no_sense_raise() -> None:
    fine = ("12/22/2026", "50000", "50")
    for body in (
        holdings(fine, ("12/22/2026", "50000", "40")),  # two different totals
        holdings(fine, ("12/21/2026", "50000", "50")),
        holdings(fine, ticker="TZA"),
        holdings(fine, shares="n/a"),
        holdings(("12/19/2026", "50000", "50")),  # a Saturday
        holdings(fine) + b'\n"12/22/2026 12:00:00 AM","SPXS","","","CASH","1"',
        holdings(fine).rstrip(b"\n") + b',"extra"',
        holdings(),
        b"<html>Just a moment...</html>",
    ):
        with pytest.raises(direxion.DirexionError):
            direxion.parse_holdings("SPXS", body, PUBLISHED)
    with pytest.raises(direxion.DirexionError, match="before the"):
        direxion.parse_holdings("SPXS", holdings(fine), datetime(2026, 12, 21, 20, tzinfo=UTC))


# --- EDGAR ------------------------------------------------------------------------------

SERIES = "S000022767"
FOLDER = "https://www.sec.gov/Archives/edgar/data/1424958/x"


def filing(assets: str = "962000000.5", report: str = "2019-10-31", series: str = SERIES,
           accepted: str = "20191226123944") -> str:  # fmt: skip
    return (
        f"<SEC-HEADER>\n<ACCEPTANCE-DATETIME>{accepted}\n</SEC-HEADER>\n<XML>\n"
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<edgarSubmission xmlns="http://www.sec.gov/edgar/nport"><formData><genInfo>'
        f"<seriesId>{series}</seriesId><repPdEnd>2020-10-31</repPdEnd>"
        f"<repPdDate>{report}</repPdDate></genInfo><fundInfo><totAssets>9</totAssets>"
        f"<netAssets>{assets}</netAssets></fundInfo></formData></edgarSubmission>\n</XML>"
    )


def entry(accession: str, form: str, filed: str) -> str:
    return (
        f"<entry><content><accession-number>{accession}</accession-number>"
        f"<filing-date>{filed}</filing-date><filing-href>{FOLDER}/{accession}-index.htm"
        f"</filing-href><filing-type>{form}</filing-type></content></entry>"
    )


def test_filings_are_listed_across_pages_and_other_forms_dropped() -> None:
    first = [entry(f"a-{i:03}", "NPORT-P", "2020-03-30") for i in range(100)]
    second = [entry("b-1", "NPORT-P/A", "2019-12-26"), entry("b-2", "NPORT-PX", "2019-12-26")]

    def fetch(url: str) -> bytes:
        return ("<feed>" + "".join(first if "start=0&" in url else second) + "</feed>").encode()

    refs = edgar.series_filings(fetch, SERIES, "NPORT-P")
    assert len(refs) == 101
    assert (refs[0].accession, refs[0].form) == ("b-1", "NPORT-P/A")
    assert refs[0].text_url == f"{FOLDER}/b-1.txt"


def test_a_missing_filing_list_raises() -> None:
    with pytest.raises(edgar.EdgarError):
        edgar.series_filings(lambda _: b"<html>No matching series</html>", SERIES, "NPORT-P")


def test_acceptance_time_is_new_york_time_in_both_seasons() -> None:
    winter = edgar.accepted_at("<ACCEPTANCE-DATETIME>20191226123944")
    summer = edgar.accepted_at("<ACCEPTANCE-DATETIME>20260928121737")
    assert winter == datetime(2019, 12, 26, 17, 39, 44, tzinfo=UTC)
    assert summer == datetime(2026, 9, 28, 16, 17, 37, tzinfo=UTC)
    with pytest.raises(edgar.EdgarError):
        edgar.accepted_at("<SEC-HEADER>")


REF = edgar.FilingRef("b-1", "NPORT-P", date(2019, 12, 26), f"{FOLDER}/b-1.txt")


def test_a_report_takes_its_date_and_net_assets_from_the_right_fields() -> None:
    r = nport.parse_report("SPXL", SERIES, REF, filing())
    assert (r.report_date, r.net_assets) == (date(2019, 10, 31), 962_000_000.5)
    assert r.available_at == datetime(2019, 12, 26, 17, 39, 44, tzinfo=UTC)


@pytest.mark.parametrize(
    "text",
    [
        filing(series="S000000001"),
        filing(assets="0"),
        filing(assets=""),
        filing(report="2020-10-31"),  # a period that ends after the filing
        "<ACCEPTANCE-DATETIME>20191226123944",
    ],
)
def test_a_report_that_makes_no_sense_raises(text: str) -> None:
    with pytest.raises(edgar.EdgarError):
        nport.parse_report("SPXL", SERIES, REF, text)


def test_one_bad_filing_does_not_lose_the_others() -> None:
    listing = "".join(entry(a, "NPORT-P", "2019-12-26") for a in ("ok", "gone", "bad", "old"))

    def fetch(url: str) -> bytes:
        if "browse-edgar" in url:
            return f"<feed>{listing}</feed>".encode()
        if "gone" in url:
            raise edgar.EdgarError("HTTP 504")
        assert "old" not in url  # already stored
        return filing(assets="n/a" if "bad" in url else "5").encode()

    reports, problems = nport.fund_reports(fetch, "SPXL", SERIES, frozenset({"old"}))
    assert [r.accession for r in reports] == ["ok"]
    assert sorted(p.split(":")[0] for p in problems) == ["SPXL bad", "SPXL gone"]


# --- store ------------------------------------------------------------------------------


@pytest.fixture
def store() -> FundStore:
    return FundStore(connect(":memory:"))


S = date(2023, 5, 1)  # a Monday
OPEN_1 = calendar.session_open(date(2023, 5, 2))
OPEN_2 = calendar.session_open(date(2023, 5, 3))
SECOND = timedelta(seconds=1)


def version(assets: float, seen_at: datetime, how: AvailabilitySource) -> FundVersion:
    return FundVersion(FundDay("TQQQ", S, 10.0, assets / 10, assets, "proshares"), seen_at, how)


def test_an_unproven_day_waits_as_long_as_the_study_says(store: FundStore) -> None:
    store.replace_days([version(100.0, NOW, "assumed")])
    for lag, since in ((1, OPEN_1), (2, OPEN_2)):
        assert store.assets("TQQQ", S, since, assumed_lag=lag) == 100.0
        with pytest.raises(LookAheadError):
            store.assets("TQQQ", S, since - SECOND, assumed_lag=lag)
        with pytest.raises(LookAheadError):
            store.assets("TQQQ", S, since - timedelta(microseconds=1), assumed_lag=lag)
    with pytest.raises(ValueError, match="next session"):
        store.assets("TQQQ", S, NOW, assumed_lag=0)
    with pytest.raises(MissingFundDataError):
        store.assets("TQQQ", date(2023, 5, 2), NOW, assumed_lag=1)
    with pytest.raises(ValueError, match="naive"):
        store.assets("TQQQ", S, datetime(2023, 5, 2, 20), assumed_lag=1)


def test_a_day_seen_late_is_not_readable_at_that_days_decision(store: FundStore) -> None:
    # Monday's row was missing from an earlier copy and first seen on Tuesday at 16:00.
    seen = OPEN_1 + timedelta(hours=6, minutes=30)
    store.replace_days([version(100.0, seen, "observed")])
    decision = OPEN_1 + timedelta(hours=6)
    for lag in (1, 2):
        with pytest.raises(LookAheadError):
            store.assets("TQQQ", S, decision, assumed_lag=lag)
        assert store.assets("TQQQ", S, seen, assumed_lag=lag) == 100.0


def test_a_fetch_before_the_next_open_proves_a_day_was_public(store: FundStore) -> None:
    seen = calendar.session_close(S) + timedelta(hours=7)
    store.replace_days([version(100.0, seen, "assumed")])
    assert store.assets("TQQQ", S, seen, assumed_lag=2) == 100.0


def test_a_correction_never_reaches_back_in_time(store: FundStore) -> None:
    fixed = OPEN_2 + timedelta(hours=1)
    undone = fixed + timedelta(days=1)
    versions = [
        version(100.0, OPEN_1, "observed"),
        version(101.0, fixed, "observed"),
        version(100.0, undone, "observed"),
    ]
    assert store.replace_days(versions) == 3
    assert store.replace_days(versions) == 0
    for at, want in (
        (OPEN_1, 100.0),
        (fixed - SECOND, 100.0),
        (fixed, 101.0),
        (undone - SECOND, 101.0),
        (undone, 100.0),
    ):
        assert store.assets("TQQQ", S, at, assumed_lag=1) == want
    # What was stored can't change or vanish.
    with pytest.raises(ValueError, match="would change"):
        store.replace_days(versions[1:])
    assert store.assets("TQQQ", S, fixed, assumed_lag=1) == 101.0


def report(accession: str, report_date: date, assets: float, at: datetime) -> nport.FundReport:
    return nport.FundReport(accession, "SPXL", SERIES, "NPORT-P", report_date, assets, at)


def test_no_filing_is_readable_before_its_acceptance(store: FundStore) -> None:
    first = datetime(2019, 12, 26, 17, 39, 44, tzinfo=UTC)
    second = datetime(2020, 3, 30, 15, tzinfo=UTC)
    amended = datetime(2020, 4, 10, 15, tzinfo=UTC)
    reports = [
        report("a", date(2019, 10, 31), 1.0, first),
        report("b", date(2020, 1, 31), 2.0, second),
        report("c", date(2020, 1, 31), 3.0, amended),
    ]
    assert store.write_reports(reports, NOW) == 3
    assert store.write_reports(reports, NOW) == 0
    with pytest.raises(MissingFundDataError):
        store.latest_report("SPXL", first - SECOND)
    assert store.latest_report("SPXL", first).accession == "a"
    assert store.latest_report("SPXL", second - SECOND).accession == "a"
    assert store.latest_report("SPXL", second).net_assets == 2.0
    assert store.latest_report("SPXL", amended - SECOND).net_assets == 2.0
    assert store.latest_report("SPXL", amended) == reports[2]
    with pytest.raises(ValueError, match="differs"):
        store.write_reports([report("a", date(2019, 10, 31), 9.0, first)], NOW)


# --- saved copies -----------------------------------------------------------------------


class Site:
    """The fund sites, one version of each file at a time."""

    def __init__(self) -> None:
        self.files: dict[str, snapshots.Download] = {}

    def put(self, ticker: str, body: bytes, at: datetime | None) -> None:
        self.files[ticker] = snapshots.Download(body, at)

    def __call__(self, url: str) -> snapshots.Download:
        for ticker, got in self.files.items():
            if ticker in url:
                return got
        raise snapshots.SnapshotError(f"HTTP 404 for {url}")


FILES = [("proshares", "TQQQ"), ("proshares", "SQQQ")]


def test_only_changed_files_are_saved_and_every_fetch_is_logged(tmp_path: Path) -> None:
    site = Site()
    evening = datetime(2026, 12, 22, 2, 50, tzinfo=UTC)
    old = row("12/18/2026", 10, 1, 10000)
    site.put("TQQQ", history(row("12/21/2026", 10, 2, 20000), old), evening)
    first, problems = snapshots.record(tmp_path, FILES, site, now=lambda: evening)
    assert [c.ticker for c in first] == ["TQQQ"]
    assert len(problems) == 1
    assert problems[0].startswith("SQQQ: HTTP 404")

    again, _ = snapshots.record(tmp_path, FILES[:1], site, now=lambda: NOW)
    assert again[0].path == first[0].path
    assert len(snapshots.read_log(tmp_path)) == 2
    assert len(list(tmp_path.rglob("*.gz"))) == 1

    # The next evening adds a row and quietly changes an older one.
    later = evening + timedelta(days=1)
    changed = [row("12/22/2026", 10, 3, 30000), row("12/21/2026", 10, 2.1, 21000), old]
    site.put("TQQQ", history(*changed), later)
    fetched = later + timedelta(hours=9)
    snapshots.record(tmp_path, FILES[:1], site, now=lambda: fetched)
    assert snapshots.publications(tmp_path) == [
        snapshots.Publication(
            "TQQQ", "2026-12-22", "2026-12-23T02:50:00+00:00", "2026-12-23T11:50:00+00:00"
        )
    ]
    got = snapshots.replay(tmp_path)
    assert [
        (v.day.session.day, v.day.assets, v.seen_at, v.availability_source) for v in got.versions
    ] == [
        (18, 10000, evening, "assumed"),
        (21, 20000, evening, "assumed"),
        (21, 21000, fetched, "observed"),
        (22, 30000, fetched, "observed"),
    ]


def test_a_value_changed_back_and_an_unreadable_copy_are_both_kept(tmp_path: Path) -> None:
    site = Site()
    a, b = (history(row("12/21/2026", 10, 2, x)) for x in (20000, 21000))
    bodies = [a, b, b"<html>maintenance</html>", a, a]
    for i, body in enumerate(bodies):
        site.put("TQQQ", body, None)
        at = NOW + timedelta(days=i)
        snapshots.record(tmp_path, FILES[:1], site, now=lambda at=at: at)  # type: ignore[misc]
    got = snapshots.replay(tmp_path)
    assert [(v.day.assets, v.seen_at) for v in got.versions] == [
        (20000, NOW),
        (21000, NOW + timedelta(days=1)),
        (20000, NOW + timedelta(days=3)),
    ]
    assert len(got.problems) == 1
    assert "2026-12-25" in got.problems[0]


def test_a_restated_nav_is_not_a_correction_but_a_vanished_row_is_reported(tmp_path: Path) -> None:
    site = Site()
    old = row("12/18/2026", 10, 1, 10000)
    site.put("TQQQ", history(row("12/21/2026", 10, 2, 20000), old), None)
    snapshots.record(tmp_path, FILES[:1], site, now=lambda: NOW)
    # A 2-for-1 split: half the NAV, twice the shares. The older row is gone.
    site.put("TQQQ", history(row("12/21/2026", 5, 4, 20000)), None)
    snapshots.record(tmp_path, FILES[:1], site, now=lambda: NOW + timedelta(days=1))
    got = snapshots.replay(tmp_path)
    assert len(got.versions) == 2
    assert len(got.problems) == 1
    assert "1 rows vanished, first 2026-12-18" in got.problems[0]


def test_an_unreadable_file_is_saved_and_reported(tmp_path: Path) -> None:
    site = Site()
    site.put("TQQQ", b"<html>maintenance</html>", None)
    copies, problems = snapshots.record(tmp_path, FILES[:1], site, now=lambda: NOW)
    assert len(copies) == 1
    assert "can't be read" in problems[0]
    assert snapshots.body_of(tmp_path, copies[0]) == b"<html>maintenance</html>"
    assert copies[0].published_at == NOW


def test_a_damaged_copy_is_noticed(tmp_path: Path) -> None:
    site = Site()
    site.put("TQQQ", history(row("12/21/2026", 10, 2, 20000)), None)
    (copy,), _ = snapshots.record(tmp_path, FILES[:1], site, now=lambda: NOW)
    log = tmp_path / snapshots.LOG
    line = json.loads(log.read_text(encoding="utf-8"))
    log.write_text(json.dumps({**line, "sha256": "0" * 64}) + "\n", encoding="utf-8")
    with pytest.raises(snapshots.SnapshotError):
        snapshots.body_of(tmp_path, snapshots.read_log(tmp_path)[0])
    assert snapshots.body_of(tmp_path, copy)


def test_every_planned_file_is_recorded() -> None:
    files = snapshots.every_file()
    assert len(files) == 31
    assert {t for s, t in files if s == "direxion"} == {
        "SPXL", "SPXS", "TNA", "TZA", "SOXL", "SOXS",
    }  # fmt: skip


RECORDER = Path(__file__).resolve().parent.parent / "ops" / "recorder" / "src" / "files.ts"


def test_the_recorder_copies_the_same_files() -> None:
    lists = re.findall(r"(\w+): \[(.*?)\]", RECORDER.read_text(encoding="utf-8"), re.S)
    copied = {(s, t) for s, body in lists for t in re.findall(r'"(\w+)"', body)}
    assert copied == set(snapshots.every_file())


def recorder_run(at: datetime, *rows: str) -> dict[str, object]:
    file = {
        "source": "proshares",
        "ticker": "TQQQ",
        "fetchedAt": at.strftime("%Y-%m-%dT%H:%M:%S.123Z"),
        "lastModified": "2026-12-23T02:50:49.000Z",
        "partial": True,
        "text": history(*rows).decode() + "\n",
    }
    return {"files": [file], "problems": []}


def test_a_recorder_run_joins_the_history_without_losing_older_rows(tmp_path: Path) -> None:
    site = Site()
    old = [row("12/21/2026", 10, 2, 20000), row("12/18/2026", 10, 1, 10000)]
    site.put("TQQQ", history(*old), None)
    snapshots.record(tmp_path, FILES[:1], site, now=lambda: NOW)

    at = NOW + timedelta(hours=6)
    run = recorder_run(at, row("12/22/2026", 10, 3, 30000), old[0])
    assert snapshots.add_run(tmp_path, run) == 1
    assert snapshots.add_run(tmp_path, run) == 0
    got = snapshots.replay(tmp_path)
    assert got.problems == []  # 18 December is only beyond the cut
    assert [v.day.session.day for v in got.versions] == [18, 21, 22]
    assert got.versions[-1].availability_source == "observed"
    assert at <= got.versions[-1].seen_at <= at + SECOND
    log = snapshots.read_log(tmp_path)
    full = snapshots.latest(log, "proshares", "TQQQ", full=True)
    assert full is not None
    assert full.fetched_at == log[0].fetched_at

    # A row missing from the middle of the cut file is still noticed.
    gap = recorder_run(at + SECOND * 60, row("12/22/2026", 10, 3, 30000), old[1])
    snapshots.add_run(tmp_path, gap)
    assert "first 2026-12-21" in snapshots.replay(tmp_path).problems[0]


def test_a_recorder_run_older_than_the_last_copy_is_refused(tmp_path: Path) -> None:
    site = Site()
    site.put("TQQQ", history(row("12/21/2026", 10, 2, 20000)), None)
    snapshots.record(tmp_path, FILES[:1], site, now=lambda: NOW)
    older = row("12/21/2026", 9, 1, 9000)
    with pytest.raises(snapshots.SnapshotError, match="came after"):
        snapshots.add_run(tmp_path, recorder_run(NOW - timedelta(hours=2), older))
    # One that finished while the files were being fetched here is skipped.
    assert snapshots.add_run(tmp_path, recorder_run(NOW - SECOND * 60, older)) == 0
    assert len(snapshots.read_log(tmp_path)) == 1
