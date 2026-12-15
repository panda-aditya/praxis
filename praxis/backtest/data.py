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
from praxis.store.prices import (
    ActionChange,
    Adjustment,
    Bar,
    CorporateAction,
    PriceStore,
    actions_at,
    adjust,
    effective,
    version_at,
)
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
        earlier_versions: Iterable[tuple[Bar, datetime]] = (),
        earlier_auctions: Iterable[tuple[str, date, float, datetime, datetime]] = (),
        action_changes: Sequence[ActionChange] = (),
        opening_times: Mapping[str, Mapping[date, datetime]] | None = None,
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
        # Versions of bars the source revised later, read by decisions made before then.
        self._earlier: dict[str, list[tuple[Bar, datetime]]] = defaultdict(list)
        for version, replaced_at in earlier_versions:
            self._earlier[version.symbol].append((version, replaced_at))
        # Auction prices replaced later (read by :meth:`as_of`), and recorded changes to
        # actions, undone for any read made before them.
        self._earlier_auctions = list(earlier_auctions)
        # When each auction price was printed; without it, the session's scheduled open.
        self._opening_times = {s: dict(v) for s, v in (opening_times or {}).items()}
        self._action_changes = tuple(action_changes)
        self._changes_by_symbol: dict[str, list[ActionChange]] = defaultdict(list)
        for c in self._action_changes:
            for s in c.symbols:
                self._changes_by_symbol[s].append(c)

    @classmethod
    def from_store(
        cls, store: PriceStore, symbols: Sequence[str], start: date, end: date
    ) -> MemoryPrices:
        bars: list[Bar] = []
        actions: list[CorporateAction] = []
        opening: dict[str, dict[date, float]] = {}
        earlier: list[tuple[Bar, datetime]] = []
        auctions: list[tuple[str, date, float, datetime, datetime]] = []
        times: dict[str, dict[date, datetime]] = {}
        for s in symbols:
            bars += store.bars(s, start, end, FAR_FUTURE, "raw")
            earlier += store.earlier_versions(s, start, end)
            actions += store.actions(s, FAR_FUTURE)
            prices = store.opening_prices(s, start, end)
            if prices:
                opening[s] = prices
            auctions += [(s, d, p, a, t) for d, p, a, t in store.auction_revisions(s, start, end)]
            if prices:
                times[s] = store.opening_times(s, start, end)
        changes = store.action_changes(symbols)
        return cls(bars, actions, opening, earlier, auctions, changes, times)

    def symbols(self) -> list[str]:
        return sorted(self._bars)

    # --- the market ---------------------------------------------------------------------

    def bar(self, symbol: str, session: date) -> Bar | None:
        days = self._sessions.get(symbol)
        if not days:
            return None
        i = bisect_left(days, session)
        return self._bars[symbol][i] if i < len(days) and days[i] == session else None

    def has_auction(self, symbol: str, session: date) -> bool:
        """Whether the session's opening-auction price is stored for the symbol."""
        return session in self._opening.get(symbol, {})

    def last_bar_before(self, symbol: str, session: date) -> Bar | None:
        days = self._sessions.get(symbol)
        if not days:
            return None
        i = bisect_left(days, session)
        return self._bars[symbol][i - 1] if i else None

    def open_price(self, symbol: str, session: date, side: str | None = None) -> float | None:
        """What an opening order fills at: the opening-auction price where it is known,
        otherwise the bar's open (its first trade). When the auction price is more than
        5% from that open, which one is right is unresolved, so an order of ``side``
        fills at the worse of the two for it (a buy at the higher, a sale at the lower):
        a limit the auction would have missed is never filled at a better first trade.
        Only the open is compared, never the day's high or low: which price applies must
        not depend on trading after the open."""
        bar = self.bar(symbol, session)
        if bar is None:
            return None
        auction = self._opening.get(symbol, {}).get(session)
        if auction is None:
            return bar.open
        if abs(auction / bar.open - 1) <= AUCTION_TOLERANCE:
            return auction
        if side == "buy":
            return max(auction, bar.open)
        if side == "sell":
            return min(auction, bar.open)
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
        raw = self._bars.get(symbol, [])[lo:hi]
        if symbol in self._earlier:  # the version held then, then whether it was known
            raw = version_at(raw, self._earlier[symbol], as_of)
        raw = [b for b in raw if b.available_at <= as_of]
        if adjustment == "raw" or not raw:
            return raw
        known = effective(self.actions(symbol, as_of), as_of)
        if adjustment == "split":
            known = [a for a in known if a.kind == "split"]

        def close_before(ex: date) -> float | None:
            # The reference close as it was stored at ``as_of``, like the bars it adjusts:
            # the version held then, then whether that version was known then.
            prev = self.last_bar_before(symbol, ex)
            if prev is None:
                return None
            if symbol in self._earlier:
                prev = version_at([prev], self._earlier[symbol], as_of)[0]
            return prev.close if prev.available_at <= as_of else None

        return adjust(raw, known, close_before)

    def actions(self, symbol: str, as_of: datetime) -> list[CorporateAction]:
        """Corporate actions for ``symbol`` as stored at ``as_of`` (later recorded changes
        and removals undone) and known then, by ex-date."""
        as_of = require_utc(as_of)
        rows = self._actions.get(symbol, [])
        changes = self._changes_by_symbol.get(symbol)
        if changes:
            held = [a for a in actions_at(rows, changes, as_of) if a.symbol == symbol]
            rows = sorted(held, key=lambda a: (a.ex_date, a.id))
        return [a for a in rows if a.available_at <= as_of]

    def as_of(self, at: datetime) -> MemoryPrices:
        """The market as it was stored at ``at``: only bars and corporate actions available
        by then, each bar, auction price and action in the version held then (a later
        revision, correction or removal is undone), and opening-auction prices of sessions
        on or before ``at``'s New York date (the market publishes them at the open).
        Anything computed from the snapshot, such as a model's training labels, cannot
        depend on what was stored afterwards."""
        from praxis.calendar import session_open

        at = require_utc(at)
        bars: list[Bar] = []
        for symbol, rows in self._bars.items():
            held = version_at(rows, self._earlier[symbol], at) if symbol in self._earlier else rows
            bars += [b for b in held if b.available_at <= at]
        current = [a for rows in self._actions.values() for a in rows]
        actions = [a for a in actions_at(current, self._action_changes, at) if a.available_at <= at]
        # Each auction price in the version held at ``at``, kept only if that version had
        # printed by then (its own time; the scheduled open where none is stored).
        versions: dict[str, dict[date, tuple[float, datetime]]] = {}
        for s, by_day in self._opening.items():
            known = self._opening_times.get(s, {})
            versions[s] = {d: (p, known.get(d) or session_open(d)) for d, p in by_day.items()}
        restored: set[tuple[str, date]] = set()
        for s, d, price, printed, replaced_at in self._earlier_auctions:  # by replacement
            if replaced_at > at and (s, d) not in restored:
                restored.add((s, d))
                versions.setdefault(s, {})[d] = (price, printed)
        opening = {s: {d: p for d, (p, printed) in v.items() if printed <= at}
                   for s, v in versions.items()}  # fmt: skip
        times = {s: {d: printed for d, (_, printed) in v.items() if printed <= at}
                 for s, v in versions.items()}  # fmt: skip
        return MemoryPrices(bars, actions, opening, opening_times=times)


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
