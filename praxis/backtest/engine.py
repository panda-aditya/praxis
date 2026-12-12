"""The daily, event-driven backtester.

Each session runs in the order the market does:

1. **Open.** Corporate actions with that ex-date apply to holdings (splits scale shares,
   cash dividends are credited to longs and charged to shorts) and to pending orders
   (a split scales the quantity and the limit, as a broker adjusts open orders). Borrow
   fees accrue on shorts for the calendar days since the previous close.
2. **Fills.** Orders decided at the previous close are limit-on-open orders at a
   protection price. Each fills at the opening price if that is within its limit, and
   otherwise does not fill at all. Costs (half-spread plus slippage) are charged on the
   traded notional.
3. **Close.** Holdings are valued at the close. A holding with no bar keeps its last
   price.
4. **Decision** (rebalance sessions only). Holdings that have had no bar since an earlier
   session are closed at their last price (the delisting policy). The strategy sees a
   point-in-time view fixed to this close and returns target weights; orders for the
   difference go to the next open.

Quantities are whole shares by default, rounded toward zero, because Alpaca's opening
orders take whole shares only.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import date

from praxis import calendar
from praxis.backtest.costs import CostModel, Side, fills, protection_price
from praxis.backtest.data import MemoryPrices
from praxis.backtest.pit import Fundamentals, PointInTime
from praxis.backtest.strategy import Book, Schedule, Strategy, is_rebalance
from praxis.store.prices import apply_actions_to_holding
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

    for i, d in enumerate(sessions):
        nxt = sessions[i + 1] if i + 1 < len(sessions) else None
        trading = borrow = dividends = traded = 0.0

        # 1. Open: corporate actions, then borrow for the nights since the last close.
        for a in market.actions_on(d):
            held = shares.get(a.symbol)
            if held:
                new_shares, new_cash = apply_actions_to_holding(held, cash, [a])
                dividends += new_cash - cash
                shares[a.symbol], cash = new_shares, new_cash
                if a.kind == "split":
                    last_price[a.symbol] /= a.ratio or 1.0
                result.events.append(Event(d, a.symbol, a.kind, f"{a.ratio or a.cash}"))
            if a.kind == "split" and a.ratio:
                r = a.ratio
                pending = [
                    Order(
                        o.symbol, o.side,
                        _round_toward_zero(o.quantity * r) if config.whole_shares
                        else o.quantity * r,
                        round(o.limit / r, 4), o.decided,
                    ) if o.symbol == a.symbol else o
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
            if not fills(o.side, o.limit, bar.open):
                result.unfilled.append(
                    Unfilled(d, o.symbol, o.side, o.quantity, o.limit, "open beyond limit",
                             bar.open)
                )  # fmt: skip
                continue
            signed = o.quantity if o.side == "buy" else -o.quantity
            notional = signed * bar.open
            cost = config.costs.trade_cost(notional)
            cash -= notional + cost
            trading += cost
            traded += abs(notional)
            shares[o.symbol] = shares.get(o.symbol, 0.0) + signed
            if abs(shares[o.symbol]) < 1e-12:
                del shares[o.symbol]
            result.fills.append(Fill(d, o.symbol, o.side, o.quantity, bar.open, cost))
        pending = []

        # 3. Close: value holdings.
        for s in sorted(shares):
            bar = market.bar(s, d)
            if bar is not None:
                last_price[s] = bar.close
                last_bar_on[s] = d
            elif last_bar_on.get(s) == prev or s not in last_bar_on:
                result.events.append(Event(d, s, "no bar", f"held at {last_price.get(s)}"))
        long_value = sum(q * last_price[s] for s, q in shares.items() if q > 0)
        short_value = sum(q * last_price[s] for s, q in shares.items() if q < 0)
        equity = cash + long_value + short_value
        result.days.append(
            Day(d, cash, long_value, short_value, equity, trading, borrow, dividends, traded)
        )
        prev = d

        # 4. Decision.
        if nxt is None or not is_rebalance(d, nxt, config.schedule):
            continue
        for s in sorted(shares):
            if last_bar_on.get(s) != d:
                q = shares.pop(s)
                notional = q * last_price[s]
                cost = config.costs.trade_cost(notional)
                cash += notional - cost
                result.events.append(
                    Event(d, s, "closed at last price",
                          f"{q} at {last_price[s]} (last bar {last_bar_on.get(s)})")
                )  # fmt: skip
        prices = {s: last_price[s] for s in shares}
        book = Book(cash, dict(shares), prices)
        pit = PointInTime(d, universe, market, fundamentals)
        weights = strategy.target_weights(pit, book)
        equity = book.equity
        for s in sorted(set(weights) | set(shares)):
            bar = market.bar(s, d)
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
