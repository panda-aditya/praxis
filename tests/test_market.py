"""Minute bars, closing auctions and measured spreads, and what each refuses to do."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from praxis import calendar
from praxis.holdout import HoldoutError
from praxis.market import actions, closing, costs, minutes
from praxis.market.minutes import MinuteStore, signal_time
from praxis.store.prices import CorporateAction
from praxis.store.schema import connect
from praxis.timeutil import LookAheadError

DAY = date(2023, 11, 22)
EARLY = date(2023, 11, 24)  # the day after Thanksgiving closes at 13:00
NOW = datetime(2026, 1, 1, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def row(t: datetime, price: float = 10.0, **more: float) -> dict[str, Any]:
    bar = {"t": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "v": 100, "vw": price}
    return bar | dict.fromkeys("ohlc", price) | more


def day_rows(session: date, skip: tuple[int, ...] = ()) -> list[dict[str, Any]]:
    opens, closes = calendar.session_open(session), calendar.session_close(session)
    n = int((closes - opens) / MINUTE)
    return [row(opens + i * MINUTE, 10 + i / 100) for i in range(n) if i not in skip]


@pytest.fixture
def store(tmp_path: Path) -> MinuteStore:
    s = MinuteStore(tmp_path)
    s.write("SPY", 2023, minutes.parse(day_rows(DAY, skip=(389 - 30,)) + day_rows(EARLY)))
    return s


def test_only_regular_minutes_are_kept_and_known_when_they_end() -> None:
    opens, closes = calendar.session_open(DAY), calendar.session_close(DAY)
    extra = [row(opens - MINUTE), row(closes), row(closes + 60 * MINUTE)]
    got = minutes.parse([*extra, *day_rows(DAY)])
    assert len(got) == 390
    assert got.start[0] == opens.timestamp()
    assert got.start[-1] == (closes - MINUTE).timestamp()
    assert np.all(got.available_at - got.start == 60)


def test_an_early_close_has_210_minutes_and_an_earlier_signal(store: MinuteStore) -> None:
    assert signal_time(DAY) == datetime(2023, 11, 22, 20, 30, tzinfo=UTC)
    assert signal_time(EARLY) == datetime(2023, 11, 24, 17, 30, tzinfo=UTC)
    assert len(store.session("SPY", EARLY, calendar.session_close(EARLY))) == 210


def test_a_minute_cannot_be_read_before_it_ends(store: MinuteStore) -> None:
    at = signal_time(DAY)
    known = store.session("SPY", DAY, at, before=at)
    assert known.available_at[-1] <= at.timestamp()
    with pytest.raises(LookAheadError):
        store.session("SPY", DAY, at)
    with pytest.raises(LookAheadError):
        store.session("SPY", DAY, at, before=at + MINUTE)
    with pytest.raises(LookAheadError):  # half a minute too early for the last one
        store.session("SPY", DAY, at - timedelta(seconds=30), before=at)


def test_a_missing_minute_stays_missing(store: MinuteStore) -> None:
    got = store.session("SPY", DAY, NOW)
    assert len(got) == 389
    gap = calendar.session_open(DAY) + 359 * MINUTE
    assert gap.timestamp() not in got.start


def test_bad_bars_and_changed_history_raise(store: MinuteStore, tmp_path: Path) -> None:
    opens = calendar.session_open(DAY)
    with pytest.raises(ValueError, match="bad minute bar"):
        minutes.parse([row(opens, h=9.0)])
    with pytest.raises(ValueError, match="two different"):
        minutes.parse([row(opens), row(opens, 11.0)])
    with pytest.raises(ValueError, match="not replaced"):
        store.write("SPY", 2023, minutes.parse(day_rows(DAY)))
    again = MinuteStore(tmp_path)
    again.write("SPY", 2023, store.year("SPY", 2023))  # the same bars are fine


def test_minutes_from_the_holdout_are_refused(store: MinuteStore) -> None:
    later = date(2024, 1, 2)
    with pytest.raises(HoldoutError):
        minutes.parse(day_rows(later))
    with pytest.raises(HoldoutError):
        store.session("SPY", later, NOW)
    with pytest.raises(HoldoutError):
        store.year("SPY", 2024)


# --- closing auctions -----------------------------------------------------------------


def test_a_holdout_file_in_an_older_slot_is_refused_before_its_prices_load(
    store: MinuteStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "SPY" / "2023.npz"
    with np.load(file) as f:
        held = dict(f)
    held["start"] = held["start"] + 365 * 86400
    np.savez(file, **held)
    with pytest.raises(HoldoutError):
        MinuteStore(tmp_path).session("SPY", DAY, NOW)


def auction_day(session: date, *prints: tuple[float, float, str, str]) -> dict[str, Any]:
    return {"d": session.isoformat(),
            "c": [{"c": "6", "p": p, "s": s, "x": x, "t": t} for p, s, x, t in prints]}  # fmt: skip


def test_the_largest_print_is_the_close_and_known_only_after_it() -> None:
    day = auction_day(
        DAY,
        (109.57, 600, "P", "2023-11-22T21:00:00.008Z"),
        (109.5, 493563, "Q", "2023-11-22T21:00:00.055Z"),
    )
    a = closing.parse("QQQ", day)
    assert a is not None
    assert (a.price, a.exchange) == (109.5, "Q")
    assert a.available_at == datetime(2023, 11, 22, 21, 0, 1, tzinfo=UTC)

    store = closing.ClosingStore(connect(":memory:"))
    assert store.write([a], NOW) == 1
    assert store.write([a], NOW) == 0
    assert store.get("QQQ", DAY, a.available_at) == a
    with pytest.raises(LookAheadError):
        store.get("QQQ", DAY, calendar.session_close(DAY))
    with pytest.raises(LookAheadError):
        store.get("QQQ", EARLY, a.available_at)  # not stored, and not knowable either
    with pytest.raises(closing.MissingCloseError):
        store.get("QQQ", EARLY, NOW)
    with pytest.raises(ValueError, match="vendor changed"):
        store.write([closing.ClosingAuction("QQQ", DAY, 1.0, 5.0, "Q", a.available_at)], NOW)


def test_an_early_close_auction_prints_at_one_oclock() -> None:
    a = closing.parse("SPY", auction_day(EARLY, (455.3, 1e6, "P", "2023-11-24T18:00:00.1Z")))
    assert a is not None
    assert a.available_at == datetime(2023, 11, 24, 18, 0, 1, tzinfo=UTC)
    with pytest.raises(HoldoutError):
        closing.parse("SPY", auction_day(date(2024, 1, 2), (1.0, 1.0, "P", "2024-01-02T21:00:00Z")))


def test_a_print_reported_hours_late_is_known_only_then() -> None:
    """On 12 August 2019 the consolidated tape reported Arca's auctions after 20:00."""
    day = date(2019, 8, 12)
    a = closing.parse("SPY", auction_day(day, (288.07, 1105093, "P", "2019-08-13T00:08:12.07Z")))
    assert a is not None
    assert a.available_at == datetime(2019, 8, 13, 0, 8, 13, tzinfo=UTC)
    for wrong in ("2019-08-12T19:30:00Z", "2019-08-13T13:30:00Z"):
        with pytest.raises(ValueError, match="a closing auction at"):
            closing.parse("SPY", auction_day(day, (288.07, 1105093, "P", wrong)))


def test_only_the_listing_exchange_sets_the_close() -> None:
    """On 20 March 2017 Arca's closing auction failed; the small prints elsewhere that day
    are not the official close."""
    failed = auction_day(date(2017, 3, 20), (138.9, 100, "T", "2017-03-20T20:00:00.1Z"))
    assert closing.parse("IWM", failed) is None
    before = auction_day(date(2017, 3, 21), (45.0, 9, "P", "2017-03-21T20:00:00.1Z"))
    assert closing.parse("USMV", before) is not None
    with pytest.raises(KeyError):
        closing.parse("AAPL", failed)


# --- costs ----------------------------------------------------------------------------


def test_the_spread_is_weighted_by_time_from_1531() -> None:
    def quote(second: str, bid: float, ask: float) -> dict[str, Any]:
        return {"t": f"2023-11-22T20:31:{second}Z", "bp": bid, "ap": ask}

    rows = [
        quote("00.000000001", 99.99, 100.01),  # 2 bp for 4 seconds
        quote("02.5", 100.02, 100.01),  # crossed: ignored
        quote("04", 99.98, 100.02),  # 4 bp for 6 seconds
        quote("10", 90.0, 110.0),  # after the window
    ]
    got = costs.measure("SPY", DAY, rows)
    assert got is not None
    assert got.quotes == 2
    assert got.mid == pytest.approx(100.0)
    assert got.spread_bp == pytest.approx((4 * 2 + 6 * 4) / 10)
    assert costs.measure("SPY", DAY, []) is None
    assert costs.entry_time(EARLY) == datetime(2023, 11, 24, 17, 31, tzinfo=UTC)


def test_costs_are_yearly_means_plus_the_fixed_part() -> None:
    conn = connect(":memory:")
    for d, bp in ((date(2022, 3, 1), 1.0), (date(2022, 3, 2), 3.0), (DAY, 5.0)):
        costs.write(conn, [costs.SpreadSample("SPY", d, 1, bp, 100.0, NOW)], NOW)
    table = costs.yearly_spreads(conn)
    assert table == {"SPY": {2022: (2.0, 2), 2023: (5.0, 1)}}
    assert costs.round_trip_bp(2.0) == 3.0
    with pytest.raises(HoldoutError):
        costs.write(conn, [costs.SpreadSample("SPY", date(2024, 1, 2), 1, 1.0, 1.0, NOW)], NOW)


def test_costs_leave_out_any_quote_from_after_the_development_years() -> None:
    conn = connect(":memory:")
    costs.write(conn, [costs.SpreadSample("SPY", DAY, 1, 5.0, 100.0, NOW)], NOW)
    conn.execute("UPDATE spread_samples SET session = '2024-03-01'")
    assert costs.yearly_spreads(conn) == {}


# --- splits and dividends --------------------------------------------------------------


def dividend(symbol: str, ex: date, cash: float, ident: str = "d") -> CorporateAction:
    known = calendar.session_open(ex)
    return CorporateAction(ident, symbol, "cash_dividend", ex, None, cash, None, None, "t", known)


def split(symbol: str, ex: date, ratio: float) -> CorporateAction:
    known = calendar.session_open(ex)
    return CorporateAction("s", symbol, "split", ex, ratio, None, None, None, "t", known)


def test_the_previous_close_is_restated_for_the_day() -> None:
    assert actions.adjusted_previous_close(100.0, []) == 100.0
    assert actions.adjusted_previous_close(100.0, [dividend("A", DAY, 1.5)]) == 98.5
    assert actions.adjusted_previous_close(300.0, [split("A", DAY, 3.0)]) == 100.0
    assert actions.adjusted_previous_close(10.0, [split("A", DAY, 0.1)]) == 100.0
    both = [split("A", DAY, 2.0), dividend("A", DAY, 1.0)]
    assert actions.adjusted_previous_close(100.0, both) == 49.0
    with pytest.raises(actions.ActionError):
        actions.adjusted_previous_close(1.0, [dividend("A", DAY, 1.0)])


def test_fixes_add_a_missing_dividend_and_drop_a_repeated_one() -> None:
    add = actions.Fix("SPY", DAY, "add", 1.9)
    once = actions.Fix("QQQ", DAY, "once", 0.5)
    twice = [dividend("QQQ", DAY, 0.5, "a"), dividend("QQQ", DAY, 0.5, "b")]
    got = actions.corrected(twice, [add, once], ["SPY", "QQQ"])
    assert [(a.symbol, a.id, a.cash) for a in got] == [
        ("QQQ", "a", 0.5),
        ("SPY", f"fix:SPY:{DAY}", 1.9),
    ]
    with pytest.raises(actions.ActionError, match="now lists"):
        actions.corrected([dividend("SPY", DAY, 1.9)], [add], ["SPY"])
    with pytest.raises(actions.ActionError, match="no longer listed twice"):
        actions.corrected(twice[:1], [once], ["QQQ"])
    assert actions.corrected([], [add], ["DIA"]) == []


def test_the_committed_fixes_load() -> None:
    changes = actions.fixes()
    assert len(changes) == 15
    assert all(calendar.is_session(f.ex_date) for f in changes)
