"""Replay LOBSTER order-book data through Fulcrum, and fill the strategy's own orders.

The replay is Fulcrum's (``praxis._fulcrum.Replayer``), driven one message at a
time from Python so a strategy can act between messages. With no strategy orders it is the
same replay, message for message, as Fulcrum's own ``replay`` and gives the same hash.

Strategy orders never enter the replayed book: the historical depth stays as recorded, so
the data's own orders keep their fills and the replay keeps agreeing with LOBSTER's rows.
Each strategy order instead holds a virtual place in the queue at its price.

The queue rule
--------------
A strategy order is a passive limit order resting at ``price`` on ``side``. It may not be
marketable when placed: a buy must be below the best ask and a sell above the best bid.

1. **Placing.** The order joins the back of its price level. ``ahead`` is the recorded
   depth at that price when it is placed (from the latest orderbook row while the price is
   in view, else the replay's own book).
2. **Later arrivals queue behind it.** A historical submit at the same side and price after
   placement is behind the order. Its id is remembered.
3. **Cancels ahead move it up.** A partial cancel or delete at the same side and price, of
   an order not remembered as behind, takes its size off ``ahead`` (never below zero). One
   of an order behind changes nothing.
4. **Executions at its price fill the queue ahead first.** A visible execution of size
   ``s`` at the same side and price first takes ``min(s, ahead)`` off ``ahead``; what is
   left of ``s`` fills the strategy order, up to its remaining quantity.
5. **Trades through its price fill it.** A visible execution on the same side at a worse
   price than the order (lower for a buy, higher for a sell) means every order at the
   order's price went first, so ``ahead`` is zero and the order fills from the
   execution's size. That size is shared once: better-priced strategy orders take it
   first (rule 8), and only what is left reaches orders at the execution's own price
   (rule 4), so the strategy never fills more than the message traded.
6. **An order that would have crossed it fills it.** A historical submit on the other side
   at a price that crosses the order (a sell at or below a strategy buy, a buy at or above
   a strategy sell) would have traded with it. Its size fills the queue ahead first, as
   in rule 4, then the strategy order. It still rests in the replay, as recorded. (A
   submit can only cross a price whose recorded depth is zero, so in real data the
   queue ahead is already empty.)
7. **Recorded depth bounds the queue.** After every message, while the price is in view,
   ``ahead`` is cut to the recorded depth at that price if it exceeds it. This covers a
   resync, where Fulcrum sets a price entering view to what the row shows: quantity is
   added at the back (behind the order), and trimmed from the back, which reaches the
   order's place only when the level is shorter than ``ahead``.
8. **Several strategy orders share one message's volume.** An execution or crossing
   submit is passed down the strategy orders in the order the venue would fill them:
   best price first, then the earlier order. Volume one order (or the queue ahead of it)
   took is not available to the next.

Every fill is at the order's own price. Hidden executions, crosses and halts fill nothing:
hidden liquidity ranks behind displayed orders at a price, and the data does not say how
much of a hidden execution would have reached a displayed order.

While the order's price is out of view (beyond the last level of a full side), the file
has no messages for it, so ``ahead`` is left as it is until the price comes back into view.
A cancel at the price of an order whose arrival the file never showed (one resting before
the file, or placed while the price was out of view) is counted as ahead, and rule 7 then
bounds what that can do.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from itertools import zip_longest
from pathlib import Path
from typing import TextIO

from praxis._fulcrum import (
    BookRow,
    EventType,
    LobsterMessage,
    OrderBook,
    ReplayConfig,
    Replayer,
    ReplayError,
    ReplayStats,
    Side,
    count_lobster_levels,
    parse_lobster_message,
    parse_lobster_row,
)


@dataclass(frozen=True, slots=True)
class Fill:
    order_id: int
    line: int
    time: int  # nanoseconds after midnight
    price: int
    quantity: int
    rule: int  # which rule of the queue rule filled it: 4, 5 or 6


@dataclass(slots=True)
class StrategyOrder:
    id: int
    side: Side
    price: int
    quantity: int  # as placed
    remaining: int
    ahead: int
    placed_line: int
    behind: set[int] = field(default_factory=set)
    cancelled: bool = False

    @property
    def active(self) -> bool:
        return self.remaining > 0 and not self.cancelled


def _lines(handle: TextIO) -> Iterator[str]:
    for raw in handle:
        yield raw.rstrip("\r\n")


class LobsterReplay:
    """One LOBSTER message file and its orderbook file, replayed a message at a time."""

    def __init__(
        self,
        messages: Path | str,
        orderbook: Path | str,
        config: ReplayConfig | None = None,
    ) -> None:
        self._msg_file: TextIO | None = open(messages, encoding="ascii", newline="")  # noqa: SIM115
        self._book_file: TextIO | None = open(orderbook, encoding="ascii", newline="")  # noqa: SIM115
        self._pairs: Iterator[tuple[str | None, str | None]] = zip_longest(
            _lines(self._msg_file), _lines(self._book_file)
        )
        self._start(config)

    @classmethod
    def from_lines(
        cls, pairs: Iterable[tuple[str, str]], config: ReplayConfig | None = None
    ) -> LobsterReplay:
        """A replay of (message line, orderbook line) pairs in LOBSTER's formats, made on
        the fly (``praxis.lob.sim`` converts ITCH days this way) instead of read from files."""
        self = cls.__new__(cls)
        self._msg_file = self._book_file = None
        self._pairs = iter(pairs)
        self._start(config)
        return self

    def _start(self, config: ReplayConfig | None) -> None:
        self._replayer = Replayer(config or ReplayConfig())
        self._levels = 0
        self._ended = False
        self.line = 0
        self.message: LobsterMessage | None = None
        self.row: BookRow | None = None
        self.orders: dict[int, StrategyOrder] = {}
        self._live: dict[int, StrategyOrder] = {}  # the orders still resting
        self.fills: list[Fill] = []
        self._next_id = 1
        self._hash: int | None = None

    # --- Driving the replay ---------------------------------------------------------

    def step(self) -> LobsterMessage | None:
        """Apply the next message (the first call builds the starting book). Returns it,
        or None at the end of the files."""
        if self._hash is not None:
            raise RuntimeError("the replay is finished")
        text, row_text = next(self._pairs, (None, None))
        if (text is None) != (row_text is None):
            raise ReplayError("the message and orderbook files have different lengths")
        if text is None or row_text is None:
            self._ended = True
            self.close()
            return None
        self.line += 1
        if self.line == 1:
            self._levels = count_lobster_levels(row_text, 1)
        message = parse_lobster_message(text, self.line)
        row = parse_lobster_row(row_text, self._levels, self.line)
        if self.line == 1:
            self._replayer.initialise(message, row, self._levels, 1)
        else:
            self._replayer.apply(message, row, self.line)
        self.message, self.row = message, row
        if self.line > 1 and self._live:
            self._apply_rules(message, row)
            self._live = {i: o for i, o in self._live.items() if o.active}
        return message

    def run(self) -> None:
        while self.step() is not None:
            pass

    def finish(self) -> int:
        """Close the files and return Fulcrum's replay hash. Call once, at the end."""
        if self._hash is None:
            if not self._ended:
                raise RuntimeError("finish() before the end of the files")
            self._hash = self._replayer.finish()
            self.close()
        return self._hash

    def close(self) -> None:
        """Close the files. A replay that reaches the end closes them itself."""
        for f in (self._msg_file, self._book_file):
            if f is not None:
                f.close()

    def __enter__(self) -> LobsterReplay:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def stats(self) -> ReplayStats:
        return self._replayer.stats

    @property
    def book(self) -> OrderBook:
        return self._replayer.venue.book

    # --- Strategy orders ------------------------------------------------------------

    def place(self, side: Side, price: int, quantity: int) -> StrategyOrder:
        """Place a passive limit order behind the current depth at ``price``."""
        if self.row is None:
            raise RuntimeError("step() at least once before placing an order")
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        best_bid = self.row.bids[0][0] if self.row.bids else None
        best_ask = self.row.asks[0][0] if self.row.asks else None
        if side == Side.Buy and best_ask is not None and price >= best_ask:
            raise ValueError(f"a buy at {price} would cross the best ask {best_ask}")
        if side == Side.Sell and best_bid is not None and price <= best_bid:
            raise ValueError(f"a sell at {price} would cross the best bid {best_bid}")
        depth = self._recorded_depth(side, price, self.row)
        order = StrategyOrder(
            id=self._next_id,
            side=side,
            price=price,
            quantity=quantity,
            remaining=quantity,
            ahead=depth if depth is not None else self.book.depth_at(side, price),
            placed_line=self.line,
        )
        self._next_id += 1
        self.orders[order.id] = order
        self._live[order.id] = order
        return order

    def cancel(self, order_id: int) -> int:
        """Cancel a strategy order. Returns the quantity that was still resting."""
        order = self.orders[order_id]
        left = order.remaining if order.active else 0
        order.cancelled = True
        self._live.pop(order_id, None)
        return left

    # --- The queue rule -------------------------------------------------------------

    def _levels_of(self, side: Side, row: BookRow) -> list[tuple[int, int]]:
        return row.bids if side == Side.Buy else row.asks

    def _recorded_depth(self, side: Side, price: int, row: BookRow) -> int | None:
        """Depth at ``price`` in the row, 0 for an empty price in view, None out of view."""
        levels = self._levels_of(side, row)
        for p, size in levels:
            if p == price:
                return size
        if len(levels) < self._levels:
            return 0  # the side isn't full, so the whole side is in view
        worst = levels[-1][0]
        in_view = price > worst if side == Side.Buy else price < worst
        return 0 if in_view else None

    def _fill(
        self, order: StrategyOrder, quantity: int, message: LobsterMessage, rule: int
    ) -> None:
        q = min(quantity, order.remaining)
        if q <= 0:
            return
        order.remaining -= q
        self.fills.append(Fill(order.id, self.line, message.time, order.price, q, rule))

    def _better(self, side: Side, price: int, than: int) -> bool:
        """True if ``price`` has priority over ``than`` on ``side``."""
        return price > than if side == Side.Buy else price < than

    def _priority(self, orders: list[StrategyOrder]) -> list[StrategyOrder]:
        """Best price first, then the earlier order: the order the venue would fill them."""
        return sorted(orders, key=lambda o: (-o.price if o.side == Side.Buy else o.price, o.id))

    def _apply_rules(self, message: LobsterMessage, row: BookRow) -> None:
        kind = message.type
        active = [o for o in self._live.values() if o.active]
        same = [o for o in active if o.side == message.side]

        if kind == EventType.Submit:
            for order in same:
                if message.price == order.price:
                    order.behind.add(message.order_id)  # rule 2
            crossed = [
                o
                for o in active
                if (o.side == Side.Buy and message.side == Side.Sell and message.price <= o.price)
                or (o.side == Side.Sell and message.side == Side.Buy and message.price >= o.price)
            ]
            self._consume(self._priority(crossed), message.size, message, 6)
        elif kind in (EventType.PartialCancel, EventType.Delete):
            for order in same:
                if message.price != order.price:
                    continue
                if message.order_id in order.behind:
                    if kind == EventType.Delete:
                        order.behind.discard(message.order_id)
                else:
                    order.ahead = max(0, order.ahead - message.size)  # rule 3
        elif kind == EventType.VisibleExecution:
            volume = message.size
            for order in self._priority(same):
                if self._better(order.side, order.price, message.price):
                    order.ahead = 0  # rule 5
                    before = order.remaining
                    self._fill(order, volume, message, 5)
                    volume -= before - order.remaining
            at_price = [o for o in same if o.price == message.price]
            self._consume(self._priority(at_price), volume, message, 4)

        for order in active:
            if order.active:
                depth = self._recorded_depth(order.side, order.price, row)
                if depth is not None and order.ahead > depth:
                    order.ahead = depth  # rule 7

    def _consume(
        self, orders: list[StrategyOrder], volume: int, message: LobsterMessage, rule: int
    ) -> None:
        """Pass ``volume`` down ``orders`` in priority order. Each order's queue ahead is
        used first, then the order itself. Volume taken from the queue ahead of one order
        is also gone from the queue ahead of every order after it, so two strategy orders
        never both take the same volume."""
        used = 0  # historical volume taken so far in this message
        for order in orders:
            if not order.active:
                continue
            order.ahead = max(0, order.ahead - used)
            if volume <= 0:
                continue  # nothing left to fill, but the queue ahead still moved
            taken = min(volume, order.ahead)
            order.ahead -= taken
            volume -= taken
            used += taken
            before = order.remaining
            self._fill(order, volume, message, rule)
            volume -= before - order.remaining
