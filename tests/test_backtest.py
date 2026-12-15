from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime

import pytest

from praxis import calendar
from praxis.backtest.costs import CostModel, protection_price
from praxis.backtest.data import MemoryPrices
from praxis.backtest.engine import Config, Result, run
from praxis.backtest.pit import Guard, LookAheadError, PointInTime
from praxis.backtest.strategy import Book, is_rebalance
from praxis.research.report import holding_return
from praxis.store.prices import Adjustment, Bar, CorporateAction
from praxis.universe import Constituent, Event, Universe

MON, TUE, WED, THU, FRI = (date(2024, 3, d) for d in (4, 5, 6, 7, 8))
UNIVERSE = Universe(
    [Constituent("A", "Alpha", "1"), Constituent("B", "Beta", "2")], date(2024, 12, 31), []
)
COSTS = CostModel(half_spread_bps=5.0, slippage_bps=5.0, borrow_bps_per_year=360.0)


def bar(symbol: str, d: date, open_: float, close: float) -> Bar:
    return Bar(symbol, d, open_, max(open_, close), min(open_, close), close, 1000.0, None,
               None, "test", calendar.session_close(d))  # fmt: skip


def split(symbol: str, ex: date, ratio: float) -> CorporateAction:
    return CorporateAction(f"s-{symbol}-{ex}", symbol, "split", ex, ratio, None, None, None,
                           "test", calendar.session_open(ex))  # fmt: skip


def dividend(symbol: str, ex: date, cash: float) -> CorporateAction:
    return CorporateAction(f"d-{symbol}-{ex}", symbol, "cash_dividend", ex, None, cash, None,
                           None, "test", calendar.session_open(ex))  # fmt: skip


A_BARS = [bar("A", MON, 100, 100), bar("A", TUE, 101, 102), bar("A", WED, 103, 104),
          bar("A", THU, 99, 98), bar("A", FRI, 98, 97)]  # fmt: skip
B_BARS = [bar("B", MON, 50, 50), bar("B", TUE, 49, 48), bar("B", WED, 50, 51),
          bar("B", THU, 48, 47), bar("B", FRI, 47, 46)]  # fmt: skip


@dataclass
class EnterThenHold:
    """Takes the given weights at the first decision, then holds."""

    weights: Mapping[str, float]
    name: str = "enter-then-hold"
    calls: int = 0

    def target_weights(self, pit: PointInTime, book: Book) -> Mapping[str, float]:
        self.calls += 1
        if self.calls == 1:
            return self.weights
        return {s: book.weight(s) for s in book.shares}


def backtest(
    strategy: EnterThenHold,
    bars: list[Bar],
    actions: list[CorporateAction] | None = None,
    end: date = THU,
    **config: object,
) -> Result:
    cfg = replace(Config(MON, end, capital=10_000.0, costs=COSTS), **config)  # type: ignore[arg-type]
    return run(strategy, MemoryPrices(bars, actions or []), UNIVERSE, cfg)


# --- the gate ---------------------------------------------------------------------------


def test_two_stock_toy_matches_hand_computed_pnl_to_the_cent() -> None:
    r = backtest(EnterThenHold({"A": 0.5, "B": -0.5}), A_BARS + B_BARS)
    # Monday close: buy 50 A (limit 105.00), short 100 B (limit 47.50).
    # Tuesday open: A fills at 101 (5,050 + 5.05 cost), B at 49 (4,900 - 4.90 cost).
    #   cash 10,000 - 5,055.05 + 4,895.10 = 9,840.05; close: + 50*102 - 100*48 = 10,140.05
    # Wednesday: borrow 4,800 * 3.6% / 360 = 0.48; equity 9,839.57 + 5,200 - 5,100 = 9,939.57
    # Thursday: borrow 5,100 * 3.6% / 360 = 0.51; equity 9,839.06 + 4,900 - 4,700 = 10,039.06
    assert [round(d.equity, 2) for d in r.days] == [10_000.00, 10_140.05, 9_939.57, 10_039.06]
    assert [round(d.cash, 2) for d in r.days] == [10_000.00, 9_840.05, 9_839.57, 9_839.06]
    assert [(f.symbol, f.side, f.quantity, f.price, round(f.cost, 2)) for f in r.fills] == [
        ("A", "buy", 50.0, 101.0, 5.05),
        ("B", "sell", 100.0, 49.0, 4.90),
    ]
    assert [round(d.borrow_costs, 2) for d in r.days] == [0.0, 0.0, 0.48, 0.51]


def test_a_leaky_strategy_must_raise() -> None:
    @dataclass
    class PeeksAtTomorrow:
        name: str = "leaky"

        def target_weights(self, pit: PointInTime, book: Book) -> Mapping[str, float]:
            tomorrow = calendar.next_session(pit.session)
            bars = pit.bars("A", pit.session, tomorrow)
            return {"A": 1.0 if bars[-1].close > bars[0].close else -1.0}

    with pytest.raises(LookAheadError, match="asked for data through"):
        run(PeeksAtTomorrow(), MemoryPrices(A_BARS), UNIVERSE, Config(MON, THU))


def test_a_store_that_leaks_future_rows_is_caught() -> None:
    class LeakyPrices(MemoryPrices):
        def bars(
            self, symbol: str, start: date, end: date, as_of: datetime,
            adjustment: Adjustment = "raw",
        ) -> list[Bar]:  # fmt: skip
            return [b for b in A_BARS if start <= b.session]  # ignores as_of and end

    @dataclass
    class Reads:
        name: str = "reads"

        def target_weights(self, pit: PointInTime, book: Book) -> Mapping[str, float]:
            pit.bars("A", MON)
            return {}

    with pytest.raises(LookAheadError, match="became available"):
        run(Reads(), LeakyPrices(A_BARS), UNIVERSE, Config(MON, THU))


def test_an_open_beyond_the_limit_leaves_the_order_unfilled() -> None:
    gapped = [bar("A", MON, 100, 100), bar("A", TUE, 106, 107), bar("A", WED, 107, 108)]
    r = backtest(EnterThenHold({"A": 0.5}), gapped, end=WED)
    assert r.fills == []
    assert [(u.symbol, u.reason, u.limit, u.open) for u in r.unfilled] == [
        ("A", "open beyond limit", 105.0, 106.0)
    ]
    assert [d.equity for d in r.days] == [10_000.0, 10_000.0, 10_000.0]


def test_a_held_stock_whose_prices_stop_is_closed_at_its_last_price() -> None:
    # A collapses to 40 on Wednesday, then has no more bars.
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 101, 102), bar("A", WED, 50, 40)]
    r = backtest(EnterThenHold({"A": 0.5}), bars, end=FRI)
    # 50 shares bought at 101 (cost 5.05). Thursday: no bar, held at 40.
    # Thursday's close closes them at 40 (2,000, cost 2.00), booked on Thursday.
    assert [round(d.equity, 2) for d in r.days] == [
        10_000.00, 10_044.95, 6_944.95, 6_942.95, 6_942.95,
    ]  # fmt: skip
    thursday = r.days[3]
    assert (round(thursday.trading_costs, 2), thursday.traded_notional) == (2.00, 2_000.0)
    kinds = [(e.session, e.symbol, e.kind) for e in r.events]
    assert (THU, "A", "no bar") in kinds
    assert (THU, "A", "closed at last price") in kinds
    loss = 10_000.0 - r.final_equity
    assert round(loss, 2) == round(50 * (101 - 40) + 5.05 + 2.00, 2)


def test_same_inputs_give_the_same_pinned_hash() -> None:
    first = backtest(EnterThenHold({"A": 0.5, "B": -0.5}), A_BARS + B_BARS, end=FRI)
    again = backtest(EnterThenHold({"A": 0.5, "B": -0.5}), A_BARS + B_BARS, end=FRI)
    assert first.digest() == again.digest()
    assert first.digest() == PINNED


PINNED = "8807d49498d2f2e67e3d6b9fcac151f3b69a1870a7f362158ac7d4d356aeb522"


# --- corporate actions ------------------------------------------------------------------


def test_a_split_scales_holdings_and_keeps_equity() -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 101, 102), bar("A", WED, 51.5, 52),
            bar("A", THU, 52, 53)]  # fmt: skip
    r = backtest(EnterThenHold({"A": 0.5}), bars, [split("A", WED, 2.0)])
    # 50 shares become 100 at Wednesday's open; equity follows the post-split prices.
    assert [round(d.long_value, 2) for d in r.days] == [0.0, 5_100.0, 5_200.0, 5_300.0]
    assert (WED, "A", "split") in [(e.session, e.symbol, e.kind) for e in r.events]


def test_a_split_at_the_open_adjusts_the_pending_order() -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 51, 52), bar("A", WED, 52, 52)]
    r = backtest(EnterThenHold({"A": 0.5}), bars, [split("A", TUE, 2.0)], end=WED)
    # Decided Monday as 50 shares, limit 105; the 2-for-1 split makes it 100 at 52.50.
    assert [(f.quantity, f.price) for f in r.fills] == [(100.0, 51.0)]


def test_a_short_pays_the_dividend_and_a_long_receives_it() -> None:
    actions = [dividend("A", WED, 1.0), dividend("B", WED, 0.5)]
    r = backtest(EnterThenHold({"A": 0.5, "B": -0.5}), A_BARS + B_BARS, actions)
    assert round(r.days[2].dividends, 2) == round(50 * 1.0 - 100 * 0.5, 2)


# --- smaller pieces ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "reference", "band", "limit"),
    [
        ("buy", 100.0, 500.0, 105.0),
        ("sell", 100.0, 500.0, 95.0),
        ("buy", 33.33, 500.0, 34.99),  # 34.9965 rounds down: never beyond the band
        ("sell", 33.33, 500.0, 31.67),  # 31.6635 rounds up
    ],
)
def test_protection_price(side: str, reference: float, band: float, limit: float) -> None:
    assert protection_price(side, reference, band) == limit  # type: ignore[arg-type]


def test_rebalance_schedules() -> None:
    assert is_rebalance(FRI, date(2024, 3, 11), "weekly")
    assert not is_rebalance(THU, FRI, "weekly")
    assert is_rebalance(date(2024, 2, 29), date(2024, 3, 1), "monthly")
    assert not is_rebalance(MON, TUE, "monthly")


def test_whole_shares_round_toward_zero() -> None:
    r = backtest(EnterThenHold({"A": 0.333, "B": -0.333}), A_BARS + B_BARS, end=TUE)
    # 3,330 / 100 = 33.3 -> 33 long; 3,330 / 50 = 66.6 -> 66 short.
    assert [(f.symbol, f.quantity) for f in r.fills] == [("A", 33.0), ("B", 66.0)]


def test_guard_checks_every_row() -> None:
    g = Guard(calendar.session_close(MON))
    assert g.rows(A_BARS[:1]) == A_BARS[:1]
    with pytest.raises(LookAheadError):
        g.rows(A_BARS[:2])


@dataclass
class Recorder:
    name: str = "recorder"
    seen: list[tuple[date, float]] = field(default_factory=list)

    def target_weights(self, pit: PointInTime, book: Book) -> Mapping[str, float]:
        self.seen.append((pit.session, pit.bars("A", MON)[-1].close))
        return {}


def test_strategies_see_split_adjusted_history_known_at_the_decision() -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 101, 102), bar("A", WED, 51.5, 52)]
    rec = Recorder()
    run(rec, MemoryPrices(bars, [split("A", WED, 2.0)]), UNIVERSE, Config(MON, WED))
    # At Tuesday's close the split is not yet known: last close 102. On Wednesday it is.
    assert rec.seen == [(MON, 100.0), (TUE, 102.0)]
    pit = PointInTime(WED, UNIVERSE, MemoryPrices(bars, [split("A", WED, 2.0)]))
    assert [b.close for b in pit.bars("A", MON)] == [50.0, 51.0, 52.0]


# --- review fixes ------------------------------------------------------------------------


@pytest.mark.parametrize("ids", [("a", "b"), ("b", "a")])
def test_a_split_and_dividend_on_one_day_apply_split_first_whatever_their_ids(
    ids: tuple[str, str],
) -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 101, 102), bar("A", WED, 51, 51),
            bar("B", MON, 50, 50), bar("B", TUE, 50, 50), bar("B", WED, 25, 25)]  # fmt: skip
    acts = [
        replace(split("A", WED, 2.0), id=ids[0]),
        replace(dividend("A", WED, 1.0), id=ids[1]),
        replace(split("B", WED, 2.0), id=ids[1]),
        replace(dividend("B", WED, 0.5), id=ids[0]),
    ]
    r = backtest(EnterThenHold({"A": 0.505, "B": -0.25}), bars, acts, end=WED)
    # Long 50 A -> 100 A, $1 per new share: +100. Short 50 B -> -100 B, $0.5: -50.
    assert [(f.symbol, f.quantity) for f in r.fills] == [("A", 50.0), ("B", 50.0)]
    assert r.days[2].dividends == pytest.approx(100.0 - 50.0)


def test_a_rename_carries_the_holding_to_the_new_ticker() -> None:
    universe = Universe(
        [Constituent("AA", "Alpha", "1")], date(2024, 12, 31),
        [Event(WED, "rename", "A", "AA", "Alpha", "test", "")],
    )  # fmt: skip
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 101, 102),
            bar("AA", WED, 103, 104), bar("AA", THU, 99, 98)]  # fmt: skip
    cfg = Config(MON, THU, capital=10_000.0, costs=COSTS)
    r = run(EnterThenHold({"A": 0.5}), MemoryPrices(bars), universe, cfg)
    assert (WED, "A", "renamed") in [(e.session, e.symbol, e.kind) for e in r.events]
    assert all(e.kind != "closed at last price" for e in r.events)
    # 50 shares bought at 101 are worth 50 * 98 on Thursday.
    assert r.days[-1].long_value == pytest.approx(50 * 98.0)


def test_an_action_under_the_old_ticker_on_the_rename_day_reaches_the_holding() -> None:
    universe = Universe(
        [Constituent("AA", "Alpha", "1")], date(2024, 12, 31),
        [Event(WED, "rename", "A", "AA", "Alpha", "test", "")],
    )  # fmt: skip
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 101, 102),
            bar("AA", WED, 80, 81), bar("AA", THU, 80, 80)]  # fmt: skip
    spin_off = dividend("A", WED, 22.0)  # filed under the parent's old ticker
    cfg = Config(MON, THU, capital=10_000.0, costs=COSTS)
    r = run(EnterThenHold({"A": 0.5}), MemoryPrices(bars, [spin_off]), universe, cfg)
    assert r.days[2].dividends == pytest.approx(50 * 22.0)


def test_the_view_hides_todays_volume_and_its_sources() -> None:
    pit = PointInTime(WED, UNIVERSE, MemoryPrices(A_BARS))
    bars = pit.bars("A", MON)
    assert [b.volume for b in bars] == [1000.0, 1000.0, None]
    assert bars[-1].close == 104
    assert not hasattr(pit, "prices")
    assert not hasattr(pit, "universe")


def test_the_view_shows_no_action_before_its_ex_date() -> None:
    early = replace(split("A", THU, 2.0), available_at=calendar.session_open(MON))
    pit = PointInTime(WED, UNIVERSE, MemoryPrices(A_BARS, [early]))
    assert pit.actions("A") == []


def test_history_follows_the_company_across_a_ticker_change() -> None:
    universe = Universe(
        [Constituent("AA", "Alpha", "1")], date(2024, 12, 31),
        [Event(WED, "rename", "A", "AA", "Alpha", "test", "")],
    )  # fmt: skip
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 101, 102),
            # Before the change, "AA" was another security's ticker: never mixed in.
            bar("AA", MON, 1, 1), bar("AA", TUE, 1, 1),
            bar("AA", WED, 103, 104), bar("AA", THU, 52, 52)]  # fmt: skip
    actions = [
        # Filed under the old ticker on the day of the change (a spin-off on the day of
        # a new name): this stock's, priced off A's Tuesday close.
        dividend("A", WED, 1.02),
        split("AA", THU, 2.0),  # after the change: also scales A's earlier prices
        dividend("A", THU, 5.0),  # "A" after the change is not this company
        dividend("AA", TUE, 9.0),  # nor is "AA" before it
    ]
    prices = MemoryPrices(bars, actions)
    pit = PointInTime(THU, universe, prices)
    raw = pit.bars("AA", MON, THU, "raw")
    assert [(b.symbol, b.close) for b in raw] == [("AA", 100), ("AA", 102), ("AA", 104), ("AA", 52)]
    assert [b.close for b in pit.bars("AA", MON, THU, "split")] == [50, 51, 52, 52]
    total = [b.close for b in pit.bars("AA", MON, THU, "total")]
    assert total == pytest.approx([50 * 0.99, 51 * 0.99, 52, 52])
    # The window can start after the change and still use it for adjustment.
    assert [b.close for b in pit.bars("AA", WED, THU, "split")] == [52, 52]
    # On Tuesday the change is not yet known: "AA" is read as it traded then.
    tuesday = PointInTime(TUE, universe, prices)
    assert [b.close for b in tuesday.bars("AA", MON, TUE, "raw")] == [1, 1]


def test_history_of_a_reused_ticker_starts_when_the_earlier_company_left_it() -> None:
    universe = Universe(
        [Constituent("TT", "Trane", "1"), Constituent("IR", "Ingersoll Rand", "2")],
        date(2024, 12, 31),
        [Event(WED, "rename", "IR", "TT", "Trane", "test", ""),
         Event(THU, "add", "IR", "", "Ingersoll Rand", "test", "")],
    )  # fmt: skip
    bars = [bar("IR", MON, 130, 130), bar("IR", TUE, 129, 129),  # the earlier company
            bar("TT", WED, 100, 101), bar("IR", WED, 33, 33), bar("IR", THU, 32, 31)]  # fmt: skip
    pit = PointInTime(THU, universe, MemoryPrices(bars, [dividend("IR", TUE, 1.0)]))
    assert [b.close for b in pit.bars("IR", MON, THU, "total")] == [33, 31]
    assert [b.close for b in pit.history("IR", 4)] == [33, 31]
    assert [b.close for b in pit.bars("TT", MON, THU, "raw")] == [130, 129, 101]


def test_orders_fill_at_the_opening_auction_price_when_it_is_known() -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 101, 102), bar("A", WED, 102, 103)]
    cfg = Config(MON, WED, capital=10_000.0, costs=COSTS)
    # Tuesday's auction cleared at 100.5, inside the day's range: the fill price.
    market = MemoryPrices(bars, [], {"A": {TUE: 100.5}})
    r = run(EnterThenHold({"A": 0.5}), market, UNIVERSE, cfg)
    assert [(f.session, f.price) for f in r.fills] == [(TUE, 100.5)]
    # An auction price outside the day's traded range is not trusted: the bar's open.
    market = MemoryPrices(bars, [], {"A": {TUE: 90.0}})
    r = run(EnterThenHold({"A": 0.5}), market, UNIVERSE, cfg)
    assert [(f.session, f.price) for f in r.fills] == [(TUE, 101.0)]
    # No auction price: the bar's open.
    r = run(EnterThenHold({"A": 0.5}), MemoryPrices(bars), UNIVERSE, cfg)
    assert [f.price for f in r.fills] == [101.0]


def test_a_window_before_a_reused_tickers_change_reads_the_right_company() -> None:
    universe = Universe(
        [Constituent("TT", "Trane", "1"), Constituent("IR", "Ingersoll Rand", "2")],
        date(2024, 12, 31),
        [Event(WED, "rename", "IR", "TT", "Trane", "test", ""),
         Event(THU, "add", "IR", "", "Ingersoll Rand", "test", "")],
    )  # fmt: skip
    bars = [bar("IR", MON, 100, 100), bar("IR", TUE, 101, 102),  # the old company
            bar("TT", WED, 103, 104), bar("IR", WED, 30, 31), bar("IR", THU, 31, 32),
            bar("TT", THU, 104, 105)]  # fmt: skip
    pit = PointInTime(THU, universe, MemoryPrices(bars))
    # At Thursday's close, Monday to Tuesday: Trane traded as IR; the new IR did not exist.
    assert [b.close for b in pit.bars("TT", MON, TUE)] == [100, 102]
    assert pit.bars("IR", MON, TUE) == []
    assert pit.ticker_now("IR", TUE) == "TT"


def test_research_returns_include_old_ticker_actions_on_the_rename_day() -> None:
    universe = Universe(
        [Constituent("AA", "Alpha", "1")], date(2024, 12, 31),
        [Event(WED, "rename", "A", "AA", "Alpha", "test", "")],
    )  # fmt: skip
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 101, 102),
            bar("AA", WED, 80, 81), bar("AA", THU, 80, 80)]  # fmt: skip
    market = MemoryPrices(bars, [dividend("A", WED, 22.0)])  # filed under the old ticker
    r = holding_return(market, universe, "A", TUE, THU)
    assert r is not None
    assert r[1] == "AA"
    assert r[0] == pytest.approx((80 + 22) / 102 - 1)


def test_a_distribution_valued_after_its_ex_date_is_counted_only_from_then() -> None:
    # A pays a distribution on Wednesday that is first valued at Friday's open.
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 101, 100), bar("A", WED, 90, 90),
            bar("A", THU, 90, 90), bar("A", FRI, 90, 90)]  # fmt: skip
    late = replace(dividend("A", WED, 10.0), available_at=calendar.session_open(FRI))
    r = backtest(EnterThenHold({"A": 0.5}), bars, [late], end=FRI)
    held = 50.0  # bought Tuesday at 101
    assert [f.quantity for f in r.fills] == [held]
    # Wednesday and Thursday: the shares are worth 90 and the 10 is not yet known.
    assert [d.dividends for d in r.days] == [0.0, 0.0, 0.0, 0.0, held * 10.0]
    assert r.days[3].equity == pytest.approx(r.days[3].cash + held * 90.0)
    assert r.days[4].equity - r.days[3].equity == pytest.approx(held * 10.0)


def test_which_opening_price_fills_does_not_depend_on_trading_after_the_open() -> None:
    # A buy limited at 105 (5% over Monday's 100 close). Tuesday's auction cleared at 102,
    # its first trade was 100; whether the day later traded up to 103 or 120 must not matter.
    cfg = Config(MON, WED, capital=10_000.0, costs=COSTS)
    fills = []
    for high in (103.0, 120.0):
        tue = replace(bar("A", TUE, 100, 101), high=high)
        bars = [bar("A", MON, 100, 100), tue, bar("A", WED, 101, 101)]
        market = MemoryPrices(bars, [], {"A": {TUE: 102.0}})
        fills.append([f.price for f in run(EnterThenHold({"A": 0.5}), market, UNIVERSE, cfg).fills])
    assert fills == [[102.0], [102.0]]


# --- the final review's fixes -----------------------------------------------------------


def test_research_returns_count_a_late_valued_distribution_only_once_known() -> None:
    # A pays 10 a share on Wednesday, first valued at Friday's open.
    bars = [bar("A", d, 100, 100) for d in (MON, TUE, WED, THU, FRI)]
    late = replace(dividend("A", WED, 10.0), available_at=calendar.session_open(FRI))
    market = MemoryPrices(bars, [late])
    # Tuesday to Thursday: the holder is owed it, but its value is not known by Thursday.
    r = holding_return(market, UNIVERSE, "A", TUE, THU)
    assert r is not None
    assert r[0] == pytest.approx(0.0)
    # Carried over into Thursday to Friday, it is paid when its value becomes known.
    r = holding_return(market, UNIVERSE, "A", THU, FRI, held=True)
    assert r is not None
    assert r[0] == pytest.approx(0.10)
    # A new buyer at Thursday's close bought after the ex-date and is owed nothing.
    r = holding_return(market, UNIVERSE, "A", THU, FRI)
    assert r is not None
    assert r[0] == pytest.approx(0.0)
    # Known within the period, it counts there.
    r = holding_return(market, UNIVERSE, "A", TUE, FRI)
    assert r is not None
    assert r[0] == pytest.approx(0.10)


def test_an_announced_split_changes_no_price_before_its_ex_date() -> None:
    # A 2-for-1 split on Thursday, known since Monday's open.
    early = replace(split("A", THU, 2.0), available_at=calendar.session_open(MON))
    market = MemoryPrices(A_BARS, [early])
    wed = calendar.session_close(WED)
    assert [b.close for b in market.bars("A", MON, WED, wed, "split")] == [100, 102, 104]
    thu = calendar.session_close(THU)
    assert [b.close for b in market.bars("A", MON, THU, thu, "split")] == [50, 51, 52, 98]


def test_a_disputed_auction_fills_at_the_worse_price_for_the_order() -> None:
    market = MemoryPrices(A_BARS, [], {"A": {TUE: 107.0, WED: 103.5}})
    # Tuesday's first trade was 101; an auction 6% away is unresolved.
    assert market.open_price("A", TUE, "buy") == 107.0
    assert market.open_price("A", TUE, "sell") == 101.0
    assert market.open_price("A", TUE) == 101.0
    # Within 5% the auction is the fill.
    assert market.open_price("A", WED, "buy") == 103.5
    assert market.open_price("A", WED, "sell") == 103.5


def test_a_decision_reads_the_bar_version_stored_at_the_time() -> None:
    old = bar("A", TUE, 101, 101.5)
    revised_at = calendar.session_close(THU)
    market = MemoryPrices(A_BARS, [], None, [(old, revised_at)])
    before = market.bars("A", TUE, TUE, calendar.session_close(WED))
    assert [b.close for b in before] == [101.5]
    after = market.bars("A", TUE, TUE, calendar.session_close(FRI))
    assert [b.close for b in after] == [102]


def test_closing_positions_follow_a_split() -> None:
    bars = [bar("A", MON, 100, 100), bar("A", TUE, 100, 100), bar("A", WED, 50, 50),
            bar("A", THU, 50, 50)]  # fmt: skip
    r = backtest(EnterThenHold({"A": 0.5}), bars, [split("A", WED, 2.0)])
    assert r.closing[MON] == {}
    assert r.closing[TUE] == {"A": 50.0}  # bought at Tuesday's open
    assert r.closing[WED] == {"A": 100.0}  # doubled by the split, with no fill
    assert r.closing[THU] == {"A": 100.0}


def test_decide_last_makes_the_last_sessions_decision_and_fills_nothing_more() -> None:
    plain = EnterThenHold({"A": 0.5})
    backtest(plain, A_BARS, end=MON)
    assert plain.calls == 0  # one session: no decision without decide_last
    eager = EnterThenHold({"A": 0.5})
    r = backtest(eager, A_BARS, end=MON, decide_last=True)
    assert eager.calls == 1
    assert r.fills == []
    # The same run to Tuesday fills that decision at Tuesday's open as before.
    later = backtest(EnterThenHold({"A": 0.5}), A_BARS, end=TUE, decide_last=True)
    assert [(f.session, f.symbol) for f in later.fills] == [(TUE, "A")]
    assert later.digest() == backtest(EnterThenHold({"A": 0.5}), A_BARS, end=TUE,
                                      decide_last=True).digest()  # fmt: skip
