"""Trading costs and the protection price for limit-on-open orders."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

Side = Literal["buy", "sell"]


@dataclass(frozen=True)
class CostModel:
    """Half the bid-ask spread plus slippage on every trade, and a borrow fee on shorts.

    The borrow fee accrues on the short market value at each close, for the calendar days
    until the next session, on an actual/360 basis as brokers charge it.
    """

    half_spread_bps: float = 2.0
    slippage_bps: float = 3.0
    borrow_bps_per_year: float = 50.0

    def trade_cost(self, notional: float) -> float:
        return abs(notional) * (self.half_spread_bps + self.slippage_bps) / 1e4

    def borrow_cost(self, short_value: float, calendar_days: int) -> float:
        return abs(short_value) * self.borrow_bps_per_year / 1e4 * calendar_days / 360


def protection_price(side: Side, reference: float, band_bps: float) -> float:
    """The limit price for a limit-on-open order: the reference price moved against the
    order by the band, rounded to the cent toward the reference, so no fill can be worse
    than the band. Buys pay at most this; sells receive at least this."""
    if reference <= 0 or band_bps < 0:
        raise ValueError(f"bad reference {reference} or band {band_bps}")
    cents = reference * 100
    if side == "buy":
        return math.floor(round(cents * (1 + band_bps / 1e4), 6)) / 100
    return math.ceil(round(cents * (1 - band_bps / 1e4), 6)) / 100


def fills(side: Side, limit: float, open_price: float) -> bool:
    """Whether a limit-on-open order fills at this opening price."""
    return open_price <= limit if side == "buy" else open_price >= limit
