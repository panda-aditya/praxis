"""Order-book states and features from one stock's ITCH file (P14).

``states`` rebuilds the visible book from a per-stock ITCH file (``praxis.lob.itch``) and
records the top ``LEVELS`` price levels on each side after every book message during
market hours that changes them. Market hours run from the file's own start-of-market-hours
event to its end-of-market-hours event (09:30 to 16:00 New York, or to 13:00 on a half
day). That sequence of states is the
event clock: "k events ahead" means k recorded states later.

Prices stay in ITCH's integer units of $0.0001 and sizes in shares; an empty level is
price 0 and size 0. The features are computed from the states alone, so each one at event
``n`` uses only states ``0..n``:

- **spread** in cents;
- **mid** in dollars, and the **microprice**, the mid weighted towards the thinner side:
  (bid x ask size + ask x bid size) / (bid size + ask size);
- **queue imbalance** at the best prices: (bid size - ask size) / (bid size + ask size);
- **depth imbalance** over the top five levels, the same ratio on summed sizes;
- **order-flow imbalance** (Cont, Kukanov and Stoikov, 2014): each event's change in
  best-bid demand minus best-ask supply, summed over the last 10, 50 and 100 events and
  divided by the mean best-level size over the same window.
"""

from __future__ import annotations

import bisect
import gzip
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from praxis.lob.itch import (
    _U32,
    _U64,
    Book,
    ItchError,
    _ts,
    apply,
    frames,
    market_hours_event,
    symbol_of,
)

LEVELS = 10
OFI_WINDOWS = (10, 50, 100)
DEPTH_LEVELS = 5
BOOK_TYPES = frozenset("AFECXDU")

_R = ord("R")


@dataclass(frozen=True)
class States:
    """One stock-day's event clock: the top of the book after each change."""

    symbol: str
    ts: np.ndarray  # int64 nanoseconds since midnight New York
    bid_px: np.ndarray  # int64 (n, LEVELS), best first
    bid_sz: np.ndarray
    ask_px: np.ndarray
    ask_sz: np.ndarray

    def __len__(self) -> int:
        return len(self.ts)


class _Sorted:
    """Each side's prices with visible size, kept sorted, so the top of the book is cheap."""

    def __init__(self) -> None:
        self.prices: dict[str, list[int]] = {"B": [], "S": []}

    def sync(self, book: Book, side: str, price: int) -> None:
        lst = self.prices[side]
        i = bisect.bisect_left(lst, price)
        there = i < len(lst) and lst[i] == price
        if price in book.levels[side]:
            if not there:
                lst.insert(i, price)
        elif there:
            del lst[i]

    def near_top(self, side: str, price: int) -> bool:
        lst = self.prices[side]
        if len(lst) <= LEVELS:
            return True
        return price >= lst[-LEVELS] if side == "B" else price <= lst[LEVELS - 1]

    def top(self, book: Book) -> tuple[tuple[int, ...], ...]:
        bids = self.prices["B"][-LEVELS:][::-1]
        asks = self.prices["S"][:LEVELS]
        lb, la = book.levels["B"], book.levels["S"]
        pad = (0,) * LEVELS
        return (
            (tuple(bids) + pad)[:LEVELS],
            (tuple(lb[p] for p in bids) + pad)[:LEVELS],
            (tuple(asks) + pad)[:LEVELS],
            (tuple(la[p] for p in asks) + pad)[:LEVELS],
        )


def _touched(book: Book, msg: bytes) -> list[tuple[str, int]]:
    """The (side, price) levels a book message changes, read before it is applied."""
    t = chr(msg[0])
    if t in "AF":
        return [(chr(msg[19]), _U32.unpack_from(msg, 32)[0])]
    if t in "ECXD":
        o = book.orders.get(_U64.unpack_from(msg, 11)[0])
        return [(o.side, o.price)] if o else []
    if t == "U":
        o = book.orders.get(_U64.unpack_from(msg, 11)[0])
        return [(o.side, o.price), (o.side, _U32.unpack_from(msg, 31)[0])] if o else []
    return []


def states(path: Path) -> States:
    """Every change of the top ``LEVELS`` levels during market hours."""
    book = Book()
    levels = _Sorted()
    symbol = None
    locate = None
    ts: list[int] = []
    rows: list[tuple[tuple[int, ...], ...]] = []
    last = None
    regular = opened = closed = False
    with gzip.open(path, "rb") as f:
        for msg in frames(f):
            if msg[0] == _R and locate is None:
                locate = (msg[1] << 8) | msg[2]
                symbol = symbol_of(msg)
                continue
            loc = (msg[1] << 8) | msg[2]
            if loc == 0:
                ev = market_hours_event(msg)
                if ev == "Q":
                    regular = opened = True
                elif ev == "M" and opened:
                    closed = True
                    break  # nothing after the close is used
                continue
            if loc != locate:
                raise ItchError(f"message for locate {loc} outside {path.name}")
            touched = _touched(book, msg)
            t = apply(book, msg)
            if t not in BOOK_TYPES:
                continue
            for side, price in touched:
                levels.sync(book, side, price)
            when = _ts(msg)
            if not regular:
                continue
            if last is not None and not any(levels.near_top(sd, p) for sd, p in touched):
                continue
            top = levels.top(book)
            if top != last:
                ts.append(when)
                rows.append(top)
                last = top
    if symbol is None:
        raise ItchError(f"{path.name} has no directory entry")
    if not opened:
        raise ItchError(f"{path.name} has no start-of-market-hours event")
    if not closed:
        raise ItchError(f"{path.name} has no end-of-market-hours event")
    arr = np.array(rows, dtype=np.int64).reshape(len(rows), 4, LEVELS)
    return States(symbol, np.array(ts, dtype=np.int64), arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3])


def save(s: States, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        path,
        symbol=np.array(s.symbol),
        ts=s.ts,
        bid_px=s.bid_px.astype(np.int32),
        bid_sz=s.bid_sz.astype(np.int32),
        ask_px=s.ask_px.astype(np.int32),
        ask_sz=s.ask_sz.astype(np.int32),
    )


def load(path: Path) -> States:
    with np.load(path) as z:
        return States(
            str(z["symbol"]),
            z["ts"].astype(np.int64),
            z["bid_px"].astype(np.int64),
            z["bid_sz"].astype(np.int64),
            z["ask_px"].astype(np.int64),
            z["ask_sz"].astype(np.int64),
        )


def two_sided(s: States) -> np.ndarray:
    """Events with a best bid and a best ask, not crossed."""
    b, a = s.bid_px[:, 0], s.ask_px[:, 0]
    out: np.ndarray = (b > 0) & (a > 0) & (b < a)
    return out


def mid_units(s: States) -> np.ndarray:
    """Best bid plus best ask in ITCH price units (twice the mid), as integers."""
    out: np.ndarray = s.bid_px[:, 0].astype(np.int64) + s.ask_px[:, 0].astype(np.int64)
    return out


def mid(s: States) -> np.ndarray:
    out: np.ndarray = (s.bid_px[:, 0] + s.ask_px[:, 0]) / 2e4
    return out


def ofi(s: States) -> np.ndarray:
    """Each event's order-flow imbalance at the best prices (0 for the first)."""
    pb, qb = s.bid_px[:, 0], s.bid_sz[:, 0]
    pa, qa = s.ask_px[:, 0], s.ask_sz[:, 0]
    e = np.zeros(len(pb), dtype=float)
    if len(pb) > 1:
        e[1:] = (
            (pb[1:] >= pb[:-1]) * qb[1:]
            - (pb[1:] <= pb[:-1]) * qb[:-1]
            - (pa[1:] <= pa[:-1]) * qa[1:]
            + (pa[1:] >= pa[:-1]) * qa[:-1]
        )
    return e


def _trailing_sum(x: np.ndarray, w: int) -> np.ndarray:
    c = np.concatenate([[0.0], np.cumsum(x, dtype=float)])
    i = np.arange(1, len(x) + 1)
    out: np.ndarray = c[i] - c[np.maximum(0, i - w)]
    return out


FEATURES = (
    "spread_cents",
    "queue_imbalance",
    "depth_imbalance",
    "micro_minus_mid_cents",
    *(f"ofi_{w}" for w in OFI_WINDOWS),
)


def features(s: States) -> np.ndarray:
    """The P14 feature matrix (n, len(FEATURES)); rows without a two-sided book are NaN."""
    bp, bs = s.bid_px[:, 0].astype(float), s.bid_sz[:, 0].astype(float)
    ap, as_ = s.ask_px[:, 0].astype(float), s.ask_sz[:, 0].astype(float)
    ok = two_sided(s)
    with np.errstate(divide="ignore", invalid="ignore"):
        spread = (ap - bp) / 100.0
        top = bs + as_
        qi = (bs - as_) / top
        db = s.bid_sz[:, :DEPTH_LEVELS].sum(axis=1).astype(float)
        da = s.ask_sz[:, :DEPTH_LEVELS].sum(axis=1).astype(float)
        di = (db - da) / (db + da)
        micro = (bp * as_ + ap * bs) / top
        micro_gap = (micro - (bp + ap) / 2) / 100.0
        e = ofi(s)
        cols = [spread, qi, di, micro_gap]
        for w in OFI_WINDOWS:
            depth = _trailing_sum(top / 2, w) / np.minimum(np.arange(1, len(e) + 1), w)
            cols.append(_trailing_sum(e, w) / depth)
    out = np.column_stack(cols) if len(e) else np.empty((0, len(FEATURES)))
    out[~ok] = np.nan
    return out
