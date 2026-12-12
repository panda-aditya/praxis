"""Fulcrum's risk engine through the bindings, and the gate every live order passes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from praxis import _fulcrum as fc
from praxis.risk import (
    FULCRUM_COMMIT,
    Limits,
    OrderRequest,
    RiskGate,
    Rounding,
    UnitError,
    from_ticks,
    notional_to_fulcrum,
    to_nanos,
    to_shares,
    to_ticks,
)

T0 = datetime(2026, 12, 14, 21, 30, tzinfo=UTC)


# --- units ------------------------------------------------------------------------------


def test_prices_become_ticks_exactly_or_not_at_all() -> None:
    assert to_ticks("105.35") == 10535
    assert to_ticks(105.35) == 10535  # the float's shortest repr, not its binary expansion
    assert to_ticks(Decimal("0.01")) == 1
    assert to_ticks(-3) == -300
    with pytest.raises(UnitError, match="whole number of"):
        to_ticks("105.355")
    assert to_ticks("105.355", Rounding.DOWN) == 10535
    assert to_ticks("105.355", Rounding.UP) == 10536
    assert to_ticks("105.355", Rounding.NEAREST) == 10536  # half to even
    assert to_ticks("105.345", Rounding.NEAREST) == 10534
    assert to_ticks("-1.005", Rounding.DOWN) == -101
    assert from_ticks(10535) == Decimal("105.35")


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "abc", True, "1e30"])
def test_values_fulcrum_cannot_hold_are_refused(bad: object) -> None:
    with pytest.raises(UnitError):
        to_ticks(bad)  # type: ignore[arg-type]


def test_shares_must_be_whole() -> None:
    assert to_shares("12") == 12
    assert to_shares(-7.0) == -7
    with pytest.raises(UnitError, match="whole number of shares"):
        to_shares("10.5")


def test_notional_limits_round_down() -> None:
    assert notional_to_fulcrum("10000") == 1_000_000
    assert notional_to_fulcrum("0.019") == 1
    with pytest.raises(UnitError):
        notional_to_fulcrum(0)


def test_timestamps_are_nanoseconds_since_the_epoch() -> None:
    assert to_nanos(datetime(1970, 1, 1, 0, 0, 1, 5, tzinfo=UTC)) == 1_000_005_000
    with pytest.raises(UnitError, match="naive"):
        to_nanos(datetime(2026, 1, 1))


# --- bindings ---------------------------------------------------------------------------


def test_the_bindings_are_built_from_fulcrum_v1() -> None:
    assert FULCRUM_COMMIT == "97be6377b5b3fa93e04742b1a3fa501d9ab95d3b"


def test_reject_reasons_are_numbered_in_check_order() -> None:
    names = [
        "PriceOutOfRange",
        "UnknownAccount",
        "KillSwitch",
        "RateLimited",
        "OrderQuantity",
        "NoReferencePrice",
        "PriceBand",
        "OrderNotional",
        "PositionLimit",
    ]
    assert [r.name for r in fc.RejectReason] == names
    assert [int(r) for r in fc.RejectReason] == list(range(len(names)))
    assert [fc.reject_reason_name(r) for r in fc.RejectReason] == names


def test_the_first_failing_check_is_the_one_reported() -> None:
    """An order that breaks every check is fixed one check at a time; each time the
    reason reported is the next one in RejectReason order."""
    engine = fc.RiskEngine()
    limits = fc.RiskLimits(
        max_order_quantity=10,
        max_order_notional=5_000,
        max_long=5,
        max_short=5,
        price_band_ticks=100,
        max_orders_per_window=1,
        rate_window=1_000,
        max_loss=1,
    )

    def order(price: int, quantity: int) -> fc.RiskEngine.Order:
        return fc.RiskEngine.Order(
            account=7, side=fc.Side.Buy, type=fc.OrderType.Limit, price=price, quantity=quantity
        )

    def snap(reference: int | None, position: int) -> fc.RiskEngine.Snapshot:
        return fc.RiskEngine.Snapshot(
            position=position, open_buy=0, open_sell=0, reference=reference
        )

    seen = [engine.check(order(5_000, 20), 0, snap(None, 9))]
    engine.register_account(7, limits)
    engine.engage_kill_switch(7)
    seen.append(engine.check(order(5_000, 20), 0, snap(None, 9)))
    engine.disengage_kill_switch(7)
    seen.append(engine.check(order(5_000, 20), 0, snap(None, 9)))  # counts: 1 in window
    seen.append(engine.check(order(5_000, 20), 1, snap(None, 9)))  # window full
    seen.append(engine.check(order(5_000, 8), 2_000, snap(None, 9)))
    seen.append(engine.check(order(5_000, 8), 4_000, snap(1_000, 9)))
    seen.append(engine.check(order(1_050, 8), 6_000, snap(1_000, 9)))  # 8 x 1,050 > 5,000
    seen.append(engine.check(order(1_050, 4), 8_000, snap(1_000, 3)))  # 3 + 4 > 5
    seen.append(engine.check(order(1_050, 4), 10_000, snap(1_000, 0)))
    expected = [
        fc.RejectReason.UnknownAccount,
        fc.RejectReason.KillSwitch,
        fc.RejectReason.OrderQuantity,
        fc.RejectReason.RateLimited,
        fc.RejectReason.NoReferencePrice,
        fc.RejectReason.PriceBand,
        fc.RejectReason.OrderNotional,
        fc.RejectReason.PositionLimit,
        None,
    ]
    assert seen == expected


def test_malformed_input_raises_instead_of_deciding() -> None:
    engine = fc.RiskEngine()
    bad = dict(
        max_order_quantity=1,
        max_order_notional=1,
        max_long=1,
        max_short=1,
        price_band_ticks=1,
        max_orders_per_window=1,
        rate_window=1,
        max_loss=0,
    )
    with pytest.raises(ValueError, match="every limit must be positive"):
        engine.register_account(1, fc.RiskLimits(**bad))
    with pytest.raises(ValueError, match="not registered"):
        engine.limits(1)


# --- the gate ---------------------------------------------------------------------------

LIMITS = Limits(
    max_order_notional=Decimal(10_000),
    max_position_value=Decimal(20_000),
    max_order_shares=500,
    price_band=Decimal("0.05"),
)


def request(side: str = "buy", shares: int = 90, **kw: object) -> OrderRequest:
    fields: dict[str, object] = {"reference_price": Decimal("100.00"), **kw}
    return OrderRequest("ABC", side, shares, **fields)  # type: ignore[arg-type]


def test_an_order_is_checked_and_sent_at_the_protection_price() -> None:
    gate = RiskGate(LIMITS)
    buy = gate.check(request("buy", 90), T0)
    assert buy.approved
    assert buy.reason is None
    assert buy.limit_price == Decimal("105.00")  # $100 + 5%
    assert buy.max_notional == Decimal("9450.00")
    sell = gate.check(request("sell", 90), T0)
    assert sell.approved
    assert sell.limit_price == Decimal("95.00")


def test_an_order_over_the_share_limit_is_rejected_for_quantity() -> None:
    checked = RiskGate(LIMITS).check(request("buy", 501), T0)
    assert not checked.approved
    assert checked.reason == "OrderQuantity"


def test_notional_is_measured_at_the_protection_price() -> None:
    # 96 x $100 = $9,600 is under the limit, but 96 x $105 = $10,080 is not.
    checked = RiskGate(LIMITS).check(request("buy", 96), T0)
    assert checked.reason == "OrderNotional"


def test_a_sell_is_bounded_at_the_top_of_the_band() -> None:
    # A sell limit is a floor, so 96 shares sold at a $95 limit can fill at $105 or more:
    # $9,120 at the limit, but up to $10,080 at the top of the band, over the $10,000 limit.
    ok = RiskGate(LIMITS).check(request("sell", 95, position=200), T0)
    assert ok.approved
    assert ok.limit_price == Decimal("95.00")
    assert ok.max_notional == Decimal("9975.00")  # 95 x $105
    over = RiskGate(LIMITS).check(request("sell", 96, position=200), T0)
    assert (over.approved, over.reason) == (False, "OrderNotional")


def test_the_position_limit_counts_the_position_and_open_orders() -> None:
    # $20,000 / $105 = 190 shares at most, long or short. Each case gets its own gate,
    # because a gate allows only two orders per symbol.
    def reason(side: str, shares: int, **kw: object) -> str | None:
        return RiskGate(LIMITS).check(request(side, shares, **kw), T0).reason

    assert reason("buy", 50, position=150) == "PositionLimit"  # 200 > 190
    assert reason("buy", 40, position=150) is None  # exactly 190
    assert reason("buy", 30, position=150, open_buy=20) == "PositionLimit"
    assert reason("sell", 80, position=-100, open_sell=10) is None  # exactly -190
    assert reason("sell", 91, position=-100) == "PositionLimit"
    assert reason("sell", 90, position=100) is None  # closing a long is always fine


def test_a_stock_too_dear_for_one_share_is_rejected() -> None:
    gate = RiskGate(LIMITS)
    checked = gate.check(request("buy", 1, reference_price=Decimal("25000")), T0)
    assert checked.reason == "PositionLimit"
    assert checked.limit_price is None


def test_an_engaged_kill_switch_rejects_everything() -> None:
    gate = RiskGate(LIMITS, kill_switch=True)
    assert gate.kill_switch_engaged
    for side in ("buy", "sell"):
        checked = gate.check(request(side, 1), T0)
        assert not checked.approved
        assert checked.reason == "KillSwitch"
    live = RiskGate(LIMITS)
    assert live.check(request("buy", 1), T0).approved
    live.engage_kill_switch()
    assert live.check(request("buy", 1), T0 + timedelta(seconds=1)).reason == "KillSwitch"


def test_a_symbol_gets_at_most_two_orders_a_session() -> None:
    gate = RiskGate(LIMITS)
    assert gate.check(request("buy", 10), T0).approved
    assert gate.check(request("buy", 10), T0).approved
    assert gate.check(request("buy", 10), T0).reason == "RateLimited"
    other = OrderRequest("XYZ", "buy", 10, Decimal("50"))
    assert gate.check(other, T0).approved


def test_the_gate_refuses_bad_requests() -> None:
    gate = RiskGate(LIMITS)
    with pytest.raises(ValueError, match="shares"):
        gate.check(request("buy", 0), T0)
    with pytest.raises(ValueError, match="open order"):
        gate.check(request("buy", 1, open_buy=-1), T0)
    with pytest.raises(UnitError, match="whole number of shares"):
        gate.check(request("buy", 1, position=Decimal("1.5")), T0)
    gate.check(request("buy", 1), T0)
    with pytest.raises(ValueError, match="backwards"):
        gate.check(request("buy", 1), T0 - timedelta(seconds=1))
