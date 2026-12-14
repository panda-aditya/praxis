"""A price-level order book kept from Binance's diff-depth stream and REST snapshots.

It follows Binance's documented procedure for a correct local book:

1. Buffer the stream's events from the moment the connection opens.
2. Fetch a snapshot. If its ``lastUpdateId`` is older than the first buffered event's
   first update id ``U``, fetch another.
3. Drop buffered events whose last update id ``u`` is at or before the snapshot's, and
   apply the rest.
4. Apply each later event. Every event carries the update ids ``U``..``u`` it covers, and
   the next event starts at ``u + 1``: an event that starts later means updates were
   lost, so the book is thrown away and rebuilt from a new snapshot (``Gap``).

Each update sets a level's total quantity; a quantity of zero removes the level. Prices
and quantities are ``Decimal``, parsed from the strings Binance sends. A snapshot holds
at most 5,000 levels a side, so levels deeper than that are unknown until they change.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any


class Gap(Exception):
    """Updates were lost between two events, or between a snapshot and an event."""

    def __init__(self, symbol: str, expected: int, got: int) -> None:
        super().__init__(f"{symbol}: next update {expected} expected, event starts at {got}")
        self.symbol = symbol
        self.expected = expected
        self.got = got


class L2Book:
    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.reset()

    def reset(self) -> None:
        """Forget the book; events are buffered until the next snapshot."""
        self.update_id: int | None = None
        self.bids: dict[Decimal, Decimal] = {}
        self.asks: dict[Decimal, Decimal] = {}
        self.buffer: list[dict[str, Any]] = []

    @property
    def synced(self) -> bool:
        return self.update_id is not None

    def on_event(self, event: dict[str, Any]) -> None:
        """Buffer a diff-depth event, or apply it once the book is synced."""
        if self.update_id is None:
            self.buffer.append(event)
            return
        try:
            self._apply(event)
        except Gap:
            self.reset()
            self.buffer.append(event)  # newer than anything lost: keep it for the resync
            raise

    def load_snapshot(self, snapshot: dict[str, Any]) -> bool:
        """Start the book from a REST snapshot and apply what was buffered. Returns False
        when the snapshot is older than the buffered events, so another is needed; raises
        ``Gap`` (book reset, later events kept) when the buffer does not join it."""
        last = int(snapshot["lastUpdateId"])
        if self.buffer and last < int(self.buffer[0]["U"]):
            return False
        pending = self.buffer
        self.reset()
        self.bids = _levels(snapshot["bids"])
        self.asks = _levels(snapshot["asks"])
        self.update_id = last
        for i, event in enumerate(pending):
            try:
                self._apply(event)
            except Gap:
                self.reset()
                self.buffer = pending[i:]
                raise
        return True

    def _apply(self, event: dict[str, Any]) -> None:
        assert self.update_id is not None
        first, last = int(event["U"]), int(event["u"])
        if last <= self.update_id:
            return  # already in the book
        if first > self.update_id + 1:
            raise Gap(self.symbol, self.update_id + 1, first)
        _update(self.bids, event["b"])
        _update(self.asks, event["a"])
        self.update_id = last

    def best(self) -> tuple[Decimal | None, Decimal | None]:
        return (max(self.bids) if self.bids else None, min(self.asks) if self.asks else None)

    def crossed(self) -> bool:
        bid, ask = self.best()
        return bid is not None and ask is not None and bid >= ask


def _levels(rows: list[list[str]]) -> dict[Decimal, Decimal]:
    book: dict[Decimal, Decimal] = {}
    _update(book, rows)
    return book


def _update(side: dict[Decimal, Decimal], rows: list[list[str]]) -> None:
    for price, quantity in rows:
        p, q = Decimal(price), Decimal(quantity)
        if q == 0:
            side.pop(p, None)
        else:
            side[p] = q
