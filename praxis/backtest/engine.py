"""The daily, event-driven backtester.

Each session runs in the order the market does:

1. **Open.** Ticker changes move holdings and pending orders to the new ticker. Then all
   of a symbol's corporate actions with that ex-date apply together, splits before
   dividends: splits scale shares, cash dividends are credited to longs and charged to
   shorts, and a split scales a pending order's quantity and limit, as a broker adjusts
   open orders. Borrow fees accrue on shorts for the calendar days since the previous
   close.
2. **Fills.** Orders decided at the previous close are limit-on-open orders at a
   protection price. Each fills at the opening price if that is within its limit, and
   otherwise does not fill at all. Costs (half-spread plus slippage) are charged on the
   traded notional. The opening price is the opening-auction price, which is what an
   opening order fills at, where the store has it; otherwise the bar's first trade.
3. **Close.** Holdings are valued at closes known by the close; a holding with no bar
   keeps its last price. On a rebalance session, a holding with no bar that session is
   closed at its last price (the delisting policy), with costs, before the day is booked.
4. **Decision** (rebalance sessions except the last, unless ``decide_last``). The
   strategy sees a point-in-time view fixed to this close and returns target weights;
   orders for the difference go to the next open. With ``decide_last`` the last session
   decides too (its orders are left unfilled), so a decision can be recorded at its close,
   before the open it trades at.

Quantities are whole shares by default, rounded toward zero, because Alpaca's opening
orders take whole shares only.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime

from praxis import calendar
from praxis.backtest.costs import CostModel, Side, fills, protection_price
from praxis.backtest.data import MemoryPrices
from praxis.backtest.pit import Fundamentals, PointInTime
from praxis.backtest.strategy import Book, Schedule, Strategy, is_rebalance
from praxis.store.prices import Bar, CorporateAction, apply_actions_to_holding
from praxis.universe import Universe


@dataclass(frozen=True)
class Config:
    start: date
    end: date
    capital: float = 100_000.0
    costs: CostModel = field(default_factory=CostModel)
    band_bps: float = 500.0
    schedule: Schedule = "daily"
    whole_shares: bool = True
    decide_last: bool = False


@dataclass(frozen=True)
class Order:
    symbol: str
    side: Side
    quantity: float  # positive
    limit: float
    decided: date


@dataclass(frozen=True)
class Fill:
    session: date
    symbol: str
    side: Side
    quantity: float
    price: float
    cost: float


@dataclass(frozen=True)
class Unfilled:
    session: date
    symbol: str
    side: Side
    quantity: float
    limit: float
    reason: str
    open: float | None


@dataclass(frozen=True)
class Event:
    session: date
    symbol: str
    kind: str
    detail: str


@dataclass(frozen=True)
class Day:
    session: date
    cash: float
    long_value: float
    short_value: float
    equity: float
    trading_costs: float
    borrow_costs: float
    dividends: float
    traded_notional: float


@dataclass
class Result:
    strategy: str
    config: Config
    days: list[Day] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    unfilled: list[Unfilled] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    # Shares held at each session's close, after corporate actions, fills and delisting
    # exits. Not part of the digest, which pins the record of earlier runs.
    closing: dict[date, dict[str, float]] = field(default_factory=dict)

    @property
    def final_equity(self) -> float:
        return self.days[-1].equity if self.days else self.config.capital

    def digest(self) -> str:
        """A hash of everything the run produced, to pin determinism."""

        def clean(x: object) -> object:
            if isinstance(x, float):
                return f"{x:.8f}"
            if isinstance(x, date):
                return x.isoformat()
            if isinstance(x, dict):
                return {k: clean(v) for k, v in x.items()}
            if isinstance(x, list | tuple):
                return [clean(v) for v in x]
            return x

        payload = {
            "strategy": self.strategy,
            "days": [clean(asdict(d)) for d in self.days],
            "fills": [clean(asdict(f)) for f in self.fills],
            "unfilled": [clean(asdict(u)) for u in self.unfilled],
            "events": [clean(asdict(e)) for e in self.events],
        }
        text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()


def _round_toward_zero(x: float) -> float:
    return float(math.trunc(x + (1e-9 if x > 0 else -1e-9)))


def _known_bar(market: MemoryPrices, symbol: str, d: date) -> Bar | None:
    """Today's bar, if it is known by today's close."""
    bar = market.bar(symbol, d)
    if bar is None or bar.available_at > calendar.session_close(d):
        return None
    return bar


def run(
    strategy: Strategy,
    market: MemoryPrices,
    universe: Universe,
    config: Config,
    fundamentals: Fundamentals | None = None,
) -> Result:
    result = Result(strategy.name, config)
    sessions = calendar.sessions(config.start, config.end)
    cash = config.capital
    shares: dict[str, float] = {}
    last_price: dict[str, float] = {}
    last_bar_on: dict[str, date] = {}
    pending: list[Order] = []
    prev: date | None = None
    # Distributions whose value is known only after their ex-date (a spin-off that first
    # trades later): (known from, symbol, cash owed), fixed by the ex-date holding.
    owed: list[tuple[datetime, str, float]] = []

    for i, d in enumerate(sessions):
        nxt = sessions[i + 1] if i + 1 < len(sessions) else None
        trading = borrow = dividends = traded = 0.0

        # 1. Open: ticker changes, then corporate actions (all of a symbol's actions for the
        #    day together, splits before dividends), then borrow for the nights since the
        #    last close.
        renamed = dict(universe.renames_on(d))
        for old, new in renamed.items():
            if old in shares or any(o.symbol == old for o in pending):
                result.events.append(Event(d, old, "renamed", new))
            if old in shares:
                shares[new] = shares.pop(old)
            if old in last_price:
                last_price[new] = last_price.pop(old)
            if old in last_bar_on:
                last_bar_on[new] = last_bar_on.pop(old)
            pending = [replace(o, symbol=new) if o.symbol == old else o for o in pending]
        by_symbol: dict[str, list[CorporateAction]] = defaultdict(list)
        for a in market.actions_on(d):
            # An action filed under the old ticker on the day of a ticker change (a
            # spin-off on the day the parent takes its new name) is the holding's action.
            by_symbol[renamed.get(a.symbol, a.symbol)].append(a)
        opens = calendar.session_open(d)
        for _, sym, amount in [o for o in owed if o[0] <= opens]:
            cash += amount
            dividends += amount
            result.events.append(Event(d, sym, "distribution settled", f"{amount:.2f}"))
        owed = [o for o in owed if o[0] > opens]
        for sym in sorted(by_symbol):
            acts = by_symbol[sym]
            # A distribution not yet valued at this open belongs to today's holders but
            # cannot be counted until its value is known.
            late = [a for a in acts if a.kind == "cash_dividend" and a.available_at > opens]
            acts = [a for a in acts if a not in late]
            held = shares.get(sym)
            if held:
                new_shares, new_cash = apply_actions_to_holding(held, cash, acts)
                dividends += new_cash - cash
                shares[sym], cash = new_shares, new_cash
                for a in late:
                    assert a.cash is not None
                    owed.append((a.available_at, sym, shares[sym] * a.cash))
                    result.events.append(Event(d, sym, "distribution owed", f"{a.cash}"))
            r = math.prod(a.ratio or 1.0 for a in acts if a.kind == "split")
            if held and r != 1.0:
                last_price[sym] /= r
            if held:
                for a in acts:
                    result.events.append(Event(d, sym, a.kind, f"{a.ratio or a.cash}"))
            if r != 1.0:
                pending = [
                    Order(
                        o.symbol, o.side,
                        _round_toward_zero(o.quantity * r) if config.whole_shares
                        else o.quantity * r,
                        round(o.limit / r, 4), o.decided,
                    ) if o.symbol == sym else o
                    for o in pending
                ]  # fmt: skip
        if prev is not None:
            short_value = sum(q * last_price[s] for s, q in shares.items() if q < 0)
            borrow = config.costs.borrow_cost(short_value, (d - prev).days)
            cash -= borrow

        # 2. Fills at the open.
        for o in pending:
            if o.quantity <= 0:
                continue
            bar = market.bar(o.symbol, d)
            if bar is None:
                result.unfilled.append(
                    Unfilled(d, o.symbol, o.side, o.quantity, o.limit, "no bar", None)
                )
                continue
            px = market.open_price(o.symbol, d, o.side) or bar.open
            if not fills(o.side, o.limit, px):
                result.unfilled.append(
                    Unfilled(d, o.symbol, o.side, o.quantity, o.limit, "open beyond limit", px)
                )
                continue
            signed = o.quantity if o.side == "buy" else -o.quantity
            notional = signed * px
            cost = config.costs.trade_cost(notional)
            cash -= notional + cost
            trading += cost
            traded += abs(notional)
            shares[o.symbol] = shares.get(o.symbol, 0.0) + signed
            if abs(shares[o.symbol]) < 1e-12:
                del shares[o.symbol]
            result.fills.append(Fill(d, o.symbol, o.side, o.quantity, px, cost))
        pending = []

        # 3. Close: value holdings at closes known by the close.
        for s in sorted(shares):
            bar = _known_bar(market, s, d)
            if bar is not None:
                last_price[s] = bar.close
                last_bar_on[s] = d
            elif last_bar_on.get(s) == prev or s not in last_bar_on:
                result.events.append(Event(d, s, "no bar", f"held at {last_price.get(s)}"))

        # 3b. On a rebalance day, a holding with no bar today is closed at its last price.
        rebalance = is_rebalance(d, calendar.next_session(d), config.schedule)
        if rebalance:
            for s in sorted(shares):
                if last_bar_on.get(s) != d:
                    q = shares.pop(s)
                    notional = q * last_price[s]
                    cost = config.costs.trade_cost(notional)
                    cash += notional - cost
                    trading += cost
                    traded += abs(notional)
                    result.events.append(
                        Event(d, s, "closed at last price",
                              f"{q} at {last_price[s]} (last bar {last_bar_on.get(s)})")
                    )  # fmt: skip

        long_value = sum(q * last_price[s] for s, q in shares.items() if q > 0)
        short_value = sum(q * last_price[s] for s, q in shares.items() if q < 0)
        equity = cash + long_value + short_value
        result.days.append(
            Day(d, cash, long_value, short_value, equity, trading, borrow, dividends, traded)
        )
        result.closing[d] = {s: q for s, q in sorted(shares.items()) if q}
        prev = d

        # 4. Decision (none on the last session: its orders could never fill). Between
        # scheduled rebalances, a strategy with ``decides_on`` may ask to decide at this
        # close; it sees exactly the same point-in-time view.
        if nxt is None and not config.decide_last:
            continue
        if not rebalance:
            asks = getattr(strategy, "decides_on", None)
            if asks is None or not asks(d):
                continue
        prices = {s: last_price[s] for s in shares}
        book = Book(cash, dict(shares), prices)
        pit = PointInTime(d, universe, market, fundamentals)
        weights = strategy.target_weights(pit, book)
        equity = book.equity
        for s in sorted(set(weights) | set(shares)):
            bar = _known_bar(market, s, d)
            if bar is None:
                if weights.get(s):
                    result.events.append(Event(d, s, "no price at decision", "skipped"))
                continue
            target = weights.get(s, 0.0) * equity / bar.close
            if config.whole_shares:
                target = _round_toward_zero(target)
            delta = target - shares.get(s, 0.0)
            if abs(delta) < 1e-9:
                continue
            side: Side = "buy" if delta > 0 else "sell"
            pending.append(
                Order(s, side, abs(delta), protection_price(side, bar.close, config.band_bps), d)
            )
    return result
