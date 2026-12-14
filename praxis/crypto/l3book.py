"""A Kraken level 3 (order-by-order) book, kept from the WebSocket v2 ``level3`` channel.

The recorder keeps one per symbol only to check Kraken's checksum after every message: a
mismatch means a message was lost or misapplied, and the recording is resubscribed for a
fresh snapshot. Prices and quantities stay ``Decimal`` as Kraken sent them, because the
checksum is computed over their exact digits, trailing zeros included.

Within a price level orders keep the order they arrived in: a snapshot lists each level's
queue in order, an ``add`` joins the back, a ``modify`` keeps its place. A price amend
arrives as a ``delete`` at the old price and an ``add`` at the new one. After every update
the book is cut to the subscribed depth (price levels per side), since Kraken sends no
delete for levels that fall out of it.
"""

from __future__ import annotations

import zlib
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

CHECKSUM_LEVELS = 10


class ChecksumMismatch(Exception):
    def __init__(self, symbol: str, expected: int, actual: int) -> None:
        super().__init__(f"{symbol}: checksum {actual}, Kraken sent {expected}")
        self.symbol = symbol
        self.expected = expected
        self.actual = actual


def digits(value: Decimal) -> str:
    """Kraken's checksum form of a number: its digits without the point or leading zeros."""
    return format(value, "f").replace(".", "").lstrip("0")


class L3Book:
    def __init__(self, symbol: str, depth: int) -> None:
        self.symbol = symbol
        self.depth = depth
        # price -> {order_id: quantity}, in queue order
        self.bids: dict[Decimal, dict[str, Decimal]] = {}
        self.asks: dict[Decimal, dict[str, Decimal]] = {}
        self._where: dict[str, tuple[str, Decimal]] = {}  # order_id -> (side, price)

    def _side(self, name: str) -> dict[Decimal, dict[str, Decimal]]:
        return self.bids if name == "bids" else self.asks

    def _remove(self, order_id: str) -> None:
        where = self._where.pop(order_id, None)
        if where is None:
            return
        side, price = where
        level = self._side(side).get(price)
        if level is None:
            return
        level.pop(order_id, None)
        if not level:
            del self._side(side)[price]

    def _add(self, side: str, order: Mapping[str, Any]) -> None:
        order_id = str(order["order_id"])
        self._remove(order_id)  # an add for a known order moves it to the back
        price = Decimal(order["limit_price"])
        self._side(side).setdefault(price, {})[order_id] = Decimal(order["order_qty"])
        self._where[order_id] = (side, price)

    def snapshot(self, entry: Mapping[str, Any]) -> None:
        self.bids.clear()
        self.asks.clear()
        self._where.clear()
        for side in ("bids", "asks"):
            for order in entry.get(side, ()):
                self._add(side, order)
        self._truncate()

    def update(self, entry: Mapping[str, Any]) -> None:
        for side in ("bids", "asks"):
            for order in entry.get(side, ()):
                event = order["event"]
                if event == "add":
                    self._add(side, order)
                elif event == "modify":
                    order_id = str(order["order_id"])
                    where = self._where.get(order_id)
                    if where is None:
                        self._add(side, order)
                    else:
                        level = self._side(where[0])[where[1]]
                        level[order_id] = Decimal(order["order_qty"])
                elif event == "delete":
                    self._remove(str(order["order_id"]))
                else:
                    raise ValueError(f"{self.symbol}: unknown level3 event {event!r}")
        self._truncate()

    def _truncate(self) -> None:
        for side, best_first in (("bids", True), ("asks", False)):
            book = self._side(side)
            if len(book) <= self.depth:
                continue
            for price in sorted(book, reverse=best_first)[self.depth :]:
                for order_id in book.pop(price):
                    self._where.pop(order_id, None)

    def levels(self, side: str) -> list[tuple[Decimal, list[tuple[str, Decimal]]]]:
        book = self._side(side)
        prices = sorted(book, reverse=side == "bids")
        return [(p, list(book[p].items())) for p in prices]

    def checksum(self) -> int:
        """Kraken's CRC32 over the top ten price levels of each side, asks then bids."""
        parts: list[str] = []
        for side in ("asks", "bids"):
            for price, orders in self.levels(side)[:CHECKSUM_LEVELS]:
                for _, qty in orders:
                    parts.append(digits(price) + digits(qty))
        return zlib.crc32("".join(parts).encode("ascii"))

    def verify(self, expected: int) -> None:
        actual = self.checksum()
        if actual != expected:
            raise ChecksumMismatch(self.symbol, expected, actual)


def apply_message(books: Mapping[str, L3Book], message: Mapping[str, Any]) -> int:
    """Apply one parsed ``level3`` message to the books and check every checksum it carries.

    Returns how many symbol entries it held. Raises ``ChecksumMismatch``. Messages that
    are not level 3 book data are ignored.
    """
    if message.get("channel") != "level3" or message.get("type") not in ("snapshot", "update"):
        return 0
    entries: Iterable[Mapping[str, Any]] = message.get("data", ())
    count = 0
    for entry in entries:
        book = books.get(str(entry["symbol"]))
        if book is None:
            continue
        if message["type"] == "snapshot":
            book.snapshot(entry)
        else:
            book.update(entry)
        if "checksum" in entry:
            book.verify(int(entry["checksum"]))
        count += 1
    return count
