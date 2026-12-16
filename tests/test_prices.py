from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, timedelta

import pytest

from praxis import calendar
from praxis.store.prices import (
    Bar,
    CorporateAction,
    PriceStore,
    apply_actions_to_holding,
    bar_problem,
)
from praxis.store.schema import MIGRATIONS, connect, migrate

SESSIONS = [date(2021, 3, d) for d in (1, 2, 3, 4, 5, 8)]
RAW_CLOSES = [100.0, 102.0, 104.0, 26.5, 27.0, 26.0]
SPLIT_EX, DIV_EX = date(2021, 3, 4), date(2021, 3, 8)
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def bar(symbol: str, session: date, close: float, volume: float = 1000.0) -> Bar:
    return Bar(
        symbol=symbol,
        session=session,
        open=close,
        high=close * 1.01,
        low=close * 0.99,
        close=close,
        volume=volume,
        vwap=close,
        trade_count=10,
        source="test",
        available_at=calendar.session_close(session),
    )


def split(symbol: str, ex: date, ratio: float, ident: str = "s1") -> CorporateAction:
    return CorporateAction(
        ident, symbol, "split", ex, ratio, None, None, None, "test", calendar.session_open(ex)
    )


def dividend(symbol: str, ex: date, cash: float, ident: str = "d1") -> CorporateAction:
    return CorporateAction(
        ident, symbol, "cash_dividend", ex, None, cash, None, None, "test",
        calendar.session_open(ex),
    )  # fmt: skip


@pytest.fixture
def store() -> PriceStore:
    s = PriceStore(connect(":memory:"))
    s.write_bars([bar("XYZ", d, c) for d, c in zip(SESSIONS, RAW_CLOSES, strict=True)], NOW)
    s.write_actions([split("XYZ", SPLIT_EX, 4.0), dividend("XYZ", DIV_EX, 0.54)], NOW)
    return s


def closes(bars: list[Bar]) -> list[float]:
    return [round(b.close, 6) for b in bars]


# --- schema ---------------------------------------------------------------------------


def test_migrations_apply_once() -> None:
    conn = connect(":memory:")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    migrate(conn)  # no-op
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"bars", "corporate_actions"} <= tables


def test_newer_schema_is_refused() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
    with pytest.raises(RuntimeError, match="newer"):
        migrate(conn)


def test_schema_rejects_a_split_without_a_ratio() -> None:
    conn = connect(":memory:")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO corporate_actions VALUES "
            "('x','XYZ','split','2021-03-04',NULL,NULL,NULL,NULL,'t','2021-03-04T14:30:00+00:00','n')"
        )


# --- point-in-time reads --------------------------------------------------------------


def test_a_bar_is_invisible_before_its_close(store: PriceStore) -> None:
    day = SESSIONS[2]
    close = calendar.session_close(day)
    assert store.bars("XYZ", day, day, close - timedelta(seconds=1)) == []
    assert closes(store.bars("XYZ", day, day, close)) == [104.0]


def test_naive_as_of_is_refused(store: PriceStore) -> None:
    with pytest.raises(ValueError, match="naive"):
        store.bars("XYZ", SESSIONS[0], SESSIONS[-1], datetime(2021, 3, 9))


# --- adjustment, by hand --------------------------------------------------------------


def test_split_and_total_return_adjustment_by_hand(store: PriceStore) -> None:
    as_of = calendar.session_close(SESSIONS[-1])
    # Split 4-for-1 effective 3/4: earlier prices / 4.
    assert closes(store.bars("XYZ", SESSIONS[0], SESSIONS[-1], as_of, "split")) == [
        25.0, 25.5, 26.0, 26.5, 27.0, 26.0,
    ]  # fmt: skip
    # Dividend 0.54 ex 3/8 on a previous close of 27: earlier prices * (1 - 0.54/27) = 0.98.
    assert closes(store.bars("XYZ", SESSIONS[0], SESSIONS[-1], as_of, "total")) == [
        24.5, 24.99, 25.48, 25.97, 26.46, 26.0,
    ]  # fmt: skip
    vols = [b.volume for b in store.bars("XYZ", SESSIONS[0], SESSIONS[-1], as_of, "split")]
    assert vols == [4000.0, 4000.0, 4000.0, 1000.0, 1000.0, 1000.0]


def test_actions_are_unknown_before_their_ex_date(store: PriceStore) -> None:
    # At the close before the split, the split is not known: prices stay raw.
    as_of = calendar.session_close(SESSIONS[2])
    assert closes(store.bars("XYZ", SESSIONS[0], SESSIONS[2], as_of, "total")) == [
        100.0, 102.0, 104.0,
    ]  # fmt: skip


def test_adding_a_future_split_changes_no_earlier_price(store: PriceStore) -> None:
    as_of = calendar.session_close(SESSIONS[-1])
    before = store.bars("XYZ", SESSIONS[0], SESSIONS[-1], as_of, "total")
    store.write_actions([split("XYZ", date(2021, 3, 15), 2.0, "s-future")], NOW)
    store.write_actions([dividend("XYZ", date(2021, 3, 12), 1.0, "d-future")], NOW)
    after = store.bars("XYZ", SESSIONS[0], SESSIONS[-1], as_of, "total")
    assert before == after


def test_reverse_split_and_same_day_dividend() -> None:
    s = PriceStore(connect(":memory:"))
    s.write_bars([bar("R", SESSIONS[0], 2.0), bar("R", SESSIONS[1], 20.0)], NOW)
    # 1-for-10 reverse split with a 0.5 dividend per new share, both ex on 3/2.
    s.write_actions([split("R", SESSIONS[1], 0.1), dividend("R", SESSIONS[1], 0.5)], NOW)
    out = s.bars("R", SESSIONS[0], SESSIONS[1], calendar.session_close(SESSIONS[1]), "total")
    # Previous close per new share is 2.0 / 0.1 = 20; factor = 10 * (1 - 0.5/20) = 9.75.
    assert closes(out) == [19.5, 20.0]


# --- holdings across actions ----------------------------------------------------------


def test_holding_across_a_split_and_an_ex_dividend_date() -> None:
    shares, cash = 10.0, 0.0
    shares, cash = apply_actions_to_holding(shares, cash, [split("XYZ", SPLIT_EX, 4.0)])
    assert (shares, cash) == (40.0, 0.0)
    shares, cash = apply_actions_to_holding(shares, cash, [dividend("XYZ", DIV_EX, 0.54)])
    assert shares == 40.0
    assert cash == pytest.approx(21.6)
    # Value is conserved through the ex-dividend open: 40 * (27 - 0.54) + 21.6 = 40 * 27.
    assert shares * (27.0 - 0.54) + cash == pytest.approx(40 * 27.0)


def test_a_short_pays_the_dividend() -> None:
    shares, cash = apply_actions_to_holding(-10.0, 1000.0, [dividend("XYZ", DIV_EX, 0.54)])
    assert shares == -10.0
    assert cash == pytest.approx(1000.0 - 5.4)


def test_same_day_split_applies_before_the_dividend() -> None:
    acts = [dividend("R", SESSIONS[1], 0.5), split("R", SESSIONS[1], 0.1)]
    shares, cash = apply_actions_to_holding(100.0, 0.0, acts)
    assert shares == pytest.approx(10.0)
    assert cash == pytest.approx(5.0)


def test_holding_refuses_actions_from_different_days() -> None:
    with pytest.raises(ValueError, match="more than one ex-date"):
        apply_actions_to_holding(1.0, 0.0, [split("A", SESSIONS[0], 2), split("A", SESSIONS[1], 2)])


# --- validation -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"low": 0.0}, "non-positive"),
        ({"high": 50.0}, "outside the low-high range"),
        ({"volume": -1.0}, "negative volume"),
    ],
)
def test_bad_bars_are_rejected(change: dict[str, float], problem: str) -> None:
    from dataclasses import replace

    b = replace(bar("XYZ", SESSIONS[0], 100.0), **change)  # type: ignore[arg-type]
    assert problem in (bar_problem(b) or "")
    with pytest.raises(ValueError, match=problem):
        PriceStore(connect(":memory:")).write_bars([b], NOW)


def test_bad_actions_are_rejected() -> None:
    with pytest.raises(ValueError, match="bad split"):
        split("XYZ", SPLIT_EX, 0.0)
    with pytest.raises(ValueError, match="bad dividend"):
        dividend("XYZ", DIV_EX, -1.0)


def test_last_bar_on_or_before(store: PriceStore) -> None:
    as_of = calendar.session_close(SESSIONS[-1])
    got = store.last_bar_on_or_before("XYZ", date(2021, 3, 7), as_of)  # a Sunday
    assert got is not None
    assert got.session == date(2021, 3, 5)
    assert store.last_bar_on_or_before("XYZ", date(2021, 2, 1), as_of) is None


# --- earlier versions of auctions and actions ----------------------------------------


def test_a_snapshot_keeps_auction_prices_and_actions_as_first_stored(store: PriceStore) -> None:
    from praxis.backtest.data import MemoryPrices
    from praxis.store.prices import OpeningAuction

    def auction(price: float) -> OpeningAuction:
        return OpeningAuction("XYZ", SESSIONS[2], price, 500.0, "Q", "test",
                              calendar.session_open(SESSIONS[2]))  # fmt: skip

    store.write_auctions([auction(103.5)], NOW)
    later = NOW + timedelta(days=30)
    store.write_auctions([auction(103.5)], later)  # unchanged: nothing recorded
    assert store.auction_revisions("XYZ", SESSIONS[0], SESSIONS[-1]) == []
    store.write_auctions([auction(104.5)], later)  # a correction
    # The dividend is corrected (new amount, new id) and the split removed.
    store.reconcile_actions(["XYZ"], SESSIONS[0], SESSIONS[-1],
                            [dividend("XYZ", DIV_EX, 0.60, "d2")], later)  # fmt: skip
    # A later write that only adds records nothing.
    store.write_actions([dividend("XYZ", date(2021, 6, 1), 0.55, "d3")], later)
    assert len(store.action_changes(["XYZ"])) == 1

    market = MemoryPrices.from_store(store, ["XYZ"], SESSIONS[0], SESSIONS[-1])
    fit = calendar.session_close(SESSIONS[-1])  # a fit made long before the corrections
    then = market.as_of(fit)
    assert then.open_price("XYZ", SESSIONS[2]) == 103.5
    assert sorted((a.id, a.cash) for a in then.actions("XYZ", fit)) == [
        ("d1", 0.54), ("s1", None)
    ]  # fmt: skip
    now = market.as_of(later + timedelta(days=1))
    assert now.open_price("XYZ", SESSIONS[2]) == 104.5
    assert sorted(a.id for a in now.actions("XYZ", later)) == ["d2", "d3"]


def test_a_removal_is_undone_for_earlier_reads(store: PriceStore) -> None:
    from praxis.backtest.data import MemoryPrices

    later = NOW + timedelta(days=10)
    assert store.remove_actions(["d1"], later) == 1
    market = MemoryPrices.from_store(store, ["XYZ"], SESSIONS[0], SESSIONS[-1])
    fit = calendar.session_close(SESSIONS[-1])
    assert sorted(a.id for a in market.as_of(fit).actions("XYZ", fit)) == ["d1", "s1"]
    assert sorted(a.id for a in market.actions("XYZ", later)) == ["s1"]


def test_an_action_moved_across_the_window_and_an_availability_change_are_undone(
    store: PriceStore,
) -> None:
    from praxis.backtest.data import MemoryPrices

    later = NOW + timedelta(days=5)
    # The vendor moves d1's ex-date out of March into April; an April-only download
    # brings it under the same id.
    april = date(2021, 4, 1)
    store.reconcile_actions(["XYZ"], april, date(2021, 4, 30),
                            [dividend("XYZ", april, 0.54, "d1")], later)  # fmt: skip
    # And the split is re-sent with only a later availability time.
    moved = CorporateAction("s1", "XYZ", "split", SPLIT_EX, 4.0, None, None, None, "test",
                            calendar.session_open(SPLIT_EX) + timedelta(days=1))  # fmt: skip
    store.write_actions([moved], later)
    assert len(store.action_changes(["XYZ"])) == 2
    fit = calendar.session_close(SESSIONS[-1])
    then = {a.id: a for a in store.actions("XYZ", fit)}
    assert then["d1"].ex_date == DIV_EX
    assert then["s1"].available_at == calendar.session_open(SPLIT_EX)
    # The ordinary point-in-time reader of a snapshot used for decisions agrees.
    market = MemoryPrices.from_store(store, ["XYZ"], SESSIONS[0], SESSIONS[-1])
    assert {a.id: a.ex_date for a in market.actions("XYZ", fit)} == {
        "s1": SPLIT_EX, "d1": DIV_EX
    }  # fmt: skip
    # Same rows written again record nothing.
    store.write_actions([moved], later + timedelta(days=1))
    assert len(store.action_changes(["XYZ"])) == 2


def test_a_snapshot_before_the_open_has_no_auction_price_for_that_day(
    store: PriceStore,
) -> None:
    from praxis.backtest.data import MemoryPrices
    from praxis.store.prices import OpeningAuction

    d = SESSIONS[2]
    store.write_auctions([OpeningAuction("XYZ", d, 103.9, 500.0, "Q", "test",
                                         calendar.session_open(d))], NOW)  # fmt: skip
    market = MemoryPrices.from_store(store, ["XYZ"], SESSIONS[0], SESSIONS[-1])
    before = market.as_of(calendar.session_open(d) - timedelta(minutes=1))
    after = market.as_of(calendar.session_open(d))
    assert not before.has_auction("XYZ", d)
    assert after.has_auction("XYZ", d)


def test_an_action_moved_to_another_ticker_is_undone_for_both(store: PriceStore) -> None:
    from praxis.backtest.data import MemoryPrices

    fit = calendar.session_close(SESSIONS[-1])
    later = NOW + timedelta(days=5)
    # The vendor later files d1 under ABC instead of XYZ, with the same id.
    store.write_actions([dividend("ABC", DIV_EX, 0.54, "d1")], later)
    for read in (store.actions, MemoryPrices.from_store(
            store, ["XYZ", "ABC"], SESSIONS[0], SESSIONS[-1]).actions):  # fmt: skip
        assert [a.id for a in read("ABC", fit)] == []
        assert "d1" in [a.id for a in read("XYZ", fit)]


def test_a_snapshot_keeps_an_auction_price_hidden_until_it_printed(store: PriceStore) -> None:
    from praxis.backtest.data import MemoryPrices
    from praxis.store.prices import OpeningAuction

    d = SESSIONS[2]
    printed = calendar.session_open(d) + timedelta(minutes=3)
    store.write_auctions([OpeningAuction("XYZ", d, 103.9, 500.0, "Q", "test", printed)], NOW)
    market = MemoryPrices.from_store(store, ["XYZ"], SESSIONS[0], SESSIONS[-1])
    assert not market.as_of(printed - timedelta(seconds=1)).has_auction("XYZ", d)
    assert market.as_of(printed).has_auction("XYZ", d)


def test_an_auction_inside_a_second_is_hidden_until_that_second_ends(store: PriceStore) -> None:
    from praxis.backtest.data import MemoryPrices
    from praxis.store.prices import OpeningAuction

    d = SESSIONS[2]
    whole = calendar.session_open(d)
    printed = whole + timedelta(milliseconds=900)
    store.write_auctions([OpeningAuction("XYZ", d, 103.9, 500.0, "Q", "test", printed)], NOW)
    market = MemoryPrices.from_store(store, ["XYZ"], SESSIONS[0], SESSIONS[-1])
    assert not market.as_of(whole + timedelta(milliseconds=100)).has_auction("XYZ", d)
    assert market.as_of(whole + timedelta(seconds=1)).has_auction("XYZ", d)


def test_a_ticker_move_split_across_downloads_is_undone() -> None:
    store = PriceStore(connect(":memory:"))
    ex = date(2026, 12, 10)
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    t1 = datetime(2027, 2, 1, tzinfo=UTC)
    d1 = CorporateAction("d1", "AAA", "cash_dividend", ex, None, 0.5, None, None, "t", t0)
    store.write_actions([d1], t0)
    # February: one download drops d1 from AAA; a later one files it under BBB.
    store.reconcile_actions(["AAA"], ex, ex, [], t1)
    moved = CorporateAction("d1", "BBB", "cash_dividend", ex, None, 0.5, None, None, "t", t0)
    store.reconcile_actions(["BBB"], ex, ex, [moved], t1 + timedelta(minutes=5))
    january = datetime(2027, 1, 15, tzinfo=UTC)
    assert [a.symbol for a in store.actions("AAA", january)] == ["AAA"]
    assert store.actions("BBB", january) == []
    assert [a.symbol for a in store.actions("BBB", t1 + timedelta(hours=1))] == ["BBB"]
