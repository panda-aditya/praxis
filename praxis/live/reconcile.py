"""Next-day reconciliation: what the broker says happened against what the journal says
was sent.

Each run records every broker position (the ``positions`` baseline) before it plans. The
next run, after that trade session's opening auction, checks the whole account: every
position must equal its baseline plus the signed fills of the session's approved orders.
Each order must also match its intent in full, be finished (filled, expired, cancelled),
fill no more than its quantity and at a price inside its limit. Any difference, any
approved intent the broker never received, or any order with the session's id prefix that
the journal does not know is unexplained, and the run stops. The session stays open until
a later reconciliation is clean or a person accepts the differences with a note (for
example, a split or a takeover the broker applied).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from praxis import calendar
from praxis.live.broker import Broker
from praxis.live.journal import Journal
from praxis.live.orders import RunError, order_mismatch

# How an opening-auction order may end: filled, or not (in full or in part) and then
# cancelled or expired by the broker. Anything else (rejected, replaced, ...) is a
# difference for a person to look at.
SETTLED = frozenset({"filled", "canceled", "expired", "done_for_day"})


@dataclass
class Reconciliation:
    trade_session: date
    filled: dict[str, Decimal] = field(default_factory=dict)  # signed shares, by symbol
    unexplained: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.unexplained


def reconcile(
    journal: Journal,
    broker: Broker,
    trade_session: date,
    run_id: str,
    now: Callable[[], datetime],
) -> Reconciliation:
    rec = Reconciliation(trade_session)
    baseline = journal.baseline(trade_session)
    if baseline is None:
        raise RunError(f"no position baseline for {trade_session}")
    intents = [i for i in journal.intents(trade_session) if i["risk"]["approved"]]
    unsent = journal.unsent(trade_session)
    expected = dict(baseline)
    for intent in intents:
        cid = intent["client_order_id"]
        symbol = intent["symbol"]
        order = broker.order_by_client_id(cid)
        if order is None:
            if cid not in unsent:
                rec.unexplained.append(f"{cid}: approved but the broker has no such order")
            continue
        mismatch = order_mismatch(order, intent)
        if mismatch:
            rec.unexplained.append(mismatch)
        if order.is_open:
            rec.unexplained.append(f"{cid}: still {order.status} after the open")
        elif order.status not in SETTLED and cid not in unsent:
            rec.unexplained.append(f"{cid}: {order.status} at the broker")
        if order.filled_qty > order.qty:
            rec.unexplained.append(f"{cid}: filled {order.filled_qty} of {order.qty}")
        limit = Decimal(intent["risk"]["limit_price"])
        price = order.filled_avg_price
        if order.filled_qty and (
            price is None
            or (order.side == "buy" and price > limit)
            or (order.side == "sell" and price < limit)
        ):
            rec.unexplained.append(f"{cid}: filled at {price}, outside its limit {limit}")
        signed = order.filled_qty if order.side == "buy" else -order.filled_qty
        rec.filled[symbol] = rec.filled.get(symbol, Decimal(0)) + signed
        expected[symbol] = expected.get(symbol, Decimal(0)) + signed
        journal.append(
            "reconciled",
            now(),
            run_id=run_id,
            trade_session=trade_session.isoformat(),
            client_order_id=cid,
            broker_order_id=order.id,
            status=order.status,
            qty=str(order.qty),
            filled_qty=str(order.filled_qty),
            filled_avg_price=None if price is None else str(price),
        )

    held = {p.symbol: p.qty for p in broker.positions()}
    for symbol in sorted(set(expected) | set(held)):
        want = expected.get(symbol, Decimal(0))
        have = held.get(symbol, Decimal(0))
        if have != want:
            hint = " (a split or a takeover?)" if symbol not in rec.filled else ""
            rec.unexplained.append(f"{symbol}: position {have}, expected {want}{hint}")

    # Orders carrying this session's prefix that the journal never intended.
    prefix = f"px-{trade_session:%Y%m%d}-"
    known = {i["client_order_id"] for i in journal.intents(trade_session)}
    since = datetime.combine(trade_session - timedelta(days=7), time(), calendar.NEW_YORK)
    for o in broker.orders(after=since):
        if o.client_order_id.startswith(prefix) and o.client_order_id not in known:
            rec.unexplained.append(f"{o.client_order_id}: at the broker but not journalled")

    journal.append(
        "reconcile_summary",
        now(),
        run_id=run_id,
        trade_session=trade_session.isoformat(),
        orders=len(intents),
        filled={s: str(q) for s, q in sorted(rec.filled.items())},
        unexplained=rec.unexplained,
    )
    return rec
