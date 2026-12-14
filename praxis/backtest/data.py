"""Market data held in memory for a backtest.

``MemoryPrices`` serves two readers:

- the engine, which simulates the market: the bar for a session and the corporate actions
  taking effect at its open;
- strategies, through ``PointInTime``: bars known at a decision time, adjusted with the
  actions known by then (the same rule as ``PriceStore.bars``).
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta

from praxis.backtest.pit import Fundamentals
from praxis.fundamentals import CompanyFacts
from praxis.sectors import SectorHistory
from praxis.store.facts import FactStore
from praxis.store.prices import Adjustment, Bar, CorporateAction, PriceStore, adjust
from praxis.timeutil import require_utc
from praxis.universe import CikMap, Universe

FAR_FUTURE = datetime.fromisoformat("2100-01-01T00:00:00+00:00")


AUCTION_TOLERANCE = 0.05  # largest trusted gap between auction price and first trade


class MemoryPrices:
    def __init__(
        self,
        bars: Iterable[Bar],
        actions: Iterable[CorporateAction] = (),
        opening_prices: Mapping[str, Mapping[date, float]] | None = None,
    ):
        by_symbol: dict[str, list[Bar]] = defaultdict(list)
        for b in bars:
            by_symbol[b.symbol].append(b)
        self._bars = {s: sorted(bs, key=lambda b: b.session) for s, bs in by_symbol.items()}
        self._sessions = {s: [b.session for b in bs] for s, bs in self._bars.items()}
        self._actions: dict[str, list[CorporateAction]] = defaultdict(list)
        self._actions_on: dict[date, list[CorporateAction]] = defaultdict(list)
        for a in sorted(actions, key=lambda a: (a.ex_date, a.symbol, a.id)):
            self._actions[a.symbol].append(a)
            self._actions_on[a.ex_date].append(a)
        self._opening = {s: dict(v) for s, v in (opening_prices or {}).items()}

    @classmethod
    def from_store(
        cls, store: PriceStore, symbols: Sequence[str], start: date, end: date
    ) -> MemoryPrices:
        bars: list[Bar] = []
        actions: list[CorporateAction] = []
        opening: dict[str, dict[date, float]] = {}
        for s in symbols:
            bars += store.bars(s, start, end, FAR_FUTURE, "raw")
            actions += store.actions(s, FAR_FUTURE)
            prices = store.opening_prices(s, start, end)
            if prices:
                opening[s] = prices
        return cls(bars, actions, opening)

    def symbols(self) -> list[str]:
        return sorted(self._bars)

    # --- the market ---------------------------------------------------------------------

    def bar(self, symbol: str, session: date) -> Bar | None:
        days = self._sessions.get(symbol)
        if not days:
            return None
        i = bisect_left(days, session)
        return self._bars[symbol][i] if i < len(days) and days[i] == session else None

    def last_bar_before(self, symbol: str, session: date) -> Bar | None:
        days = self._sessions.get(symbol)
        if not days:
            return None
        i = bisect_left(days, session)
        return self._bars[symbol][i - 1] if i else None

    def open_price(self, symbol: str, session: date) -> float | None:
        """What an opening order fills at: the opening-auction price where it is known,
        otherwise the bar's open (its first trade). An auction price more than 5% from that
        open is taken as bad data. Only the open is compared, never the day's high or low:
        which price applies must not depend on trading after the open."""
        bar = self.bar(symbol, session)
        if bar is None:
            return None
        auction = self._opening.get(symbol, {}).get(session)
        if auction is not None and abs(auction / bar.open - 1) <= AUCTION_TOLERANCE:
            return auction
        return bar.open

    def actions_on(self, ex_date: date) -> list[CorporateAction]:
        return list(self._actions_on.get(ex_date, []))

    # --- point-in-time reads ------------------------------------------------------------

    def bars(
        self,
        symbol: str,
        start: date,
        end: date,
        as_of: datetime,
        adjustment: Adjustment = "raw",
    ) -> list[Bar]:
        as_of = require_utc(as_of)
        days = self._sessions.get(symbol, [])
        lo, hi = bisect_left(days, start), bisect_right(days, end)
        raw = [b for b in self._bars.get(symbol, [])[lo:hi] if b.available_at <= as_of]
        if adjustment == "raw" or not raw:
            return raw
        known = [a for a in self._actions.get(symbol, []) if a.available_at <= as_of]
        if adjustment == "split":
            known = [a for a in known if a.kind == "split"]

        def close_before(ex: date) -> float | None:
            prev = self.last_bar_before(symbol, ex)
            return prev.close if prev is not None and prev.available_at <= as_of else None

        return adjust(raw, known, close_before)

    def actions(self, symbol: str, as_of: datetime) -> list[CorporateAction]:
        """Corporate actions for ``symbol`` known at ``as_of``, by ex-date."""
        as_of = require_utc(as_of)
        return [a for a in self._actions.get(symbol, []) if a.available_at <= as_of]


def load_fundamentals(facts: FactStore, ciks: CikMap) -> Fundamentals:
    """Every mapped company's facts and SIC history, in memory."""
    companies = {c: CompanyFacts(facts.facts(c)) for c in sorted(ciks.ciks())}
    sectors = {c: SectorHistory(facts.sic_history(c)) for c in companies}
    return Fundamentals(ciks, companies, sectors)


def load_market(prices: PriceStore, universe: Universe, start: date, end: date) -> MemoryPrices:
    """Raw bars and actions for every ticker that was a member between ``start`` and
    ``end``, with a year of history before ``start`` for lookbacks."""
    tickers: set[str] = set()
    for sp in universe.spells():
        if sp.start <= end and (sp.end is None or sp.end > start):
            tickers.add(sp.ticker)
    first = start - timedelta(days=400)
    # With each member's earlier tickers, so a lookback across a rename has its bars.
    tickers = universe.history_tickers(tickers, first, end, end)
    return MemoryPrices.from_store(prices, sorted(tickers), first, end)
