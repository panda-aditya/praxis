from __future__ import annotations

from datetime import date

import pytest

from praxis import calendar
from praxis.backtest.data import MemoryPrices
from praxis.research.executable import ahead, composite, labels
from praxis.store.prices import Bar, CorporateAction
from praxis.universe import Constituent, Universe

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
