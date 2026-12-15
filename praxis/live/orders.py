"""From target weights to sent orders, exactly once.

:func:`plan` turns target shares into whole-share orders against the broker's positions.
Every planned order goes through Fulcrum (:class:`praxis.risk.RiskGate`), every intent
is journalled and the batch is closed with an ``intents_recorded`` marker before anything
is sent; :func:`send_batch` then sends the approved ones as day limit orders at the
checked protection price (:data:`TIME_IN_FORCE`). Each ``client_order_id`` is
deterministic, so a resend of the same order is refused by the broker as a duplicate.

Before the first send, every intent is looked up at the broker and any order it already
has must match the intent in full (symbol, side, quantity, limit price, time in force);
one mismatch stops the batch before anything is sent. On a retry, each missing order is
checked by Fulcrum again against the account as it is now, at the same limit price, and
the order window is checked again before each send.

A send that fails stops the run. A network error is ambiguous (the order may have
arrived), so it is left for the retry, which finds it by its id. A refusal is certain, and
a basket that is only partly accepted could leave a one-sided book, so the accepted part
is cancelled and the session does not trade.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from praxis.live.broker import (
    Broker,
    BrokerError,
    BrokerOrder,
    DuplicateOrderError,
    NewOrder,
    OrderRefused,
    Position,
    Side,
)
from praxis.live.journal import Event, Journal, client_order_id
from praxis.risk import Checked, OrderRequest, RiskGate

# Day limit orders from 16 December 2026. Sent before the open, they can fill at the open
# or later that session, never beyond the checked limit. The paper account fills
# opening-auction (``opg``) orders at random and cancels them 30 seconds after the open,
# so the paper book lagged its targets by days; a real account would fill them in the
# auction. Intents journalled before the change carry no time in force and were ``opg``.
TIME_IN_FORCE = "day"


class RunError(RuntimeError):
    """The run must stop and send nothing more."""


@dataclass(frozen=True)
class Planned:
    symbol: str
    side: Side
    qty: int
    reference_price: Decimal
    position: int
    target: int

    @property
    def opens_short(self) -> bool:
        return self.side == "sell" and self.position - self.qty < 0


@dataclass(frozen=True)
class Skip:
    symbol: str
    reason: str


def target_shares(
    weights: Mapping[str, float], equity: Decimal, closes: Mapping[str, Decimal]
) -> dict[str, int]:
    """Whole shares for each weight at the decision close, rounded towards zero so no
    target is larger than its weight."""
    out: dict[str, int] = {}
    for symbol, w in weights.items():
        if not math.isfinite(w):
            raise RunError(f"{symbol}: weight {w}")
        if w == 0:
            continue
        price = closes.get(symbol)
        if price is None or price <= 0:
            raise RunError(f"{symbol}: target weight {w} but no close to size it")
        shares = int(Decimal(repr(w)) * equity / price)  # int() truncates towards zero
        if shares:
            out[symbol] = shares
    return out


def plan(
    targets: Mapping[str, int],
    positions: Iterable[Position],
    closes: Mapping[str, Decimal],
    no_trade: Mapping[str, str] | None = None,
) -> tuple[list[Planned], list[Skip]]:
    """Orders that move each position towards its target. Rules:

    - a symbol in ``no_trade`` (for example, a split takes effect at the next open) is
      skipped, with the reason;
    - a position that is not whole shares, or a symbol with no close, is skipped;
    - a position that would cross zero is only closed this session: the broker will not
      sell short while a long is open, so the new side opens the session after.
    """
    held = {p.symbol: p.qty for p in positions}
    no_trade = dict(no_trade or {})
    orders: list[Planned] = []
    skips: list[Skip] = []
    for symbol in sorted(set(targets) | set(held)):
        target = targets.get(symbol, 0)
        qty = held.get(symbol, Decimal(0))
        if qty != qty.to_integral_value():
            skips.append(Skip(symbol, f"position {qty} is not whole shares"))
            continue
        position = int(qty)
        if target == position:
            continue
        if symbol in no_trade:
            skips.append(Skip(symbol, no_trade[symbol]))
            continue
        price = closes.get(symbol)
        if price is None:
            skips.append(Skip(symbol, "no close on the decision session"))
            continue
        goal = target
        if position > 0 > target or position < 0 < target:
            goal = 0
            skips.append(Skip(symbol, f"crosses zero: closing {position} now, {target} next"))
        delta = goal - position
        side: Side = "buy" if delta > 0 else "sell"
        orders.append(Planned(symbol, side, abs(delta), price, position, target))
    return orders, skips


def short_blockers(broker: Broker, planned: Iterable[Planned]) -> dict[str, str]:
    """Orders that would open or add to a short in a stock the broker will not lend.
    Refused by the broker mid-batch they would leave the basket one-sided, so they are
    skipped before anything is checked or sent."""
    out: dict[str, str] = {}
    for p in planned:
        if not p.opens_short:
            continue
        asset = broker.asset(p.symbol)
        if asset is None or not asset.tradable:
            out[p.symbol] = "not tradable at the broker"
        elif not (asset.shortable and asset.easy_to_borrow):
            out[p.symbol] = "not shortable (or hard to borrow) at the broker"
    return out


def check_gross(
    targets: Mapping[str, int], closes: Mapping[str, Decimal], equity: Decimal, max_gross: float
) -> None:
    gross = sum(abs(q) * closes[s] for s, q in targets.items())
    if gross > equity * Decimal(repr(max_gross)):
        raise RunError(f"target gross ${gross:,.2f} is over {max_gross:.0%} of ${equity:,.2f}")


def worst_gross(
    held: Mapping[str, Decimal],
    orders: Iterable[tuple[str, Decimal, Decimal]],
    closes: Mapping[str, Decimal],
) -> Decimal:
    """The largest gross the book can have after the open: each order (symbol, signed
    shares, most it can fill for) fills or misses on its own, so each symbol is at
    whichever is larger, its position now or after its order, valued at the worst price
    its order allows when that is above the close."""
    after = {s: (q, q) for s, q in held.items()}
    worst_price: dict[str, Decimal] = {}
    for symbol, signed, max_notional in orders:
        now = held.get(symbol, Decimal(0))
        after[symbol] = (now, now + signed)
        worst_price[symbol] = max_notional / abs(signed)
    worst = Decimal(0)
    for symbol, (before, later) in after.items():
        price = closes.get(symbol)
        if price is None:
            raise RunError(f"{symbol}: held with no close to value it")
        worst += max(abs(before), abs(later)) * max(price, worst_price.get(symbol, price))
    return worst


def check_worst_case(
    positions: Iterable[Position],
    planned: list[Planned],
    checked: list[Checked],
    closes: Mapping[str, Decimal],
    equity: Decimal,
    max_gross: float,
    buying_power: Decimal,
) -> None:
    """Each order fills or misses its limit on its own, so the book after the open can be
    any mix. The worst gross is each symbol at whichever is larger, its position now or
    after its order, valued at the worst price its order allows (a buy's limit, the top
    of a sale's band) when that is above the close; it must stay under ``max_gross``.
    The approved orders' exposure must fit the buying power."""
    held = {p.symbol: p.qty for p in positions}
    orders: list[tuple[str, Decimal, Decimal]] = []
    need = Decimal(0)
    for p, c in zip(planned, checked, strict=True):
        if not c.approved:
            continue
        assert c.max_notional is not None
        orders.append((p.symbol, Decimal(p.qty if p.side == "buy" else -p.qty), c.max_notional))
        if p.side == "buy" or p.opens_short:
            need += c.max_notional
    worst = worst_gross(held, orders, closes)
    if worst > equity * Decimal(repr(max_gross)):
        raise RunError(
            f"worst-case gross after the open ${worst:,.2f} is over {max_gross:.0%} of "
            f"${equity:,.2f}"
        )
    if need > buying_power:
        raise RunError(f"orders need ${need:,.2f} of buying power, the account has "
                       f"${buying_power:,.2f}")  # fmt: skip


def _intent_data(
    run_id: str, trade_session: date, p: Planned, c: Checked, cid: str
) -> dict[str, object]:
    return {
        "run_id": run_id,
        "trade_session": trade_session.isoformat(),
        "client_order_id": cid,
        "symbol": p.symbol,
        "side": p.side,
        "qty": p.qty,
        "position": p.position,
        "target": p.target,
        "reference_price": str(p.reference_price),
        "time_in_force": TIME_IN_FORCE,
        "risk": {
            "approved": c.approved,
            "reason": c.reason,
            "limit_price": None if c.limit_price is None else str(c.limit_price),
            "max_notional": None if c.max_notional is None else str(c.max_notional),
        },
    }


def check_all(gate: RiskGate, planned: Iterable[Planned], now: datetime) -> list[Checked]:
    """Every planned order through Fulcrum, in order."""
    return [
        gate.check(
            OrderRequest(p.symbol, p.side, p.qty, p.reference_price, position=p.position),
            now,
        )
        for p in planned
    ]


def record_intents(
    journal: Journal,
    run_id: str,
    trade_session: date,
    planned: list[Planned],
    checked: list[Checked],
    now: Callable[[], datetime],
    closes: Mapping[str, Decimal] | None = None,
) -> None:
    """Every intent, then the marker that closes the batch. Nothing is sent before the
    marker, so a run that dies part way through leaves a void batch, not a partial one.
    The marker keeps the closes the batch was planned at, for every symbol held or
    ordered, so a retry can value the whole book again."""
    for p, c in zip(planned, checked, strict=True):
        cid = client_order_id(trade_session, p.symbol, p.side)
        journal.append("intent", now(), **_intent_data(run_id, trade_session, p, c, cid))
    journal.append(
        "intents_recorded",
        now(),
        run_id=run_id,
        trade_session=trade_session.isoformat(),
        count=len(planned),
        approved=sum(c.approved for c in checked),
        closes={s: str(p) for s, p in sorted((closes or {}).items())},
    )


@dataclass(frozen=True)
class Recheck:
    """For a retry: the gate and the account as they are now, and symbols not to trade."""

    gate: RiskGate
    positions: Mapping[str, Decimal]
    no_trade: Mapping[str, str]
    buying_power: Decimal | None = None


def send_batch(
    journal: Journal,
    broker: Broker,
    run_id: str,
    trade_session: date,
    now: Callable[[], datetime],
    deadline: datetime,
    recheck: Recheck | None = None,
    dry_run: bool = False,
) -> int:
    """Send every approved intent of the session's batch that the broker does not have.
    Returns how many were sent now (with ``dry_run``, how many would be, writing and
    sending nothing). Raises :class:`RunError` at the first failure."""
    day = trade_session.isoformat()
    intents = [i for i in journal.intents(trade_session) if i["risk"]["approved"]]
    recorded = {e["client_order_id"] for e in journal.events() if e.kind == "submitted"}

    # Look every intent up before sending anything; any mismatch stops the whole batch.
    existing: dict[str, BrokerOrder] = {}
    for intent in intents:
        order = broker.order_by_client_id(intent["client_order_id"])
        if order is not None:
            mismatch = order_mismatch(order, intent)
            if mismatch:
                raise RunError(mismatch)
            existing[intent["client_order_id"]] = order
    # Before the open nothing should have ended: a cancelled, refused or expired order
    # means the batch was stopped (perhaps by a run that died before journalling it).
    ended = sorted(f"{c} is {o.status}" for c, o in existing.items()
                   if not o.is_open and o.status != "filled")  # fmt: skip
    if ended:
        raise RunError(f"orders of this batch already ended at the broker ({'; '.join(ended)}): "
                       "look before trading")  # fmt: skip

    to_send: list[Event] = []
    for intent in intents:
        cid = intent["client_order_id"]
        if cid in existing:
            if cid not in recorded and not dry_run:
                _submitted(journal, now, run_id, existing[cid])
            continue
        if recheck is not None:
            reason = _recheck(recheck, intent, existing, now())
            if reason is not None:
                if not dry_run:
                    journal.append("skipped", now(), run_id=run_id, trade_session=day,
                                   symbol=intent["symbol"], client_order_id=cid,
                                   reason=f"on retry: {reason}")  # fmt: skip
                continue
        to_send.append(intent)

    if recheck is not None and recheck.buying_power is not None:
        need = sum(
            (Decimal(i["risk"]["max_notional"]) for i in to_send
             if i["side"] == "buy" or recheck.positions.get(i["symbol"], Decimal(0)) < i["qty"]),
            Decimal(0),
        )  # fmt: skip
        if need > recheck.buying_power:
            raise RunError(f"the rest of the batch needs ${need:,.2f} of buying power, the "
                           f"account has ${recheck.buying_power:,.2f}")  # fmt: skip
    if dry_run:
        return len(to_send)

    sent = 0
    accepted: list[BrokerOrder] = list(existing.values())
    for intent in to_send:
        cid = intent["client_order_id"]
        if now() >= deadline:
            raise RunError(f"{cid}: the order window closed before it was sent")
        new = NewOrder(cid, intent["symbol"], intent["side"], intent["qty"],
                       Decimal(intent["risk"]["limit_price"]),
                       intent_time_in_force(intent))  # fmt: skip
        try:
            placed = broker.submit(new)
            sent += 1
        except DuplicateOrderError:
            found = broker.order_by_client_id(cid)
            if found is None:
                raise RunError(f"{cid}: refused as a duplicate but not found") from None
            placed = found
        except OrderRefused as e:
            journal.append("submit_failed", now(), run_id=run_id, client_order_id=cid,
                           error=str(e))  # fmt: skip
            errors = _cancel(journal, broker, run_id, trade_session, accepted, now, cid)
            if errors:
                failed = "; ".join(errors)
                raise RunError(f"{cid} was refused ({e}), and cancelling the session's orders "
                               f"failed for {failed}: look before trading") from e  # fmt: skip
            raise RunError(f"{cid} was refused, so the session's orders were cancelled: "
                           f"{e}") from e  # fmt: skip
        except BrokerError as e:
            journal.append("submit_failed", now(), run_id=run_id, client_order_id=cid,
                           error=str(e))  # fmt: skip
            raise RunError(f"{cid}: {e}") from e
        mismatch = order_mismatch(placed, intent)
        if mismatch:
            raise RunError(mismatch)
        accepted.append(placed)
        _submitted(journal, now, run_id, placed)
    return sent


def _recheck(
    recheck: Recheck, intent: Event, existing: Mapping[str, BrokerOrder], at: datetime
) -> str | None:
    symbol = intent["symbol"]
    if symbol in recheck.no_trade:
        return recheck.no_trade[symbol]
    pending = [o for o in existing.values() if o.symbol == symbol and o.is_open]
    request = OrderRequest(
        symbol,
        intent["side"],
        intent["qty"],
        Decimal(intent["reference_price"]),
        position=int(recheck.positions.get(symbol, Decimal(0))),
        open_buy=int(sum(o.qty - o.filled_qty for o in pending if o.side == "buy")),
        open_sell=int(sum(o.qty - o.filled_qty for o in pending if o.side == "sell")),
    )
    c = recheck.gate.check(request, at)
    if not c.approved:
        return f"risk {c.reason}"
    if c.limit_price != Decimal(intent["risk"]["limit_price"]):
        return f"limit now {c.limit_price}, journalled {intent['risk']['limit_price']}"
    return None


def _submitted(
    journal: Journal, now: Callable[[], datetime], run_id: str, order: BrokerOrder
) -> None:
    journal.append(
        "submitted",
        now(),
        run_id=run_id,
        client_order_id=order.client_order_id,
        broker_order_id=order.id,
        status=order.status,
    )


def _cancel(
    journal: Journal,
    broker: Broker,
    run_id: str,
    trade_session: date,
    accepted: list[BrokerOrder],
    now: Callable[[], datetime],
    refused: str,
) -> list[str]:
    """Cancel the batch's accepted orders; returns the cancels that failed. The batch is
    only confirmed cancelled by :func:`finish_cancel`, which checks every order at the
    broker."""
    # Recorded before the first cancel, so a run that dies part way still leaves the
    # batch marked as cancelled and a retry sends nothing.
    journal.append("cancelling", now(), run_id=run_id, trade_session=trade_session.isoformat(),
                   refused=refused)  # fmt: skip
    cancelled: list[str] = []
    errors: list[str] = []
    for o in accepted:
        try:
            broker.cancel(o.id)
            cancelled.append(o.client_order_id)
        except BrokerError as e:
            errors.append(f"{o.client_order_id}: {e}")
    journal.append(
        "cancelled",
        now(),
        run_id=run_id,
        trade_session=trade_session.isoformat(),
        refused=refused,
        cancelled=cancelled,
        errors=errors,
    )
    return errors


def finish_cancel(
    journal: Journal,
    broker: Broker,
    run_id: str,
    trade_session: date,
    now: Callable[[], datetime],
) -> list[str]:
    """For a batch cancelled after a refusal: cancel any of its orders still open at the
    broker and confirm that none is. Raises :class:`RunError` while any is open. Returns
    the orders that filled before they were cancelled (reconciliation explains them)."""
    still: list[str] = []
    filled: list[str] = []
    for intent in journal.intents(trade_session):
        cid = intent["client_order_id"]
        order = broker.order_by_client_id(cid)
        if order is not None and order.is_open:
            try:
                broker.cancel(order.id)
            except BrokerError as e:
                raise RunError(
                    f"{cid}: cancelling it failed again ({e}): look before trading"
                ) from e
            order = broker.order_by_client_id(cid)
            if order is not None and order.is_open:
                still.append(f"{cid} is {order.status}")
        if order is not None and order.filled_qty:
            filled.append(cid)
    if still:
        raise RunError(f"orders of the cancelled batch are still open ({'; '.join(still[:5])}): "
                       "rerun once they have ended")  # fmt: skip
    journal.append("cancel_confirmed", now(), run_id=run_id,
                   trade_session=trade_session.isoformat(), filled=filled)  # fmt: skip
    return filled


def intent_time_in_force(intent: Event) -> str:
    """The time in force an intent was sent with: as journalled, or ``opg`` for intents
    journalled before it was recorded."""
    return str(intent.get("time_in_force", "opg"))


def order_mismatch(order: BrokerOrder, intent: Event) -> str | None:
    """How the broker's order differs from the journalled intent, if it does."""
    want = (
        intent["symbol"],
        intent["side"],
        Decimal(intent["qty"]),
        Decimal(intent["risk"]["limit_price"]),
        intent_time_in_force(intent),
        "limit",
        False,
    )
    have = (order.symbol, order.side, order.qty, order.limit_price, order.time_in_force,
            order.type, order.extended_hours)  # fmt: skip
    if have == want:
        return None
    return (
        f"{intent['client_order_id']}: the broker's order {have} is not the journalled "
        f"intent {want}"
    )
