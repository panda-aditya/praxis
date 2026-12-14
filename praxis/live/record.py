"""The live paper-trading record, as data for the site.

Built from the append-only journal and the account's daily equity at the broker. The
record starts at the first session any order was sent for and is never reset: a day
the job did not run, or a session with unexplained differences, stays in it.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from praxis import calendar
from praxis.live.journal import Event


def first_session(events: Sequence[Event]) -> date | None:
    """The first trade session an order was sent for."""
    sent = {e["client_order_id"] for e in events if e.kind == "submitted"}
    days = [
        date.fromisoformat(e["trade_session"])
        for e in events
        if e.kind == "intent" and e["client_order_id"] in sent
    ]
    return min(days) if days else None


def live_record(
    events: Sequence[Event],
    equity: Iterable[tuple[date, Decimal]],
    changes: list[Any],
    through: date | None = None,
) -> dict[str, Any]:
    """``through`` is the latest session whose close has passed: every session from the
    base to it should have an equity point, and any that does not is listed as missing,
    so a short answer from the broker cannot silently end or rebase the record."""
    start = first_session(events)
    points = sorted(equity)
    if start is not None:
        # The close before the first session is the record's base.
        before = [p for p in points if p[0] < start]
        points = before[-1:] + [p for p in points if p[0] >= start]
    sessions: dict[str, dict[str, Any]] = {}

    def session(day: str) -> dict[str, Any]:
        return sessions.setdefault(
            day,
            {"trade_session": day, "orders": 0, "approved": 0, "sent": 0, "skipped": 0,
             "filled_symbols": 0, "reconciled": False, "accepted": False, "unexplained": 0},
        )  # fmt: skip

    batch_of = {}
    for e in events:
        if e.kind == "intents_recorded":
            s = session(e["trade_session"])
            s["orders"] = e["count"]
            s["approved"] = e["approved"]
            batch_of[e["run_id"]] = e["trade_session"]
    intent_day = {e["client_order_id"]: e["trade_session"] for e in events if e.kind == "intent"}
    for e in events:
        if e.kind == "submitted" and e["client_order_id"] in intent_day:
            session(intent_day[e["client_order_id"]])["sent"] += 1
        elif e.kind == "skipped":
            session(e["trade_session"])["skipped"] += 1
        elif e.kind == "reconcile_summary":
            s = session(e["trade_session"])
            s["reconciled"] = not e["unexplained"]
            s["unexplained"] = len(e["unexplained"])
            s["filled_symbols"] = sum(1 for q in e["filled"].values() if Decimal(q) != 0)
        elif e.kind == "discrepancies_accepted":
            # Explained by a person, which is not the same as reconciling clean.
            session(e["trade_session"])["accepted"] = True
    base = points[0][1] if points else None
    missing: list[str] = []
    if points and through is not None and through > points[0][0]:
        have = {d for d, _ in points}
        missing = [
            d.isoformat()
            for d in calendar.sessions(calendar.next_session(points[0][0]), through)
            if d not in have
        ]
    return {
        "start": None if start is None else start.isoformat(),
        "as_of": points[-1][0].isoformat() if points else None,
        "base_equity": None if base is None else float(base),
        "equity": [{"session": d.isoformat(), "equity": float(q)} for d, q in points],
        "return": None if base is None else float(points[-1][1] / base - 1),
        "sessions": sorted(sessions.values(), key=lambda s: s["trade_session"]),
        "changes": changes,
        "missing_equity": missing,
        "paper": True,
    }
