"""Nasdaq TotalView-ITCH 5.0: split a day into per-stock files, rebuild a stock's book.

A day's file is a sequence of messages, each preceded by its length as a 2-byte big-endian
integer. Every message starts with its type (one ASCII byte), the stock's locate code
(2 bytes, 0 for messages about the whole market), a tracking number (2 bytes) and a
timestamp (6 bytes, nanoseconds since midnight Eastern time). Prices are 4-byte integers
in units of $0.0001, and are kept as integers here.

``split`` keeps the messages of a few stocks, in their original framing, so a stock's
file is a valid ITCH file of its own: the market-wide messages, then that stock's
directory entry and every message for it. ``replay`` rebuilds the visible book of one
stock from such a file and counts anything that does not add up.

Book messages (layout after the 11-byte header):

- ``A`` add: ref 8, side 1, shares 4, stock 8, price 4. ``F`` adds an attribution (4).
- ``E`` executed: ref 8, shares 4, match 8. ``C`` executed at another price: ref 8,
  shares 4, match 8, printable 1, price 4. Both take shares off the resting order.
- ``X`` cancel: ref 8, shares 4. ``D`` delete: ref 8.
- ``U`` replace: old ref 8, new ref 8, shares 4, price 4. The new order keeps the old
  one's side and loses its queue position.
- ``P`` trade of a hidden order and ``Q`` cross trade do not change the visible book.
"""

from __future__ import annotations

import gzip
import struct
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

HEADER = 11
LENGTHS = {
    "S": 12, "R": 39, "H": 25, "Y": 20, "L": 26, "A": 36, "F": 40, "E": 31, "C": 36,
    "X": 23, "D": 19, "U": 35, "P": 44, "Q": 40, "B": 19,
}  # fmt: skip
OPEN_NS = (9 * 3600 + 30 * 60) * 1_000_000_000  # the usual open, for building test files
CLOSE_NS = 16 * 3600 * 1_000_000_000  # the usual close; half days close earlier
CHUNK = 1 << 22

_R = ord("R")
_S = ord("S")


def market_hours_event(msg: bytes) -> str | None:
    """``"Q"`` (start of market hours) or ``"M"`` (end of market hours) for a market-wide
    system event, else None. Regular hours are taken from these events in each file, never
    from a fixed clock, so a half day ends at its own early close."""
    if msg[0] == _S and msg[1] == 0 and msg[2] == 0 and len(msg) == LENGTHS["S"]:
        code = chr(msg[11])
        return code if code in "QM" else None
    return None


class ItchError(ValueError):
    pass


class Readable(Protocol):
    def read(self, size: int = ..., /) -> bytes: ...


def frames(src: Readable, chunk: int = CHUNK) -> Iterator[bytes]:
    """Every message in ``src``, without its length prefix."""
    buf = b""
    while True:
        more = src.read(chunk)
        if not more:
            break
        buf = buf + more if buf else more
        pos, n = 0, len(buf)
        while pos + 2 <= n:
            end = pos + 2 + ((buf[pos] << 8) | buf[pos + 1])
            if end > n:
                break
            yield buf[pos + 2 : end]
            pos = end
        buf = buf[pos:]
    if buf:
        raise ItchError(f"file ends inside a message ({len(buf)} bytes left)")


def symbol_of(msg: bytes) -> str:
    """The stock of an ``R`` (directory) message."""
    return msg[HEADER : HEADER + 8].decode("ascii").rstrip()


@dataclass
class Split:
    messages: int = 0
    kept: Counter[str] = field(default_factory=Counter)  # symbol -> messages written
    locates: dict[str, int] = field(default_factory=dict)  # symbol -> locate code


def split(src: Readable, symbols: Iterable[str], out_dir: Path, chunk: int = CHUNK) -> Split:
    """Write ``out_dir/<SYMBOL>.itch.gz`` for each symbol: the market-wide messages and
    every message of that stock, framed as in the source."""
    wanted = set(symbols)
    out_dir.mkdir(parents=True, exist_ok=True)
    writers = {s: gzip.open(out_dir / f"{s}.itch.gz.part", "wb", compresslevel=6) for s in wanted}  # noqa: SIM115
    by_locate: dict[int, tuple[gzip.GzipFile, str]] = {}
    result = Split()
    try:
        for msg in frames(src, chunk):
            result.messages += 1
            locate = (msg[1] << 8) | msg[2]
            if locate == 0:
                framed = len(msg).to_bytes(2, "big") + msg
                for w in writers.values():
                    w.write(framed)
                continue
            if msg[0] == _R:
                sym = symbol_of(msg)
                if sym in wanted:
                    if sym in result.locates:
                        raise ItchError(f"{sym} has two directory entries")
                    result.locates[sym] = locate
                    by_locate[locate] = (writers[sym], sym)
            hit = by_locate.get(locate)
            if hit is not None:
                hit[0].write(len(msg).to_bytes(2, "big") + msg)
                result.kept[hit[1]] += 1
    finally:
        for w in writers.values():
            w.close()
    missing = wanted - set(result.locates)
    if missing:
        raise ItchError(f"no directory entry for {', '.join(sorted(missing))}")
    for s in wanted:
        (out_dir / f"{s}.itch.gz.part").replace(out_dir / f"{s}.itch.gz")
    return result


@dataclass
class Order:
    side: str  # "B" or "S"
    price: int
    shares: int


class Book:
    """The visible book of one stock, by order."""

    def __init__(self) -> None:
        self.orders: dict[int, Order] = {}
        self.levels: dict[str, dict[int, int]] = {"B": {}, "S": {}}

    def add(self, ref: int, side: str, price: int, shares: int) -> None:
        if ref in self.orders:
            raise ItchError(f"order {ref} added twice")
        if side not in self.levels:
            raise ItchError(f"order {ref} has side {side!r}")
        self.orders[ref] = Order(side, price, shares)
        lv = self.levels[side]
        lv[price] = lv.get(price, 0) + shares

    def take(self, ref: int, shares: int) -> Order:
        """Take ``shares`` off order ``ref``; it leaves the book at zero."""
        o = self.orders.get(ref)
        if o is None:
            raise ItchError(f"order {ref} is not in the book")
        if shares > o.shares:
            raise ItchError(f"order {ref} has {o.shares} shares, not {shares}")
        o.shares -= shares
        lv = self.levels[o.side]
        left = lv[o.price] - shares
        if left:
            lv[o.price] = left
        else:
            del lv[o.price]
        if o.shares == 0:
            del self.orders[ref]
        return o

    def delete(self, ref: int) -> Order:
        o = self.orders.get(ref)
        if o is None:
            raise ItchError(f"order {ref} is not in the book")
        return self.take(ref, o.shares)

    def best(self) -> tuple[int | None, int | None]:
        bids, asks = self.levels["B"], self.levels["S"]
        return (max(bids) if bids else None, min(asks) if asks else None)


_U32 = struct.Struct(">I")
_U64 = struct.Struct(">Q")


def _ts(msg: bytes) -> int:
    return int.from_bytes(msg[5:11], "big")


def apply(book: Book, msg: bytes) -> str:
    """Apply one message of this stock to the book; returns its type."""
    t = chr(msg[0])
    expected = LENGTHS.get(t)
    if expected is not None and len(msg) != expected:
        raise ItchError(f"{t} message of {len(msg)} bytes, expected {expected}")
    if t in "AF":
        ref = _U64.unpack_from(msg, 11)[0]
        side = chr(msg[19])
        shares = _U32.unpack_from(msg, 20)[0]
        price = _U32.unpack_from(msg, 32)[0]
        book.add(ref, side, price, shares)
    elif t in "ECX":
        book.take(_U64.unpack_from(msg, 11)[0], _U32.unpack_from(msg, 19)[0])
    elif t == "D":
        book.delete(_U64.unpack_from(msg, 11)[0])
    elif t == "U":
        old = book.delete(_U64.unpack_from(msg, 11)[0])
        new = _U64.unpack_from(msg, 19)[0]
        book.add(new, old.side, _U32.unpack_from(msg, 31)[0], _U32.unpack_from(msg, 27)[0])
    return t


@dataclass
class Replay:
    symbol: str
    messages: Counter[str] = field(default_factory=Counter)
    checks: int = 0  # book states checked during market hours
    crossed: int = 0  # of those, how many had best bid >= best ask
    last_bid: int | None = None  # best bid and ask at the last check
    last_ask: int | None = None
    open_orders: int = 0  # orders left at the end of the file


def replay(path: Path, check_every: int = 1000) -> Replay:
    """Rebuild one stock's book from its file, checking it every ``check_every`` book
    messages during market hours. A message that does not fit the book raises."""
    with gzip.open(path, "rb") as f:
        msgs = frames(f)
        book = Book()
        out: Replay | None = None
        locate = None
        since = 0
        regular = opened = closed = False
        for msg in msgs:
            if msg[0] == _R and locate is None:
                locate = (msg[1] << 8) | msg[2]
                out = Replay(symbol_of(msg))
                continue
            loc = (msg[1] << 8) | msg[2]
            if loc == 0:
                ev = market_hours_event(msg)
                if ev == "Q" and not opened:
                    regular = opened = True
                elif ev == "M" and opened:
                    regular, closed = False, True
                continue
            if out is None or loc != locate:
                raise ItchError(f"message for locate {loc} before or outside {path.name}")
            t = apply(book, msg)
            out.messages[t] += 1
            if t in "AFECXDU":
                since += 1
                if since >= check_every and regular:
                    since = 0
                    bid, ask = book.best()
                    out.checks += 1
                    if bid is not None and ask is not None and bid >= ask:
                        out.crossed += 1
                    out.last_bid, out.last_ask = bid, ask
    if out is None:
        raise ItchError(f"{path.name} has no directory entry")
    if not opened:
        raise ItchError(f"{path.name} has no start-of-market-hours event")
    if not closed:
        raise ItchError(f"{path.name} has no end-of-market-hours event after its start")
    out.open_orders = len(book.orders)
    return out
