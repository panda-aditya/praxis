"""P16's quoting rule: Avellaneda-Stoikov-style inventory skew on a tick grid.

Fixed before any result. The reservation price moves against inventory, so a long
position quotes its bid further back (buying less) and a short one its ask; on a one-cent
grid that is one tick per lot held. At the inventory limit the side that would add to the
position is not quoted. Quotes join the best bid and ask otherwise. No quote is placed on a
one-sided, locked or crossed book. The optional signal (the P14 classifier's prediction)
withdraws the side it predicts the mid will move through: no bid when it predicts down,
no ask when it predicts up.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Params:
    lot: int = 100  # shares per quote
    max_inventory: int = 500  # shares, either way
    skew_ticks_per_lot: int = 1
    tick: int = 100  # one cent, in LOBSTER's price units (dollars x 10,000)
    horizon_ns: int = 10_000_000_000  # adverse selection is measured over 10 seconds


def quotes(
    bid: int | None, ask: int | None, inventory: int, p: Params, signal: int = 0
) -> tuple[int | None, int | None]:
    """(bid price or None, ask price or None) to rest at, given the best bid and ask."""
    if bid is None or ask is None or ask - bid < p.tick:
        return None, None
    lots = int(inventory / p.lot)  # toward zero
    skew = lots * p.skew_ticks_per_lot
    q_bid: int | None = bid - max(0, skew) * p.tick
    q_ask: int | None = ask + max(0, -skew) * p.tick
    if inventory + p.lot > p.max_inventory or signal < 0:
        q_bid = None
    if inventory - p.lot < -p.max_inventory or signal > 0:
        q_ask = None
    return q_bid, q_ask
