"""What the live job reads: target weights from the local store, and announced splits.

``StoreTargets`` runs the same strategy object the backtester runs, on a
:class:`~praxis.backtest.pit.PointInTime` view fixed to the decision close, so live and
backtest decisions come from one code path. Closes are read through that view's guard,
so nothing that became known after the close is used, and equity is valued at those
closes (cash plus positions), not at the broker's after-hours marks. Prices must already
be ingested for the decision session (the workflow runs ``jobs/ingest_prices.py`` first);
if too few members have a close, the run stops rather than trade on stale data.

Held symbols are loaded whether or not they are still index members, so a stock that has
left the index can be valued and sold.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from praxis import calendar
from praxis.backtest.data import MemoryPrices, load_fundamentals
from praxis.backtest.pit import PointInTime
from praxis.backtest.strategy import Book, Schedule, Strategy, is_rebalance
from praxis.config import AlpacaKeys
from praxis.ingest.alpaca_bars import AlpacaData, http_fetch
from praxis.live.orders import RunError
from praxis.live.run_day import Targets
from praxis.portfolio.strategy import FactorPortfolio
from praxis.store.facts import FactStore
from praxis.store.prices import PriceStore
from praxis.store.schema import connect
from praxis.universe import CikMap, Universe

LOOKBACK = timedelta(days=400)


class StoreTargets:
    def __init__(
        self,
        db: Path,
        strategy: Strategy | None = None,
        schedule: Schedule = "monthly",
        min_coverage: float = 0.98,
    ) -> None:
        self.db = db
        self.strategy = strategy or FactorPortfolio()
        self.schedule = schedule
        self.min_coverage = min_coverage

    def targets(
        self,
        decision_session: date,
        positions: Mapping[str, Decimal],
        cash: Decimal,
        first_build: bool = False,
    ) -> Targets:
        d = decision_session
        if not self.db.exists():
            raise RunError(f"no store at {self.db}")
        universe = Universe.load().carried_forward(d)
        conn = connect(self.db)
        held = {s: q for s, q in positions.items() if q}
        members = universe.members(d)
        wanted = universe.history_tickers(members | set(held), d - LOOKBACK, d, d)
        market = MemoryPrices.from_store(PriceStore(conn), sorted(wanted), d - LOOKBACK, d)
        pit = PointInTime(d, universe, market, load_fundamentals(FactStore(conn), CikMap.load()))
        closes: dict[str, Decimal] = {}
        for symbol in sorted(members | set(held)):
            bars = pit.bars(symbol, d, d, adjustment="raw")
            if bars and bars[-1].session == d:
                closes[symbol] = Decimal(repr(bars[-1].close))
        have = sum(s in closes for s in members)
        if have < self.min_coverage * len(members):
            raise RunError(
                f"only {have} of {len(members)} members have a close for {d}: "
                "ingest prices before trading"
            )
        missing = sorted(s for s in held if s not in closes)
        if missing:
            raise RunError(f"held symbols with no close for {d}: {missing}")
        equity = cash + sum((q * closes[s] for s, q in held.items()), Decimal(0))
        if not first_build and not is_rebalance(d, calendar.next_session(d), self.schedule):
            return Targets({}, closes, equity, rebalance=False)
        universe.check_verified(d)
        book = Book(
            cash=float(cash),
            shares={s: float(q) for s, q in held.items()},
            prices={s: float(closes[s]) for s in held},
        )
        weights = dict(self.strategy.target_weights(pit, book))
        if not weights:
            # The strategy gives no weights when it lacks data. Trading that would sell
            # the whole book (or record an empty one), so it is a failure instead.
            raise RunError(f"the strategy gave no targets for {d}: nothing is traded")
        return Targets(weights, closes, equity, rebalance=True)


def split_check(keys: AlpacaKeys) -> Callable[[date, list[str]], Mapping[str, str]]:
    """Symbols with a split taking effect at ``trade_session``'s open. Their orders would
    be sized and priced in pre-split shares, so they are not traded that session.

    Alpaca's date filter may apply to an action's processing date rather than its
    effective date, so a wide range is fetched and the effective date is checked here."""
    data = AlpacaData(http_fetch(keys))

    def check(trade_session: date, symbols: list[str]) -> Mapping[str, str]:
        out: dict[str, str] = {}
        start, end = trade_session - timedelta(days=30), trade_session + timedelta(days=30)
        for i in range(0, len(symbols), 100):
            for a in data.corporate_actions(symbols[i : i + 100], start, end):
                if a.kind == "split" and a.ex_date == trade_session:
                    out[a.symbol] = f"split (ratio {a.ratio}) takes effect at the {a.ex_date} open"
        return out

    return check
