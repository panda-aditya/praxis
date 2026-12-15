from __future__ import annotations

import http.client
import io
import sys
import time
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import UTC, date, datetime
from email.message import Message
from pathlib import Path
from typing import Any, ClassVar

import pytest

from praxis import calendar, config
from praxis.backtest.data import FAR_FUTURE
from praxis.ingest import alpaca_bars, corrections
from praxis.ingest.alpaca_bars import AlpacaData, http_fetch, parse_dividend, parse_split
from praxis.store.coverage import price_coverage
from praxis.store.prices import PriceStore, apply_actions_to_holding
from praxis.store.schema import connect
from praxis.timeutil import to_iso
from praxis.universe import Constituent, Event, Universe

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "jobs"))
import ingest_prices

AS_OF = datetime(2026, 1, 1, tzinfo=UTC)


def raw_bar(day: date, close: float) -> dict[str, Any]:
    midnight_ny = datetime(day.year, day.month, day.day, tzinfo=alpaca_bars.NEW_YORK)
    t = midnight_ny.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return {"t": t, "o": close, "h": close * 1.1, "l": close * 0.9, "c": close, "v": 100, "n": 5,
            "vw": close}  # fmt: skip


# --- parsing --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stamp", "session"),
    [
        ("2016-01-04T05:00:00Z", date(2016, 1, 4)),  # winter: midnight NY is 05:00 UTC
        ("2016-07-05T04:00:00Z", date(2016, 7, 5)),  # summer: 04:00 UTC
    ],
)
def test_bar_timestamps_map_to_new_york_sessions(stamp: str, session: date) -> None:
    assert alpaca_bars.session_of(stamp) == session


def test_bar_is_known_at_the_session_close() -> None:
    b = alpaca_bars.parse_bar("AAPL", raw_bar(date(2024, 1, 10), 185.0), "alpaca:sip")
    assert b is not None
    assert b.available_at == datetime(2024, 1, 10, 21, 0, tzinfo=UTC)


def test_bar_on_a_non_session_is_skipped() -> None:
    assert alpaca_bars.parse_bar("AAPL", raw_bar(date(2024, 12, 25), 1.0), "x") is None


def test_split_ratios_and_availability() -> None:
    fwd = parse_split({"id": "a", "symbol": "AAPL", "old_rate": 1, "new_rate": 4,
                       "ex_date": "2020-08-31"})  # fmt: skip
    rev = parse_split({"id": "b", "symbol": "GE", "old_rate": 8, "new_rate": 1,
                       "ex_date": "2021-08-02"})  # fmt: skip
    assert fwd.ratio == 4.0
    assert rev.ratio == 0.125
    assert fwd.available_at == calendar.session_open(date(2020, 8, 31))


def test_dividend_on_a_weekend_ex_date_is_known_at_the_next_open() -> None:
    d = parse_dividend({"id": "c", "symbol": "XYZ", "rate": 0.5, "ex_date": "2024-06-08",
                        "payable_date": "2024-06-20"})  # fmt: skip
    assert d.cash == 0.5
    assert d.available_at == calendar.session_open(date(2024, 6, 10))
    assert d.payable_date == date(2024, 6, 20)


# --- pagination and HTTP --------------------------------------------------------------


class FakeFetch:
    def __init__(self, pages: dict[tuple[str, str], list[dict[str, Any]]]):
        self.pages = pages
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        self.calls.append((path, dict(params)))
        key = (path, params["symbols"])
        i = int(params.get("page_token", "0"))
        pages = self.pages.get(key, [{}])
        page = dict(pages[i])
        if i + 1 < len(pages):
            page["next_page_token"] = str(i + 1)
        return page


def test_bars_follow_page_tokens_and_ask_for_raw_prices_by_ticker_at_the_time() -> None:
    d1, d2 = date(2024, 1, 9), date(2024, 1, 10)
    fetch = FakeFetch(
        {
            ("/v2/stocks/bars", "AAA,BBB"): [
                {"bars": {"AAA": [raw_bar(d1, 10.0)]}},
                {"bars": {"AAA": [raw_bar(d2, 11.0)], "BBB": [raw_bar(d2, 5.0)]}},
            ]
        }
    )
    got = AlpacaData(fetch).daily_bars(["AAA", "BBB"], d1, d2)
    assert [b.close for b in got["AAA"]] == [10.0, 11.0]
    assert [b.close for b in got["BBB"]] == [5.0]
    assert fetch.calls[0][1]["adjustment"] == "raw"
    # Without asof=-, a reused ticker returns the history of whoever holds it today.
    assert all(params["asof"] == "-" for _, params in fetch.calls)
    assert fetch.calls[1][1]["page_token"] == "1"


def _dividend(ident: str, rate: float, cusip: str, special: bool = False) -> dict[str, Any]:
    return {"id": ident, "symbol": "XYZ", "rate": rate, "ex_date": "2024-03-12",
            "record_date": "2024-03-13", "payable_date": "2024-03-29", "cusip": cusip,
            "special": special}  # fmt: skip


def test_actions_keep_each_payment_once_and_value_spin_offs_at_the_ex_date_open() -> None:
    ex = date(2023, 1, 4)
    spin = {"id": "s1", "source_symbol": "GE", "new_symbol": "GEHC.WI", "source_rate": 1,
            "new_rate": 0.25, "ex_date": ex.isoformat(), "record_date": "2022-12-16",
            "payable_date": "2023-01-03"}  # fmt: skip
    late = {**spin, "id": "s2", "source_symbol": "BBB", "new_symbol": "NEWCO"}
    after = {**raw_bar(date(2023, 1, 5), 9.0), "o": 9.0}
    fetch = FakeFetch(
        {
            ("/v1/corporate-actions", "XYZ,GE,BBB"): [
                {"corporate_actions": {
                    # The same payment listed under two securities that used the ticker...
                    "cash_dividends": [_dividend("d2", 0.41, "B"), _dividend("d1", 0.41, "A"),
                                       # ...and two separate payments on one ex-date.
                                       _dividend("d3", 0.19, "A"), _dividend("d4", 0.11, "A"),
                                       _dividend("d5", 0.41, "A", special=True)],
                    "spin_offs": [spin, spin, late]}}
            ],
            ("/v2/stocks/bars", "GEHC"): [{"bars": {"GEHC": [{**raw_bar(ex, 60.0), "o": 56.0}]}}],
            ("/v2/stocks/bars", "NEWCO"): [{"bars": {"NEWCO": [after]}}],
        }
    )  # fmt: skip
    source = AlpacaData(fetch)
    acts = source.corporate_actions(["XYZ", "GE", "BBB"], date(2022, 12, 1), date(2024, 12, 31))
    dividends = sorted((a.id, a.cash) for a in acts if a.symbol == "XYZ")
    assert dividends == [("alpaca:d1", 0.41), ("alpaca:d3", 0.19), ("alpaca:d4", 0.11),
                         ("alpaca:d5", 0.41)]  # fmt: skip
    (ge,) = [a for a in acts if a.symbol == "GE"]  # listed twice, recorded once
    # A quarter of a GEHC share per GE share, at GEHC's open on the ex-date (not its close).
    assert (ge.kind, ge.cash, ge.ex_date) == ("cash_dividend", 0.25 * 56.0, ex)
    assert ge.available_at == calendar.session_open(ex)
    assert ge.source == "alpaca:spin_off:GEHC:0.25x56"
    # NEWCO first traded the day after: a later price is not known at the ex-date open.
    assert not [a for a in acts if a.symbol == "BBB"]
    assert source.skipped == ["spin-off BBB 2023-01-04 -> NEWCO: no NEWCO bar on 2023-01-04"]


def test_the_shipped_corrections_load_and_each_has_a_reason() -> None:
    fixes = corrections.load()
    assert fixes
    assert all(c.reason for c in fixes)
    # A spin-off recorded as a reverse split: dropped, and replaced by the distribution.
    (utx,) = [c for c in fixes if c.symbol == "UTX" and c.drop_id]
    assert (utx.new_symbol, utx.ratio) == ("CARR", 1.0)


def test_corrections_drop_vendor_records_and_value_spin_offs_at_the_open() -> None:
    ex = date(2020, 4, 3)
    fixes = corrections.load(
        "symbol,ex_date,drop_id,new_symbol,ratio,reason\n"
        "UTX,2020-04-03,alpaca:v-split,CARR,1,a spin-off listed as a split\n"
        "UTX,2020-04-03,,OTIS,0.5,the other half\n"
        "XYZ,2020-04-03,,NEW,1,not in this batch\n"
    )
    fetch = FakeFetch(
        {
            ("/v2/stocks/bars", "CARR"): [{"bars": {"CARR": [{**raw_bar(ex, 16.9), "o": 13.75}]}}],
            ("/v2/stocks/bars", "OTIS"): [{"bars": {"OTIS": [{**raw_bar(ex, 47.3), "o": 43.75}]}}],
        }
    )  # fmt: skip
    vendor = [parse_split({"id": "v-split", "symbol": "UTX", "old_rate": 1, "new_rate": 0.5,
                           "ex_date": "2020-04-03"}),
              parse_dividend({"id": "v-div", "symbol": "UTX", "rate": 0.7,
                              "ex_date": "2020-04-03"})]  # fmt: skip
    got = corrections.apply(vendor, fixes, AlpacaData(fetch), ["UTX"], ex, ex)
    assert sorted((a.id, a.kind, a.cash) for a in got) == [
        ("alpaca:v-div", "cash_dividend", 0.7),
        ("correction:UTX:2020-04-03:CARR", "cash_dividend", 13.75),
        ("correction:UTX:2020-04-03:OTIS", "cash_dividend", 0.5 * 43.75),
    ]
    with pytest.raises(ValueError, match="incomplete"):
        corrections.load("symbol,ex_date,drop_id,new_symbol,ratio,reason\nA,2020-01-02,x,B,,\n")


def test_a_distribution_first_priced_after_its_ex_date_is_known_only_from_then() -> None:
    ex, priced = date(2025, 1, 21), date(2025, 2, 5)
    fixes = corrections.load(
        "symbol,ex_date,drop_id,new_symbol,ratio,reason,priced_on\n"
        "LEN,2025-01-21,,MRP.WI,0.5,first traded when-issued later,2025-02-05\n"
    )
    first = {**raw_bar(priced, 21.9), "o": 21.5}
    fetch = FakeFetch({("/v2/stocks/bars", "MRP.WI"): [{"bars": {"MRP.WI": [first]}}]})
    (got,) = corrections.apply([], fixes, AlpacaData(fetch), ["LEN"], ex, ex)
    assert (got.symbol, got.ex_date, got.cash) == ("LEN", ex, 0.5 * 21.5)
    assert got.available_at == calendar.session_open(priced)
    with pytest.raises(ValueError, match="priced_on"):
        corrections.load(
            "symbol,ex_date,drop_id,new_symbol,ratio,reason,priced_on\n"
            "LEN,2025-01-21,,MRP,0.5,r,2025-01-21\n"
        )


def _http_error(code: int) -> urllib.error.HTTPError:
    headers = Message()
    headers["Retry-After"] = "0"
    return urllib.error.HTTPError("u", code, "err", headers, io.BytesIO(b"{}"))


def test_http_fetch_retries_rate_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    class Resp(io.BytesIO):
        def __enter__(self) -> Resp:
            return self

    def urlopen(req: urllib.request.Request, timeout: float) -> Resp:
        calls["n"] += 1
        assert req.get_header("Apca-api-key-id") == "kid"
        if calls["n"] < 3:
            raise _http_error(429)
        return Resp(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    fetch = http_fetch(config.AlpacaKeys("kid", "sec"), pause=0.0)
    assert fetch("/v2/x", {}) == {"ok": True}
    assert calls["n"] == 3


def test_http_fetch_reports_client_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def urlopen(req: urllib.request.Request, timeout: float) -> None:
        raise _http_error(403)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(alpaca_bars.AlpacaError, match="HTTP 403"):
        http_fetch(config.AlpacaKeys("kid", "sec"), pause=0.0)("/v2/x", {})


# --- ingest with a renamed ticker -----------------------------------------------------


def toy_universe() -> Universe:
    anchor = [Constituent("META", "Meta", "0001326801"), Constituent("KEEP", "Keep", "0")]
    events = [
        Event(date(2024, 1, 2), "add", "KEEP", "", "", "t", ""),
        Event(date(2024, 1, 2), "add", "FB", "", "", "t", ""),
        Event(date(2024, 1, 10), "rename", "FB", "META", "", "t", ""),
    ]
    return Universe(anchor, date(2024, 1, 31), events)


def test_ingest_falls_back_to_the_later_ticker_before_the_rename() -> None:
    days = calendar.sessions(date(2024, 1, 2), date(2024, 1, 12))
    fetch = FakeFetch(
        {
            ("/v2/stocks/bars", "FB,KEEP,META"): [
                {"bars": {"KEEP": [raw_bar(d, 1.0) for d in days],
                          "META": [raw_bar(d, 2.0) for d in days if d >= date(2024, 1, 10)]}}
            ],
            ("/v2/stocks/bars", "META"): [{"bars": {"META": [raw_bar(d, 3.0) for d in days]}}],
        }
    )  # fmt: skip
    store = PriceStore(connect(":memory:"))
    stats = ingest_prices.ingest(
        AlpacaData(fetch), store, toy_universe(), ["FB", "KEEP", "META"], days[0], days[-1]
    )
    fb = store.bars("FB", days[0], days[-1], AS_OF)
    assert [b.session for b in fb] == [d for d in days if d < date(2024, 1, 10)]
    assert all(b.close == 3.0 and b.source == "alpaca:sip:META" for b in fb)
    assert stats["fallback"] == 1
    # The fallback request stops the day before the rename.
    fallback = [p for path, p in fetch.calls if p["symbols"] == "META" and "timeframe" in p]
    assert fallback[0]["end"] == "2024-01-10T04:59:59Z"  # end of 9 January in New York
    # ...and reads META as the security that held it on the rename date, back through FB;
    # the first request reads FB as it traded on each date.
    assert fallback[0]["asof"] == "2024-01-10"
    first = [p for path, p in fetch.calls if p["symbols"] == "FB,KEEP,META" and "timeframe" in p]
    assert first[0]["asof"] == "-"


# --- coverage -------------------------------------------------------------------------


def test_coverage_counts_member_sessions_and_finds_stopped_names() -> None:
    u = toy_universe()
    store = PriceStore(connect(":memory:"))
    days = calendar.sessions(date(2024, 1, 2), date(2024, 1, 31))
    good = [alpaca_bars.parse_bar("META", raw_bar(d, 1.0), "t") for d in days]
    keep = [alpaca_bars.parse_bar("KEEP", raw_bar(d, 1.0), "t") for d in days[:5]]
    store.write_bars([b for b in good + keep if b is not None], AS_OF)

    cov = price_coverage(u, store, days[0], days[-1])
    # Members: KEEP all month, FB before 1/10, META from 1/10. FB has no bars at all.
    fb_sessions = sum(1 for d in days if d < date(2024, 1, 10))
    keep_missing = len(days) - 5
    assert cov.member_sessions == 2 * len(days)
    assert cov.missing == fb_sessions + keep_missing
    assert cov.no_data == ["FB"]
    assert [(s.ticker, s.missing_after_last_bar) for s in cov.stopped_early] == [
        ("KEEP", keep_missing)
    ]
    assert "member-sessions missing" in cov.render()


# --- keys -----------------------------------------------------------------------------


def test_missing_keys_raise_a_clear_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("APCA_API_KEY_ID", raising=False)
    monkeypatch.delenv("APCA_API_SECRET_KEY", raising=False)
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path)
    with pytest.raises(config.MissingSettingError, match="APCA_API_KEY_ID"):
        config.alpaca_keys()


def test_dotenv_loads_without_overriding_and_keys_never_print(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text(
        "# comment\nAPCA_API_KEY_ID='from-file'\nexport APCA_API_SECRET_KEY=s3cret\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("APCA_API_KEY_ID", "from-env")
    monkeypatch.delenv("APCA_API_SECRET_KEY", raising=False)
    keys = config.alpaca_keys()
    assert keys.key_id == "from-env"
    assert keys.secret == "s3cret"
    assert "s3cret" not in repr(keys)


def test_the_bar_request_never_asks_for_the_last_minutes() -> None:
    from datetime import UTC, datetime

    from praxis.ingest.alpaca_bars import end_param

    friday_evening = datetime(2026, 12, 12, 3, 40, tzinfo=UTC)  # 22:40 in New York
    assert end_param(date(2026, 12, 11), friday_evening) == "2026-12-12T03:20:00Z"
    assert end_param(date(2026, 12, 10), friday_evening) == "2026-12-11T04:59:59Z"


@pytest.mark.parametrize(
    "drop",
    [
        http.client.RemoteDisconnected("closed"),
        http.client.IncompleteRead(b"partial"),
        TimeoutError("slow"),
    ],
)
def test_both_fetchers_retry_a_dropped_connection(
    monkeypatch: pytest.MonkeyPatch, drop: Exception
) -> None:
    from praxis.config import AlpacaKeys
    from praxis.ingest import alpaca_bars, sec_facts

    class Response(io.BytesIO):
        headers: ClassVar[dict[str, str]] = {}

        def __enter__(self) -> Response:
            return self

    calls: list[str] = []

    def urlopen(req: object, timeout: float) -> Response:
        calls.append("x")
        if len(calls) % 2:
            raise drop
        return Response(b'{"ok": 1}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    assert alpaca_bars.http_fetch(AlpacaKeys("k", "s"))("/x", {}) == {"ok": 1}
    assert sec_facts.http_fetch("ua", min_interval=0)("https://x") == b'{"ok": 1}'
    assert len(calls) == 4


def test_the_opening_auction_is_the_largest_opening_print() -> None:
    day = {
        "d": "2016-01-04",
        "o": [
            {"c": "O", "p": 136.26, "s": 5, "x": "P"},
            {"c": "O", "p": 135.6, "s": 78925, "x": "N"},
            {"c": "Q", "p": 999.0, "s": 10**9, "x": "N"},  # not an opening print
        ],
    }
    a = alpaca_bars.parse_opening_auction("IBM", day, "alpaca:sip:auction")
    assert a is not None
    assert (a.price, a.exchange) == (135.6, "N")
    assert a.available_at == calendar.session_open(date(2016, 1, 4))
    assert alpaca_bars.parse_opening_auction("IBM", {"d": "2016-01-04", "o": []}, "s") is None
    # Not a trading day.
    assert alpaca_bars.parse_opening_auction("IBM", {**day, "d": "2016-01-02"}, "s") is None


def test_auctions_are_read_by_ticker_at_the_time_and_merged_across_pages() -> None:
    d = "2024-03-01"
    small = {"d": d, "o": [{"c": "O", "p": 11.0, "s": 10, "x": "P"}]}
    large = {"d": d, "o": [{"c": "O", "p": 11.05, "s": 900, "x": "Q"}]}
    fetch = FakeFetch(
        {("/v2/stocks/auctions", "PARA"): [{"auctions": {"PARA": [small]}},
                                            {"auctions": {"PARA": [large]}}]}
    )  # fmt: skip
    got = AlpacaData(fetch).opening_auctions(["PARA"], date(2024, 3, 1), date(2024, 3, 1))
    assert [(a.session, a.price) for a in got["PARA"]] == [(date(2024, 3, 1), 11.05)]
    assert all(params["asof"] == "-" for _, params in fetch.calls)


def test_a_revised_bar_keeps_the_version_it_replaces(tmp_path: Path) -> None:
    store = PriceStore(connect(tmp_path / "p.sqlite"))
    d = date(2024, 3, 1)
    first = alpaca_bars.parse_bar("AAA", raw_bar(d, 10.0), "test")
    assert first is not None
    t1, t2 = datetime(2024, 3, 2, tzinfo=UTC), datetime(2024, 3, 9, tzinfo=UTC)
    store.write_bars([first], t1)
    store.write_bars([first], t2)  # unchanged: nothing kept
    assert store.last_revised == 0
    store.write_bars([replace(first, close=10.5)], t2)
    assert store.last_revised == 1
    assert store.revisions("AAA") == [(d, 10.0, to_iso(t2))]
    (now,) = store.bars("AAA", d, d, FAR_FUTURE)
    assert now.close == 10.5
    # Two more revisions stamped the same second each keep their predecessor.
    store.write_bars([replace(first, close=11.0, high=12.0)], t2)
    store.write_bars([replace(first, close=12.0, high=12.0)], t2)
    assert [c for _, c, _ in store.revisions("AAA")] == [10.0, 10.5, 11.0]


def test_a_correction_can_restore_a_split_the_vendor_merged_into_one_number() -> None:
    ex = date(2019, 6, 3)
    fixes = corrections.load(
        "symbol,ex_date,drop_id,new_symbol,ratio,reason\n"
        "DD,2019-06-03,alpaca:v,,0.33333333,a 1-for-3 reverse split listed as 0.4725\n"
        "DD,2019-06-03,,CTVA,1,one Corteva share per new share\n"
    )
    first = {**raw_bar(ex, 24.8), "o": 26.54}
    fetch = FakeFetch({("/v2/stocks/bars", "CTVA"): [{"bars": {"CTVA": [first]}}]})
    vendor = [parse_split({"id": "v", "symbol": "DD", "old_rate": 10000, "new_rate": 4725,
                           "ex_date": "2019-06-03"})]  # fmt: skip
    got = corrections.apply(vendor, fixes, AlpacaData(fetch), ["DD"], ex, ex)
    assert sorted((a.id, a.kind, a.ratio, a.cash) for a in got) == [
        ("correction:DD:2019-06-03:CTVA", "cash_dividend", None, 26.54),
        ("correction:DD:2019-06-03:split", "split", pytest.approx(1 / 3), None),
    ]
    # The holding: three old shares become one, then 26.54 per new share.
    assert apply_actions_to_holding(3.0, 0.0, got) == pytest.approx((1.0, 26.54))


def test_reconciling_a_symbols_actions_drops_records_the_source_no_longer_lists() -> None:
    store = PriceStore(connect(":memory:"))
    ex, now = date(2024, 6, 14), datetime(2024, 7, 1, tzinfo=UTC)
    old = [parse_dividend({"id": i, "symbol": "XEL", "rate": 0.5475, "ex_date": ex.isoformat()})
           for i in ("a", "b")]  # fmt: skip
    store.write_actions(old, now)  # a duplicate stored under a second id
    other = parse_dividend({"id": "c", "symbol": "KO", "rate": 0.485, "ex_date": ex.isoformat()})
    store.write_actions([other], now)
    store.reconcile_actions(["XEL"], date(2024, 1, 1), date(2024, 12, 31), old[:1], now)
    assert [a.id for a in store.actions("XEL", FAR_FUTURE)] == ["alpaca:a"]
    assert [a.id for a in store.actions("KO", FAR_FUTURE)] == ["alpaca:c"]


def test_the_auction_confirmed_as_the_official_open_is_taken_and_known_from_its_print() -> None:
    day = {"d": "2024-03-01", "o": [
        {"c": "O", "p": 186.5, "s": 900000, "t": "2024-03-01T14:30:00.5Z", "x": "Z"},
        {"c": "O", "p": 185.87, "s": 122087, "t": "2024-03-01T14:30:01.0701696Z", "x": "N"},
        {"c": "Q", "p": 185.87, "s": 122087, "t": "2024-03-01T14:30:01.0701696Z", "x": "N"},
    ]}  # fmt: skip
    a = alpaca_bars.parse_opening_auction("JPM", day, "test")
    assert a is not None
    assert (a.price, a.exchange) == (185.87, "N")  # not the larger unconfirmed print
    assert a.available_at == datetime(2024, 3, 1, 14, 30, 1, 70169, tzinfo=UTC)


def test_bars_with_no_trades_are_not_prices() -> None:
    stale = {**raw_bar(date(2017, 9, 5), 66.65), "v": 0, "n": 0}
    assert alpaca_bars.parse_bar("DOW", stale, "test") is None
    assert alpaca_bars.parse_bar("DOW", raw_bar(date(2019, 4, 2), 56.25), "test") is not None


def test_a_bar_is_read_as_stored_at_the_decision(tmp_path: Path) -> None:
    store = PriceStore(connect(tmp_path / "p.sqlite"))
    d = date(2024, 3, 1)
    first = alpaca_bars.parse_bar("AAA", raw_bar(d, 10.0), "test")
    assert first is not None
    t1, t2 = datetime(2024, 3, 2, tzinfo=UTC), datetime(2024, 3, 9, tzinfo=UTC)
    store.write_bars([first], t1)
    store.write_bars([replace(first, close=10.5)], t2)
    (before,) = store.bars("AAA", d, d, datetime(2024, 3, 4, 21, tzinfo=UTC))
    assert before.close == 10.0
    (after,) = store.bars("AAA", d, d, datetime(2024, 3, 11, 21, tzinfo=UTC))
    assert after.close == 10.5
    assert store.first_sessions() == {"AAA": d}


def test_sec_fetch_retries_a_body_cut_off_mid_transfer(monkeypatch: pytest.MonkeyPatch) -> None:
    import gzip

    from praxis.ingest import sec_facts

    whole = gzip.compress(b'{"filings": []}')
    calls = {"n": 0}

    class Resp(io.BytesIO):
        headers: ClassVar[dict[str, str]] = {"Content-Encoding": "gzip"}

        def __enter__(self) -> Resp:
            return self

    def urlopen(req: urllib.request.Request, timeout: float) -> Resp:
        calls["n"] += 1
        return Resp(whole[:-8] if calls["n"] == 1 else whole)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    fetch = sec_facts.http_fetch("praxis test", min_interval=0.0, pause=0.0)
    assert fetch("https://data.sec.gov/x.json") == b'{"filings": []}'
    assert calls["n"] == 2
