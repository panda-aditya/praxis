"""Pre-trade risk: every live order passes Fulcrum's ``RiskEngine::check``.

Two jobs live here and nowhere else:

1. **Units.** Fulcrum never sees a float. Prices become integer ticks of one cent and
   quantities whole shares in :func:`to_ticks`, :func:`to_shares` and
   :func:`notional_to_fulcrum`, the only conversions between Praxis's dollars and
   Fulcrum's integers. Anything that cannot be represented exactly is refused, or
   rounded in the direction that makes a limit stricter.

2. **The gate.** :class:`RiskGate` checks each order as a *limit* order at Fulcrum's
   market protection price (the reference price plus the price band for a buy, minus it
   for a sell). That same price is the limit sent to the broker, so the notional Fulcrum
   approves is the most the order can fill at.

Fulcrum's limits are per account and its position check sees one instrument, so the gate
registers one Fulcrum account per symbol, with share limits worked out from that symbol's
reference price. A gate lasts one trading session: build a new one for each run.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, Decimal, InvalidOperation
from enum import Enum
from typing import Literal

from praxis import _fulcrum as fc

FULCRUM_COMMIT = fc.FULCRUM_COMMIT

TICK = Decimal("0.01")
"""One Fulcrum price tick, in dollars. Limit prices for stocks at or above $1 must be
whole cents (Regulation NMS Rule 612), and S&P 500 members trade far above $1."""

INT64_MAX = 2**63 - 1
NANOS_PER_DAY = 86_400 * 10**9

Number = Decimal | int | str | float


class Rounding(Enum):
    EXACT = "exact"  # refuse anything that is not a whole number of ticks
    DOWN = "down"  # towards minus infinity
    UP = "up"  # towards plus infinity
    NEAREST = "nearest"  # half to even


_MODES = {Rounding.DOWN: ROUND_FLOOR, Rounding.UP: ROUND_CEILING, Rounding.NEAREST: ROUND_HALF_EVEN}


class UnitError(ValueError):
    """A value that cannot be given to Fulcrum exactly or safely."""


def _decimal(value: Number) -> Decimal:
    # A float goes through its shortest repr, so 105.35 is 105.35 and not
    # 105.349999999999994315658113919198513031005859375.
    if isinstance(value, bool):
        raise UnitError(f"not a number: {value!r}")
    try:
        d = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    except InvalidOperation:
        raise UnitError(f"not a number: {value!r}") from None
    if not d.is_finite():
        raise UnitError(f"not a finite number: {value!r}")
    return d


def _fits(n: int, what: str) -> int:
    if not -INT64_MAX <= n <= INT64_MAX:
        raise UnitError(f"{what} {n} does not fit in a 64-bit integer")
    return n


def to_ticks(dollars: Number, rounding: Rounding = Rounding.EXACT) -> int:
    """A dollar price as an integer number of ticks."""
    d = _decimal(dollars) / TICK
    if rounding is Rounding.EXACT:
        if d != d.to_integral_value():
            raise UnitError(f"${dollars} is not a whole number of ${TICK} ticks")
        n = int(d)
    else:
        n = int(d.to_integral_value(rounding=_MODES[rounding]))
    return _fits(n, "price in ticks")


def from_ticks(ticks: int) -> Decimal:
    """A tick count as dollars (exact)."""
    return ticks * TICK


def to_shares(shares: Number) -> int:
    """A share count (signed) as an integer. Fractional shares are refused: orders that
    can wait for the opening auction must be in whole shares, and a fractional position
    would make the position check inexact."""
    d = _decimal(shares)
    if d != d.to_integral_value():
        raise UnitError(f"{shares} is not a whole number of shares")
    return _fits(int(d), "share count")


def notional_to_fulcrum(dollars: Number) -> int:
    """A dollar notional limit in Fulcrum's tick x share units, rounded down so the limit
    is never looser than asked."""
    d = _decimal(dollars)
    if d <= 0:
        raise UnitError(f"a notional limit must be positive, got ${dollars}")
    return _fits(int((d / TICK).to_integral_value(rounding=ROUND_FLOOR)), "notional")


def to_nanos(t: datetime) -> int:
    """A timezone-aware time as nanoseconds since the Unix epoch, Fulcrum's timestamp."""
    if t.tzinfo is None or t.utcoffset() is None:
        raise UnitError(f"naive datetime {t!r}")
    delta = t.astimezone(UTC) - datetime(1970, 1, 1, tzinfo=UTC)
    return (delta.days * 86_400 + delta.seconds) * 10**9 + delta.microseconds * 1_000


# --- The gate ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Limits:
    """Risk limits as Praxis states them, in dollars and shares, applied to each symbol."""

    max_order_notional: Decimal  # dollars, at the protection price
    max_position_value: Decimal  # dollars, long or short, at the buy protection price
    max_order_shares: int
    price_band: Decimal  # fraction of the reference price, e.g. 0.05 for 5%
    max_orders_per_session: int = 2
    max_loss: Decimal = Decimal(5_000)  # required by Fulcrum; enforced by the caller

    def __post_init__(self) -> None:
        if not Decimal(0) < self.price_band < Decimal(1):
            raise ValueError("price_band must be a fraction between 0 and 1")
        for name in ("max_order_notional", "max_position_value", "max_loss"):
            if Decimal(getattr(self, name)) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.max_order_shares <= 0 or self.max_orders_per_session <= 0:
            raise ValueError("share and order-count limits must be positive")


@dataclass(frozen=True)
class OrderRequest:
    """An order the strategy wants, before risk. Shares are whole and positive; the
    position and open orders are the broker's, in shares."""

    symbol: str
    side: Literal["buy", "sell"]
    shares: int
    reference_price: Decimal  # the last close, in dollars
    position: int = 0  # signed
    open_buy: int = 0
    open_sell: int = 0


@dataclass(frozen=True)
class Checked:
    """Fulcrum's decision on one order. ``limit_price`` is the price to send to the
    broker; an order is sent only if ``approved``."""

    request: OrderRequest
    approved: bool
    reason: str | None  # Fulcrum's reject reason, or None
    limit_price: Decimal | None  # the protection price, in dollars
    max_notional: Decimal | None  # shares x limit price: the most the order can fill for


class RiskGate:
    """One session's pre-trade checks. Symbols get Fulcrum accounts in the order they are
    first checked; the engine's clock is the time passed to :meth:`check`, which must not
    go backwards."""

    def __init__(self, limits: Limits, *, kill_switch: bool = False) -> None:
        self.limits = limits
        self._engine = fc.RiskEngine()
        self._accounts: dict[str, int] = {}
        if kill_switch:
            self._engine.engage_global_kill_switch()

    @property
    def kill_switch_engaged(self) -> bool:
        return self._engine.global_kill_switch_engaged()

    def engage_kill_switch(self) -> None:
        self._engine.engage_global_kill_switch()

    def _account(self, symbol: str, reference: int) -> int | None:
        """The symbol's Fulcrum account, registered on first use. None if not even one
        share fits under the position limit at this price."""
        if symbol in self._accounts:
            return self._accounts[symbol]
        lim = self.limits
        band = int((Decimal(reference) * lim.price_band).to_integral_value(rounding=ROUND_FLOOR))
        if band <= 0:
            raise UnitError(f"{symbol}: price band rounds to zero ticks at {reference} ticks")
        # Shares are capped at the buy protection price, the highest price the gate allows.
        cap = to_ticks(lim.max_position_value, Rounding.DOWN) // (reference + band)
        if cap <= 0:
            return None
        account = len(self._accounts) + 1
        self._engine.register_account(
            account,
            fc.RiskLimits(
                max_order_quantity=lim.max_order_shares,
                max_order_notional=notional_to_fulcrum(lim.max_order_notional),
                max_long=cap,
                max_short=cap,
                price_band_ticks=band,
                max_orders_per_window=lim.max_orders_per_session,
                rate_window=NANOS_PER_DAY,
                max_loss=notional_to_fulcrum(lim.max_loss),
            ),
        )
        self._accounts[symbol] = account
        return account

    def check(self, request: OrderRequest, now: datetime) -> Checked:
        if request.shares <= 0:
            raise ValueError(f"{request.symbol}: order for {request.shares} shares")
        if request.reference_price <= 0:
            raise ValueError(f"{request.symbol}: reference price {request.reference_price}")
        if request.open_buy < 0 or request.open_sell < 0:
            raise ValueError(f"{request.symbol}: negative open order quantity")
        reference = to_ticks(request.reference_price, Rounding.NEAREST)
        side = fc.Side.Buy if request.side == "buy" else fc.Side.Sell
        account = self._account(request.symbol, reference)
        if account is None:
            return Checked(request, False, "PositionLimit", None, None)
        protection = self._engine.market_protection_price(account, side, reference)
        assert protection is not None  # a reference was given
        if protection <= 0:
            return Checked(request, False, "PriceBand", None, None)
        reason = self._engine.check(
            fc.RiskEngine.Order(
                account=account,
                side=side,
                type=fc.OrderType.Limit,
                price=protection,
                quantity=to_shares(request.shares),
            ),
            to_nanos(now),
            fc.RiskEngine.Snapshot(
                position=to_shares(request.position),
                open_buy=to_shares(request.open_buy),
                open_sell=to_shares(request.open_sell),
                reference=reference,
            ),
        )
        limit_price = from_ticks(protection)
        name = None if reason is None else fc.reject_reason_name(reason)
        # A buy limit caps the price paid, so its notional is at most shares x limit. A
        # sell limit is a floor: it can fill above. Its exposure is bounded instead at the
        # top of the band, the buy protection price, and must fit the notional limit too.
        # (A plain sell limit-on-open cannot enforce a hard ceiling if the open gaps past
        # the band; this bound is what orders are sized and checked against.)
        worst = limit_price
        if request.side == "sell":
            upper = self._engine.market_protection_price(account, fc.Side.Buy, reference)
            assert upper is not None
            worst = from_ticks(upper)
        max_notional = worst * request.shares
        if name is None and max_notional > self.limits.max_order_notional:
            name = "OrderNotional"
        return Checked(request, name is None, name, limit_price, max_notional)
