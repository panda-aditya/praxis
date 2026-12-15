"""The live journal: an append-only, hash-chained record of everything the live job does.

One JSON line per event in ``journal/live.jsonl``, committed to the repository after each
run. The chain refuses a journal with any past line edited, removed or reordered, and CI
checks that each push only adds lines. Nothing is ever corrected in place: a correction is
a new event.

Events, in the order a run writes them:

- ``run_started``: a run for one trading session begins.
- ``reconciled`` and ``reconcile_summary``: earlier sessions checked against the broker
  (each order's fills, then every position against the snapshot plus those fills).
- ``positions``: every broker position before anything is planned, the baseline the next
  reconciliation starts from. Written on every run, traded or not.
- ``targets``: on a rebalance, the target shares, which later runs keep working towards.
- ``skipped``: a symbol the run chose not to trade, and why.
- ``intent``: an order the run means to send, with its deterministic ``client_order_id``
  and Fulcrum's risk decision.
- ``intents_recorded``: the batch is complete. Intents without this marker are void:
  nothing is sent until it is written, and the journal is pushed after it, so the record
  survives the machine.
- ``submitted``: the broker accepted it (or, on a retry, already had it).
- ``submit_failed``: sending failed; the next run reconciles with the broker first.
- ``cancelled``: the broker refused part of a batch, so the accepted part was cancelled.
- ``run_finished`` or ``run_failed``.
- ``acknowledged``: a person has looked at a failed run and lets trading resume.
- ``discrepancies_accepted``: a person has explained a session's unexplained differences
  (for example, a split or a takeover the broker applied).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from praxis import chain
from praxis.timeutil import to_iso, utc_now

KINDS = frozenset(
    {
        "run_started",
        "positions",
        "targets",
        "intent",
        "intents_recorded",
        "cancelling",
        "cancelled",
        "cancel_confirmed",
        "discrepancies_accepted",
        "submitted",
        "submit_failed",
        "skipped",
        "run_finished",
        "run_failed",
        "reconciled",
        "reconcile_summary",
        "acknowledged",
    }
)


class JournalError(chain.ChainError):
    pass


@dataclass(frozen=True)
class Event:
    seq: int
    kind: str
    at: str
    data: Mapping[str, Any]

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)


def client_order_id(trade_session: date, symbol: str, side: str) -> str:
    """Deterministic: one order per symbol and side per session, so a resend of the same
    order is refused by the broker as a duplicate."""
    return f"px-{trade_session:%Y%m%d}-{symbol}-{side}"


class Journal:
    def __init__(self, path: Path) -> None:
        self.path = path

    def events(self) -> list[Event]:
        rows = chain.read(self.path, JournalError)
        return [Event(r["seq"], r["kind"], r["at"], r["data"]) for r in rows]

    def append(self, kind: str, now: datetime | None = None, **data: Any) -> Event:
        if kind not in KINDS:
            raise JournalError(f"unknown event kind {kind!r}")
        with chain.locked(self.path, error=JournalError):
            rows = chain.read(self.path, JournalError)
            body = {
                "seq": len(rows) + 1,
                "kind": kind,
                "at": to_iso(now or utc_now()),
                "data": data,
                "prev_hash": rows[-1]["hash"] if rows else chain.GENESIS,
            }
            row = chain.append(self.path, body)
        return Event(row["seq"], row["kind"], row["at"], row["data"])

    # --- queries ----------------------------------------------------------------------

    def intents(self, trade_session: date) -> list[Event]:
        """The trade session's intent batch: the intents of the run that completed it
        with ``intents_recorded``. A batch interrupted before its marker sent nothing and
        does not count."""
        day = trade_session.isoformat()
        events = self.events()
        runs = [e["run_id"] for e in events if e.kind == "intents_recorded"
                and e["trade_session"] == day]  # fmt: skip
        if len(runs) > 1:
            raise JournalError(f"{day} has {len(runs)} complete intent batches")
        if not runs:
            return []
        return [e for e in events if e.kind == "intent" and e["run_id"] == runs[0]]

    def unsent(self, trade_session: date) -> set[str]:
        """Approved intents deliberately never sent: skipped on a retry, or every intent of
        a batch cancelled after a refusal."""
        day = trade_session.isoformat()
        if self.batch_cancelled(trade_session):
            return {i["client_order_id"] for i in self.intents(trade_session)}
        return {
            e["client_order_id"]
            for e in self.events()
            if e.kind == "skipped" and e["trade_session"] == day and "client_order_id" in e.data
        }

    def batch_cancelled(self, trade_session: date) -> bool:
        day = trade_session.isoformat()
        return any(
            e.kind in ("cancelling", "cancelled") and e["trade_session"] == day
            for e in self.events()
        )

    def baseline(self, trade_session: date) -> dict[str, Decimal] | None:
        """Broker positions recorded before the first run for ``trade_session`` planned."""
        day = trade_session.isoformat()
        for e in self.events():
            if e.kind == "positions" and e["trade_session"] == day:
                return {s: Decimal(q) for s, q in e["positions"].items()}
        return None

    def latest_targets(self) -> Event | None:
        """The latest targets whose run went on to record its intent batch. Targets from
        a run that failed before that never reached the broker, so they neither count as
        the book's first build nor are worked towards."""
        events = self.events()
        completed = {e["run_id"] for e in events if e.kind == "intents_recorded"}
        found = [e for e in events if e.kind == "targets" and e["run_id"] in completed]
        return found[-1] if found else None

    def batch_marker(self, trade_session: date) -> Event | None:
        """The ``intents_recorded`` marker that closed the session's batch, if any."""
        day = trade_session.isoformat()
        found = [e for e in self.events()
                 if e.kind == "intents_recorded" and e["trade_session"] == day]  # fmt: skip
        return found[0] if found else None

    def batch_recorded(self, trade_session: date) -> bool:
        """Whether a run completed an intent batch for ``trade_session``, even an empty
        one. A later run for the same session is then a retry, never a second batch."""
        day = trade_session.isoformat()
        return any(
            e.kind == "intents_recorded" and e["trade_session"] == day for e in self.events()
        )

    def session_finished(self, trade_session: date) -> bool:
        """Whether a live run for ``trade_session`` finished and every approved intent of
        its batch reached the broker. Only then has a later run that night nothing left
        to do, and the backup schedule times stop on it. An approved intent skipped or
        never sent (a symbol not yet shortable) or a cancellation not yet confirmed leaves
        the session to the ordinary retry, which checks it again."""
        day = trade_session.isoformat()
        events = self.events()
        started = {
            e["run_id"] for e in events if e.kind == "run_started" and e["trade_session"] == day
        }
        if not any(e.kind == "run_finished" and e["run_id"] in started for e in events):
            return False
        if self.batch_cancelled(trade_session):
            # Cancelled after a refusal: done once a run confirmed every order ended.
            return any(e.kind == "cancel_confirmed" and e["trade_session"] == day for e in events)
        approved = {
            i["client_order_id"]
            for i in self.intents(trade_session)
            if i.data.get("risk", {}).get("approved")
        }
        submitted = {
            e["client_order_id"]
            for e in events
            if e.kind == "submitted" and "client_order_id" in e.data
        }
        return approved <= submitted

    def unresolved_failure(self) -> Event | None:
        """The latest run that started but never finished, unless a person has
        acknowledged it. Such a run blocks trading until acknowledged."""
        events = self.events()
        ended = {
            e["run_id"]
            for e in events
            if e.kind in ("run_finished", "acknowledged") and "run_id" in e.data
        }
        open_runs = [e for e in events if e.kind == "run_started" and e["run_id"] not in ended]
        return open_runs[-1] if open_runs else None

    def reconciled_sessions(self) -> set[str]:
        """Sessions reconciled with no unexplained difference, or whose differences a
        person has accepted. A failed reconciliation stays open."""
        out: set[str] = set()
        for e in self.events():
            if (
                e.kind == "reconcile_summary" and not e["unexplained"]
            ) or e.kind == "discrepancies_accepted":
                out.add(e["trade_session"])
        return out

    def snapshot_sessions(self) -> list[str]:
        """Sessions a run recorded a position baseline for, oldest first: each is
        reconciled after its open."""
        return sorted({e["trade_session"] for e in self.events() if e.kind == "positions"})
