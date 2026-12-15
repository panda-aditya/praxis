from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from praxis import calendar
from praxis.backtest.data import MemoryPrices
from praxis.research.executable import ahead, composite, known_at, labels
from praxis.store.prices import Bar, CorporateAction
from praxis.universe import Constituent, Event, Universe

MON, TUE, WED, THU, FRI = (date(2024, 3, d) for d in (4, 5, 6, 7, 8))
UNIVERSE = Universe(
    [Constituent("A", "Alpha", "1"), Constituent("B", "Beta", "2")], date(2024, 12, 31), []
)


def bar(symbol: str, d: date, open_: float, close: float) -> Bar:
    return Bar(symbol, d, open_, max(open_, close), min(open_, close), close, 1000.0, None,
               None, "test", calendar.session_close(d))  # fmt: skip


def split(symbol: str, ex: date, ratio: float) -> CorporateAction:
    return CorporateAction(f"s-{symbol}-{ex}", symbol, "split", ex, ratio, None, None, None,
                           "test", calendar.session_open(ex))  # fmt: skip


def test_the_executable_label_runs_from_open_to_open() -> None:
    # Decisions at Monday's and Wednesday's closes: bought at Tuesday's open, sold at
    # Thursday's open.
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 104, 105), bar("A", WED, 106, 110),
            bar("A", THU, 99, 98)]  # fmt: skip
    got = labels(MemoryPrices(bars), UNIVERSE, [MON, WED], {MON: ["A"], WED: ["A"]})
    assert got.close_to_close[MON]["A"] == pytest.approx(110 / 100 - 1)
    assert got.executable[MON]["A"] == pytest.approx(99 / 104 - 1)
    assert got.dropped == 0
    assert set(got.executable) == {MON}  # the last date has no label


def test_the_opening_auction_price_is_used_where_known() -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 104, 105), bar("A", WED, 106, 110),
            bar("A", THU, 99, 98)]  # fmt: skip
    market = MemoryPrices(bars, [], {"A": {TUE: 103.0, THU: 100.0}})
    got = labels(market, UNIVERSE, [MON, WED], {MON: ["A"]})
    assert got.executable[MON]["A"] == pytest.approx(100 / 103 - 1)


def test_a_split_at_the_entry_or_exit_open_drops_that_stock_period() -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 52, 53), bar("A", WED, 54, 55),
            bar("A", THU, 56, 57), bar("B", MON, 10, 10), bar("B", TUE, 11, 11),
            bar("B", WED, 12, 12), bar("B", THU, 13, 13)]  # fmt: skip
    market = MemoryPrices(bars, [split("A", TUE, 2.0)])
    got = labels(market, UNIVERSE, [MON, WED], {MON: ["A", "B"]})
    assert "A" not in got.executable[MON]
    assert got.close_to_close[MON]["A"] == pytest.approx(55 * 2 / 100 - 1)
    assert got.executable[MON]["B"] == pytest.approx(13 / 11 - 1)
    assert got.dropped == 1


def test_a_stock_with_no_exit_open_keeps_its_last_close() -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 101, 102), bar("A", WED, 103, 104)]
    got = labels(MemoryPrices(bars), UNIVERSE, [MON, WED], {MON: ["A"]})
    assert got.executable[MON]["A"] == pytest.approx(104 / 101 - 1)


def test_ahead_takes_the_label_k_periods_later_for_the_same_stock() -> None:
    dates = [MON, TUE, WED]
    panel = {MON: {"A": 0.1}, TUE: {"A": 0.2}, WED: {"A": 0.3}}
    assert ahead(panel, dates, 1) == panel
    assert ahead(panel, dates, 2) == {MON: {"A": 0.2}, TUE: {"A": 0.3}}
    assert ahead(panel, dates, 3) == {MON: {"A": 0.3}}
    with pytest.raises(ValueError, match="counts periods"):
        ahead(panel, dates, 0)


def test_the_composite_needs_three_scores_and_is_z_scored_again() -> None:
    scores = {
        "f1": {"A": 1.0, "B": -1.0, "C": 0.5},
        "f2": {"A": 1.0, "B": -1.0},
        "f3": {"A": 0.0, "B": -1.0, "C": 0.5},
        "f4": {"C": 2.0},
    }
    got = composite(scores)
    assert set(got) == {"A", "B", "C"}
    assert got["A"] > got["B"]
    assert got["C"] > got["A"]
    assert sum(got.values()) == pytest.approx(0.0)
    assert set(composite({"f1": {"A": 1.0, "B": 0.0}})) == {"A", "B"}  # fewer factors


def renamed_on(d: date) -> Universe:
    return Universe(
        [Constituent("A2", "Alpha", "1"), Constituent("B", "Beta", "2")],
        date(2024, 12, 31),
        [Event(d, "rename", "A", "A2", "Alpha", "test", "")],
    )


def test_a_rename_at_the_entry_or_exit_open_follows_the_stock() -> None:
    # Renamed at Tuesday's open: bought under the new ticker.
    bars = [bar("A", MON, 100, 100), bar("A2", TUE, 104, 105), bar("A2", WED, 106, 110),
            bar("A2", THU, 99, 98)]  # fmt: skip
    got = labels(MemoryPrices(bars), renamed_on(TUE), [MON, WED], {MON: ["A"]})
    assert got.executable[MON]["A"] == pytest.approx(99 / 104 - 1)
    # Renamed at Thursday's open: sold under the new ticker, not held at Wednesday's close.
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 104, 105), bar("A", WED, 106, 110),
            bar("A2", THU, 99, 98)]  # fmt: skip
    got = labels(MemoryPrices(bars), renamed_on(THU), [MON, WED], {MON: ["A"]})
    assert got.executable[MON]["A"] == pytest.approx(99 / 104 - 1)


def test_dividends_are_cash_and_miss_the_exit_gap() -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 100, 100), bar("A", WED, 98, 98),
            bar("A", THU, 49, 49)]  # fmt: skip
    pay = CorporateAction("d-A", "A", "cash_dividend", WED, None, 2.0, None, None, "test",
                          calendar.session_open(WED))  # fmt: skip
    got = labels(MemoryPrices(bars, [pay]), UNIVERSE, [MON, WED], {MON: ["A"]})
    # One share bought at 100, worth 49 at Thursday's open, plus the 2 paid in cash.
    assert got.executable[MON]["A"] == pytest.approx((49 + 2) / 100 - 1)


def test_a_stock_trading_at_exit_without_an_open_is_dropped() -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 104, 105), bar("A", WED, 106, 110),
            bar("A", THU, 0, 98)]  # fmt: skip
    got = labels(MemoryPrices(bars), UNIVERSE, [MON, WED], {MON: ["A"]})
    assert "A" not in got.executable[MON]
    assert got.dropped == 1


def test_a_label_is_known_only_once_every_bar_and_action_it_reads_is_stored() -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 104, 105), bar("A", WED, 106, 110),
            bar("A", THU, 99, 98)]  # fmt: skip
    fri = calendar.session_close(FRI)
    later = datetime(2024, 3, 20, tzinfo=UTC)
    plain = MemoryPrices(bars)
    assert known_at(plain, UNIVERSE, "A", (MON, WED), fri)
    # Thursday's exit bar not stored until after Thursday's close: not known at Wednesday's
    assert not known_at(plain, UNIVERSE, "A", (MON, WED), calendar.session_close(WED))
    # Tuesday's bar was revised on 20 March: a fit on Friday read the earlier version
    revised = MemoryPrices(bars, earlier_versions=[(bar("A", TUE, 103, 105), later)])
    assert not known_at(revised, UNIVERSE, "A", (MON, WED), fri)
    assert known_at(revised, UNIVERSE, "A", (MON, WED), later)
    # a split inside the period, published after Friday
    late = CorporateAction("s-late", "A", "split", WED, 2.0, None, None, None, "test", later)
    with_split = MemoryPrices(bars, [late])
    assert not known_at(with_split, UNIVERSE, "A", (MON, WED), fri)
    assert known_at(with_split, UNIVERSE, "A", (MON, WED), later)


def test_a_dividend_is_adjusted_against_the_reference_close_as_then_stored() -> None:
    # Monday's close was first stored as 50 and revised to 100 on 20 March; a $1 dividend
    # goes ex on Tuesday. Read before the revision, Monday is adjusted against 50.
    later = datetime(2024, 3, 20, tzinfo=UTC)
    div = CorporateAction("d", "A", "cash_dividend", TUE, None, 1.0, None, None, "test",
                          calendar.session_open(MON))  # fmt: skip
    market = MemoryPrices(
        [bar("A", MON, 100, 100), bar("A", TUE, 100, 100)],
        [div],
        earlier_versions=[(bar("A", MON, 50, 50), later)],
    )
    before = market.bars("A", MON, TUE, calendar.session_close(FRI), "total")
    assert before[0].close == pytest.approx(50 * (1 - 1 / 50))
    after = market.bars("A", MON, TUE, later, "total")
    assert after[0].close == pytest.approx(100 * (1 - 1 / 100))


def test_a_later_correction_leaves_a_fits_labels_unchanged() -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 104, 105), bar("A", WED, 106, 110),
            bar("A", THU, 99, 98), bar("B", MON, 50, 50), bar("B", TUE, 51, 51),
            bar("B", WED, 52, 52), bar("B", THU, 53, 53)]  # fmt: skip
    fri = calendar.session_close(FRI)
    later = datetime(2024, 3, 20, tzinfo=UTC)
    before = MemoryPrices(bars)
    # On 20 March the source revises A's Thursday bar (the exit open) and B's Wednesday
    # bar. The store keeps the replaced versions; the current bars carry the new values.
    revised = [b for b in bars if (b.symbol, b.session) not in {("A", THU), ("B", WED)}]
    revised += [bar("A", THU, 0, 98), bar("B", WED, 60, 60)]
    after = MemoryPrices(
        revised, earlier_versions=[(bar("A", THU, 99, 98), later), (bar("B", WED, 52, 52), later)]
    )
    tickers = {MON: ["A", "B"]}
    then = labels(before.as_of(fri), UNIVERSE, [MON, WED], tickers)
    again = labels(after.as_of(fri), UNIVERSE, [MON, WED], tickers)
    assert then.executable == again.executable
    assert set(then.executable[MON]) == {"A", "B"}
    # Read now, the correction does change the labels: A has no exit open any more.
    assert "A" not in labels(after, UNIVERSE, [MON, WED], tickers).executable[MON]
    # Nothing stored after the snapshot leaks in.
    assert before.as_of(calendar.session_close(WED)).bar("A", THU) is None
