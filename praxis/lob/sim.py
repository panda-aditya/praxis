"""P16: a market maker replayed inside Fulcrum on Nasdaq ITCH sample days.

Historical simulation. Each stock-day's ITCH file is converted on the fly to LOBSTER's
message and orderbook formats (``lobster_lines``) and replayed through Fulcrum
(``praxis.lob.engine.LobsterReplay``), whose queue rule fills the strategy's orders:
they hold a virtual place in the queue at their price and never change the recorded book.

Assumptions, fixed before any result and stated with the results:

- **No market impact and no latency.** The strategy's orders never move the book, and it
  acts on each message's resulting book before the next message.
- **Quotes join the best bid and ask** (or sit further back when inventory skews them); a
  price inside the spread would never be reached by historical orders, which did not see
  it, so improving the price is not modelled.
- **Inventory is marked at the day's last mid**, with no cost to close it.

The conversion keeps market hours, from the file's own start-of-market-hours event to its
end-of-market-hours event (so a half day stops at 13:00), and the visible book only: adds,
executions, cancels, deletes, and replaces (as a delete then an add, as LOBSTER records
them; the strategy acts only after both halves). Hidden trades, crosses and halts are left
out; they fill nothing under the queue rule. The book before the open is built from the
file and is the replay's starting book.
"""

from __future__ import annotations

import gzip
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from praxis._fulcrum import Side
from praxis.lob.engine import LobsterReplay
from praxis.lob.features import LEVELS, _Sorted, _touched
from praxis.lob.itch import (
    _U32,
    _U64,
    Book,
    ItchError,
    _ts,
    apply,
    frames,
    market_hours_event,
)
from praxis.lob.market_maker import Params, quotes

EMPTY_ASK = 9_999_999_999  # LOBSTER's placeholder for a missing ask level
EMPTY_BID = -9_999_999_999
_R = ord("R")
SCALE = 20_000  # P&L is kept in units of 1/20,000 of a dollar per share: exact integers


def _row(top: tuple[tuple[int, ...], ...]) -> str:
    bid_px, bid_sz, ask_px, ask_sz = top
    out: list[str] = []
    for i in range(LEVELS):
        out += [
            str(ask_px[i]) if ask_sz[i] else str(EMPTY_ASK),
            str(ask_sz[i]),
            str(bid_px[i]) if bid_sz[i] else str(EMPTY_BID),
            str(bid_sz[i]),
        ]
    return ",".join(out)


def _message(when: int, kind: int, ref: int, size: int, price: int, side: str) -> str:
    return (
        f"{when // 10**9}.{when % 10**9:09d},{kind},{ref},{size},{price},{1 if side == 'B' else -1}"
    )


def _delete(msg: bytes, ref: int) -> bytes:
    return b"D" + msg[1:11] + _U64.pack(ref)


def _add(msg: bytes, ref: int, side: str, shares: int, price: int) -> bytes:
    return (
        b"A" + msg[1:11] + _U64.pack(ref) + side.encode() + _U32.pack(shares)
        + b" " * 8 + _U32.pack(price)
    )  # fmt: skip


class LobsterLines:
    """The stock-day's market-hours book messages as LOBSTER (message, orderbook) lines,
    with ``LEVELS`` levels a side. Iterate it once.

    ``partial`` is True while the line just produced is the first half of a replace (its
    delete): the book after it is one no participant saw, so the strategy waits for the
    second half before it acts.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.partial = False

    def __iter__(self) -> Iterator[tuple[str, str]]:
        path = self.path
        book = Book()
        levels = _Sorted()
        locate = None
        regular = opened = closed = False
        with gzip.open(path, "rb") as f:
            for msg in frames(f):
                if msg[0] == _R and locate is None:
                    locate = (msg[1] << 8) | msg[2]
                    continue
                loc = (msg[1] << 8) | msg[2]
                if loc == 0:
                    ev = market_hours_event(msg)
                    if ev == "Q":
                        regular = opened = True
                    elif ev == "M" and opened:
                        closed = True
                        break
                    continue
                if chr(msg[0]) not in "AFECXDU":
                    continue
                if loc != locate:
                    raise ItchError(f"message for locate {loc} outside {path.name}")
                when = _ts(msg)
                t = chr(msg[0])
                parts: list[tuple[int, int, int, int, str, bytes]] = []
                if t in "AF":
                    ref = _U64.unpack_from(msg, 11)[0]
                    side = chr(msg[19])
                    shares = _U32.unpack_from(msg, 20)[0]
                    parts.append((1, ref, shares, _U32.unpack_from(msg, 32)[0], side, msg))
                elif t == "U":
                    old_ref = _U64.unpack_from(msg, 11)[0]
                    o = book.orders[old_ref]
                    new_ref = _U64.unpack_from(msg, 19)[0]
                    shares, price = _U32.unpack_from(msg, 27)[0], _U32.unpack_from(msg, 31)[0]
                    parts.append((3, old_ref, o.shares, o.price, o.side, _delete(msg, old_ref)))
                    parts.append((1, new_ref, shares, price, o.side,
                                  _add(msg, new_ref, o.side, shares, price)))  # fmt: skip
                else:
                    ref = _U64.unpack_from(msg, 11)[0]
                    o = book.orders[ref]
                    if t in "EC":
                        parts.append((4, ref, _U32.unpack_from(msg, 19)[0], o.price, o.side, msg))
                    elif t == "X":
                        n = _U32.unpack_from(msg, 19)[0]
                        parts.append((3 if n == o.shares else 2, ref, n, o.price, o.side, msg))
                    else:
                        parts.append((3, ref, o.shares, o.price, o.side, msg))
                for j, (kind, ref, size, price, side, raw) in enumerate(parts):
                    touched = _touched(book, raw)
                    apply(book, raw)
                    for sd, p in touched:
                        levels.sync(book, sd, p)
                    if regular:
                        self.partial = j < len(parts) - 1
                        yield _message(when, kind, ref, size, price, side), _row(levels.top(book))
        self.partial = False
        if not opened:
            raise ItchError(f"{path.name} has no start-of-market-hours event")
        if not closed:
            raise ItchError(f"{path.name} has no end-of-market-hours event")


def lobster_lines(path: Path) -> LobsterLines:
    """The stock-day's market-hours book messages as LOBSTER lines (see ``LobsterLines``)."""
    return LobsterLines(path)


@dataclass(frozen=True)
class FillRecord:
    time: int
    side: int  # +1 bought, -1 sold
    price: int
    quantity: int
    mid2_before: int  # bid + ask just before the filling message
    ahead_at_place: int  # shares ahead in the queue when the order was placed
    placed_time: int


@dataclass
class DayResult:
    symbol: str
    placed: int = 0
    filled_orders: int = 0
    fills: list[FillRecord] = field(default_factory=list)
    ahead_placed: list[int] = field(default_factory=list)  # every order's queue at placing
    final_inventory: int = 0
    final_mid2: int = 0
    messages: int = 0
    times: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    mid2: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))


Signal = Callable[[int], int]  # message time -> -1 (down), 0, +1 (up)


def simulate(pairs: Iterable[tuple[str, str]], symbol: str, params: Params,
             signal: Signal | None = None) -> DayResult:  # fmt: skip
    """Run the market maker through one stock-day's LOBSTER lines. When ``pairs`` has a
    ``partial`` flag (``LobsterLines``), the strategy neither records the book nor acts
    after the first half of a replace."""
    replay = LobsterReplay.from_lines(pairs)
    out = DayResult(symbol)
    resting: dict[int, int | None] = {1: None, -1: None}  # side -> strategy order id
    placed_at: dict[int, tuple[int, int]] = {}  # order id -> (ahead, time)
    inventory = 0
    seen = 0
    times: list[int] = []
    mids: list[int] = []
    last_mid2 = 0
    while True:
        message = replay.step()
        if message is None:
            break
        for f in replay.fills[seen:]:
            order = replay.orders[f.order_id]
            s = 1 if order.side == Side.Buy else -1
            inventory += s * f.quantity
            ahead, when = placed_at[f.order_id]
            out.fills.append(FillRecord(f.time, s, f.price, f.quantity, last_mid2, ahead, when))
            if order.remaining == 0:
                out.filled_orders += 1
        seen = len(replay.fills)
        if getattr(pairs, "partial", False):
            continue
        row = replay.row
        assert row is not None
        bids = [lv for lv in row.bids if lv[1] > 0]
        asks = [lv for lv in row.asks if lv[1] > 0]
        bid = bids[0][0] if bids else None
        ask = asks[0][0] if asks else None
        if bid is not None and ask is not None:
            last_mid2 = bid + ask
            times.append(message.time)
            mids.append(last_mid2)
        sig = signal(message.time) if signal is not None else 0
        want = quotes(bid, ask, inventory, params, sig)
        for s, price in ((1, want[0]), (-1, want[1])):
            oid = resting[s]
            current = replay.orders[oid] if oid is not None else None
            if current is not None and current.active and current.price == price:
                continue
            if current is not None and current.active:
                replay.cancel(current.id)
            resting[s] = None
            if price is not None:
                new = replay.place(Side.Buy if s == 1 else Side.Sell, price, params.lot)
                resting[s] = new.id
                placed_at[new.id] = (new.ahead, message.time)
                out.placed += 1
                out.ahead_placed.append(new.ahead)
    out.messages = replay.line
    out.final_inventory = inventory
    out.final_mid2 = last_mid2
    out.times = np.array(times, dtype=np.int64)
    out.mid2 = np.array(mids, dtype=np.int64)
    return out


@dataclass(frozen=True)
class PnL:
    """P&L in units of 1/``SCALE`` dollar; ``spread + adverse + inventory == total``."""

    spread: int  # each fill's price against the mid just before it
    adverse: int  # the mid's move over the horizon after each fill, against the fill
    inventory: int  # the mid's move from the horizon to the day's last mid
    total: int  # cash plus the final inventory at the day's last mid

    def dollars(self) -> dict[str, float]:
        return {k: getattr(self, k) / SCALE for k in ("spread", "adverse", "inventory", "total")}


def mid2_at(day: DayResult, when: int) -> int:
    """bid + ask at the last two-sided book at or before ``when`` (the first one if none)."""
    i = int(np.searchsorted(day.times, when, side="right")) - 1
    return int(day.mid2[max(i, 0)])


def pnl(day: DayResult, horizon_ns: int) -> PnL:
    spread = adverse = inventory = total = 0
    end = day.final_mid2
    for f in day.fills:
        x, s = f.quantity, f.side
        h = mid2_at(day, f.time + horizon_ns)
        spread += s * x * (f.mid2_before - 2 * f.price)
        adverse += s * x * (h - f.mid2_before)
        inventory += s * x * (end - h)
        total += s * x * (end - 2 * f.price)
    # Exact by construction; checked so a change to any term cannot break the identity.
    if spread + adverse + inventory != total:
        raise AssertionError("the P&L split does not add up")
    cash = sum(-f.side * f.quantity * 2 * f.price for f in day.fills)
    if cash + day.final_inventory * end != total:
        raise AssertionError("the P&L split does not match cash plus inventory")
    return PnL(spread, adverse, inventory, total)


__all__ = ["DayResult", "FillRecord", "PnL", "lobster_lines", "pnl", "simulate"]
