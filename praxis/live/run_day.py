"""The daily live job, run after the close against the Alpaca **paper** account.

One run, for the session that has just closed (the *decision session*) and the session
the orders trade in from its open (the *trade session*). One run at a time: a lock
next to the journal refuses a second.

1. Refuse to start while an earlier run is unresolved (it failed or never finished) and
   nobody has acknowledged it. A failure stops trading until a person looks. The one
   exception is a retry for the same trade session, which completes the failed run.
2. Reconcile every earlier session with a position baseline. Any unexplained difference
   fails the run before anything is sent, and the session stays open.
3. Check the account is active. If the journal already has a complete intent batch for
   the trade session, this is a retry: send only the approved intents the broker does
   not have, each checked by Fulcrum again against the account as it is now.
4. Otherwise refuse if any order is still open, record every position as the next
   baseline, and compute targets: on a rebalance session from the strategy at the
   decision close, sized in whole shares from the equity at that close; between
   rebalances, the last rebalance's target shares for a few sessions, so unfilled orders
   and the second leg of a flip are completed. Diff against positions, skip what cannot
   be traded (a split at the open, a short the broker will not lend), run every order
   through Fulcrum, check the worst-case book and buying power, journal the batch, push
   the journal, then send the approved orders as day limit orders at the checked
   protection price, checking the order window before each send.

A dry run does steps 3-4 up to and including the risk checks, prints the orders and writes
and sends nothing. Orders are sent between 19:00 New York time and 09:28 on the trade
session, so they are in before its open (the window Alpaca takes opening-auction orders
in, kept for day orders); a real run outside that window is refused, and no order is sent
within a minute of its close.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from praxis import calendar, chain
from praxis.live.broker import FINAL_STATUSES, Broker, Position
from praxis.live.journal import Event, Journal, JournalError
from praxis.live.orders import (
    Planned,
    Recheck,
    RunError,
    Skip,
    check_all,
    check_gross,
    check_worst_case,
    finish_cancel,
    plan,
    record_intents,
    send_batch,
    short_blockers,
    target_shares,
    worst_gross,
)
from praxis.live.reconcile import reconcile
from praxis.risk import Checked, Limits, RiskGate
from praxis.timeutil import require_utc, utc_now

OPG_OPENS = time(19, 0)  # New York time, the evening of the decision session
OPG_CLOSES = time(9, 28)  # New York time, the morning of the trade session
SEND_MARGIN = timedelta(minutes=1)  # no order is sent this close to the window's end
LAST_SEND = time(9, 27)  # OPG_CLOSES less SEND_MARGIN
RUN_ID = re.compile(r"\d{8}-[0-9a-f]{8}")


@dataclass(frozen=True)
class Targets:
    weights: Mapping[str, float]  # signed fractions of equity; absent means flat
    closes: Mapping[str, Decimal]  # decision-session closes, for sizing and risk
    equity: Decimal  # cash plus positions at those closes
    rebalance: bool = True  # False: no new targets this session


class TargetSource(Protocol):
    def targets(
        self,
        decision_session: date,
        positions: Mapping[str, Decimal],
        cash: Decimal,
        first_build: bool = False,
    ) -> Targets:
        """``first_build``: the journal holds no targets yet, so build the book now
        instead of waiting for the next scheduled rebalance."""
        ...


@dataclass(frozen=True)
class LiveConfig:
    """Risk limits as fractions of account equity, turned into dollar limits each run."""

    max_order_fraction: float = 0.04
    max_position_fraction: float = 0.03
    max_order_shares: int = 10_000
    price_band: Decimal = Decimal("0.05")
    max_gross: float = 1.05  # the targets
    max_worst_gross: float = 1.6  # any mix of orders filling and missing
    max_loss_fraction: float = 0.05
    carry_sessions: int = 5  # sessions a rebalance's targets are worked towards

    def limits(self, equity: Decimal) -> Limits:
        def frac(f: float) -> Decimal:
            return (equity * Decimal(repr(f))).quantize(Decimal("0.01"))

        return Limits(
            max_order_notional=frac(self.max_order_fraction),
            max_position_value=frac(self.max_position_fraction),
            max_order_shares=self.max_order_shares,
            price_band=self.price_band,
            max_loss=frac(self.max_loss_fraction),
        )


@dataclass
class Outcome:
    run_id: str
    decision_session: date
    trade_session: date
    planned: list[Planned]
    checked: list[Checked]
    sent: int
    retry: bool


def nothing_to_do(journal: Journal, trade: date, acknowledge: str | None) -> bool:
    """A live run for ``trade`` has nothing left to do: a run finished its batch, every
    approved order reached the broker, no failed run waits, and no person is clearing
    one."""
    return (
        acknowledge is None
        and journal.unresolved_failure() is None
        and journal.session_finished(trade)
    )


def sessions_for(now: datetime) -> tuple[date, date]:
    """The last session that has closed by ``now``, and the session after it."""
    now = require_utc(now)
    d = calendar.session_on_or_before(now.astimezone(calendar.NEW_YORK).date())
    if calendar.session_close(d) > now:
        d = calendar.previous_session(d)
    return d, calendar.next_session(d)


def window(decision: date, trade: date) -> tuple[datetime, datetime]:
    return (
        datetime.combine(decision, OPG_OPENS, calendar.NEW_YORK),
        datetime.combine(trade, OPG_CLOSES, calendar.NEW_YORK),
    )


def in_order_window(now: datetime, decision: date, trade: date) -> bool:
    """Between the decision session's 19:00 and the trade session's 09:27 New York, and
    at a time of day Alpaca takes opening-auction orders (19:00 to 09:28): a Sunday
    afternoon between a Friday and a Monday is outside."""
    opens, closes = window(decision, trade)
    if not opens <= now < closes - SEND_MARGIN:
        return False
    t = now.astimezone(calendar.NEW_YORK).time()
    return t >= OPG_OPENS or t < LAST_SEND


def run(
    *,
    broker: Broker,
    journal: Journal,
    source: TargetSource,
    no_trade: Callable[[date, list[str]], Mapping[str, str]],
    config: LiveConfig = LiveConfig(),
    clock: Callable[[], datetime] = utc_now,
    dry_run: bool = False,
    kill_switch: bool = False,
    acknowledge: str | None = None,
    persist: Callable[[], None] | None = None,
    log: Callable[[str], None] = print,
) -> Outcome:
    """One day's run. A real run (not ``dry_run``) must be given ``persist``, which saves
    the journal where every runner sees it (the workflow pushes it to main) after the
    batch is recorded and before anything is sent: a second runner then finds the batch
    and retries it instead of planning another."""
    if not dry_run and persist is None:
        raise RunError("a real run needs persist: the journal must be saved before sending")
    if persist is None:
        persist = lambda: None  # noqa: E731
    if dry_run:
        return _start(broker, journal, source, no_trade, config, clock, True, kill_switch,
                      acknowledge, persist, log)  # fmt: skip
    lock = journal.path.with_name(journal.path.name + ".run")
    try:
        with chain.locked(lock, timeout=0.5, error=RunError):
            return _start(broker, journal, source, no_trade, config, clock, False,
                          kill_switch, acknowledge, persist, log)  # fmt: skip
    except JournalError as e:
        raise RunError(str(e)) from e


def _start(
    broker: Broker,
    journal: Journal,
    source: TargetSource,
    no_trade: Callable[[date, list[str]], Mapping[str, str]],
    config: LiveConfig,
    clock: Callable[[], datetime],
    dry_run: bool,
    kill_switch: bool,
    acknowledge: str | None,
    persist: Callable[[], None],
    log: Callable[[str], None],
) -> Outcome:
    now = clock()
    decision, trade = sessions_for(now)
    run_id = f"{trade:%Y%m%d}-{uuid.uuid4().hex[:8]}"
    if not dry_run and nothing_to_do(journal, trade, acknowledge):
        # The workflow has backup schedule times in case one is dropped: once a run has
        # finished this session's batch, a later run that night stops here, before the
        # order window check, writing and sending nothing.
        log(f"a run already finished the batch for {trade}: nothing to do")
        return Outcome(run_id, decision, trade, [], [], 0, True)
    if not dry_run and not in_order_window(now, decision, trade):
        raise RunError(
            f"{now:%Y-%m-%d %H:%M} UTC is outside the order window for "
            f"{trade} (19:00 New York on {decision} to 09:27 on {trade})"
        )
    if acknowledge is not None and not RUN_ID.fullmatch(acknowledge):
        raise RunError(f"{acknowledge!r} is not a run id")

    retry = journal.batch_recorded(trade)
    failed = journal.unresolved_failure()
    if failed is not None and not dry_run:
        same_session = failed["trade_session"] == trade.isoformat()
        if acknowledge == failed["run_id"]:
            journal.append("acknowledged", clock(), run_id=failed["run_id"], by_run=run_id)
        elif not (retry and same_session) or journal.batch_cancelled(trade):
            raise RunError(
                f"run {failed['run_id']} for {failed['trade_session']} did not finish; "
                f"look at the journal, then rerun with --acknowledge {failed['run_id']}"
            )

    if not dry_run:
        # A day order ends at 16:00 New York time, but the broker can report its final
        # status late. An earlier session's order of ours still open stops the run here, before
        # anything is journalled, so no failure is recorded and a backup run that night
        # checks again; reconciliation would otherwise fail the run and block trading.
        late = [
            o
            for o in broker.orders(status="open")
            if o.status not in FINAL_STATUSES
            and o.client_order_id.startswith("px-")
            and not o.client_order_id.startswith(f"px-{trade:%Y%m%d}-")
        ]
        if late:
            ids = ", ".join(f"{o.client_order_id} ({o.status})" for o in late[:5])
            raise RunError(
                f"{len(late)} orders of an earlier session are still open at the broker "
                f"({ids}): nothing is journalled; a later run will check again"
            )
        journal.append(
            "run_started",
            clock(),
            run_id=run_id,
            decision_session=decision.isoformat(),
            trade_session=trade.isoformat(),
            retry=retry,
            kill_switch=kill_switch,
        )
    try:
        outcome = _run(
            broker, journal, source, no_trade, config, clock, dry_run, kill_switch, persist,
            log, run_id, decision, trade, retry,
        )  # fmt: skip
    except Exception as e:
        if not dry_run:
            journal.append("run_failed", clock(), run_id=run_id, error=f"{type(e).__name__}: {e}")
        raise
    if not dry_run:
        journal.append(
            "run_finished",
            clock(),
            run_id=run_id,
            planned=len(outcome.planned),
            approved=sum(c.approved for c in outcome.checked),
            sent=outcome.sent,
        )
        if failed is not None and failed["run_id"] != acknowledge:
            # The same session's failed run, now completed by this retry.
            journal.append("acknowledged", clock(), run_id=failed["run_id"], by_run=run_id)
    return outcome


def _run(
    broker: Broker,
    journal: Journal,
    source: TargetSource,
    no_trade: Callable[[date, list[str]], Mapping[str, str]],
    config: LiveConfig,
    clock: Callable[[], datetime],
    dry_run: bool,
    kill_switch: bool,
    persist: Callable[[], None],
    log: Callable[[str], None],
    run_id: str,
    decision: date,
    trade: date,
    retry: bool,
) -> Outcome:
    deadline = window(decision, trade)[1] - SEND_MARGIN
    if not dry_run:
        done = journal.reconciled_sessions()
        for day in journal.snapshot_sessions():
            if day not in done and date.fromisoformat(day) <= decision:
                rec = reconcile(journal, broker, date.fromisoformat(day), run_id, clock)
                log(f"reconciled {day}: {len(rec.filled)} symbols filled")
                if not rec.clean:
                    raise RunError(f"unexplained differences for {day}: {rec.unexplained}")

    account = broker.account()
    if account.status != "ACTIVE" or account.trading_blocked:
        raise RunError(f"account is {account.status}, trading blocked: {account.trading_blocked}")
    if account.last_equity is not None and account.last_equity > 0:
        loss = account.last_equity - account.equity
        if loss > account.last_equity * Decimal(repr(config.max_loss_fraction)):
            raise RunError(
                f"the account lost ${loss:,.2f} since the last close, over the "
                f"{config.max_loss_fraction:.0%} limit: look before trading"
            )

    if retry:
        if journal.batch_cancelled(trade):
            if not dry_run:
                filled = finish_cancel(journal, broker, run_id, trade, clock)
                if filled:
                    log(f"filled before they were cancelled: {', '.join(filled)}")
            log(f"the batch for {trade} was cancelled after a refusal: nothing to send")
            return Outcome(run_id, decision, trade, [], [], 0, True)
        log(f"retry for {trade}: sending approved intents the broker does not have")
        positions = broker.positions()
        held = _retry_preflight(journal, broker, trade, positions)
        intents = [i for i in journal.intents(trade) if i["risk"]["approved"]]
        pending = [
            Planned(i["symbol"], i["side"], int(i["qty"]), Decimal(i["reference_price"]),
                    int(held.get(i["symbol"], Decimal(0))), int(i["target"]))
            for i in intents
        ]  # fmt: skip
        if any(p.opens_short for p in pending) and not account.shorting_enabled:
            raise RunError("the account cannot sell short: enable shorting or cancel the batch")
        _retry_gross(journal, trade, held, intents, account.equity, config.max_worst_gross)
        symbols = sorted({i["symbol"] for i in journal.intents(trade)})
        recheck = Recheck(
            RiskGate(config.limits(account.equity), kill_switch=kill_switch),
            held,
            {**no_trade(trade, symbols), **short_blockers(broker, pending)},
            account.buying_power,
        )
        if dry_run:
            n = send_batch(journal, broker, run_id, trade, clock, deadline, recheck, dry_run=True)
            log(f"retry for {trade}: {n} intents would be sent")
            return Outcome(run_id, decision, trade, [], [], 0, True)
        persist()
        sent = send_batch(journal, broker, run_id, trade, clock, deadline, recheck)
        return Outcome(run_id, decision, trade, [], [], sent, True)

    open_orders = [o for o in broker.orders(status="open") if o.status not in FINAL_STATUSES]
    if open_orders:
        ids = ", ".join(o.client_order_id for o in open_orders[:5])
        raise RunError(f"{len(open_orders)} orders are still open ({ids}); nothing is sent")

    positions = broker.positions()
    if not dry_run:
        journal.append(
            "positions",
            clock(),
            run_id=run_id,
            decision_session=decision.isoformat(),
            trade_session=trade.isoformat(),
            positions={p.symbol: str(p.qty) for p in positions},
        )
    # The first run with no targets in the journal builds the book at once; after that
    # the strategy's schedule decides (monthly, with top-ups for carry_sessions).
    first_build = journal.latest_targets() is None
    if first_build and any(p.qty for p in positions):
        # No targets but holdings: most likely the wrong journal, or a journal that lost
        # events. Building a new book on top of unknown holdings is not safe.
        holding = sorted(p.symbol for p in positions if p.qty)
        raise RunError(
            f"the account holds {len(holding)} positions ({', '.join(holding[:5])}) but the "
            "journal has no targets: check that this is the account's journal"
        )
    targets = source.targets(
        decision, {p.symbol: p.qty for p in positions}, account.cash, first_build=first_build
    )
    shares = _target_shares(
        journal, targets, config, decision, run_id, dry_run, clock, log, first_build
    )
    if shares is None:
        return Outcome(run_id, decision, trade, [], [], 0, False)
    if not targets.rebalance:
        shares = _hold_through_actions(journal, shares, positions, trade, no_trade, log)

    symbols = sorted(set(shares) | {p.symbol for p in positions})
    planned, skips = plan(shares, positions, targets.closes, no_trade(trade, symbols))
    if any(p.opens_short for p in planned) and not account.shorting_enabled:
        raise RunError("the account cannot sell short: enable shorting or change the targets")
    blocked = short_blockers(broker, planned)
    skips += [Skip(p.symbol, blocked[p.symbol]) for p in planned if p.symbol in blocked]
    planned = [p for p in planned if p.symbol not in blocked]

    gate = RiskGate(config.limits(account.equity), kill_switch=kill_switch)
    checked = check_all(gate, planned, clock())
    check_worst_case(positions, planned, checked, targets.closes, targets.equity,
                     config.max_worst_gross, account.buying_power)  # fmt: skip
    _show(planned, checked, skips, log)
    if dry_run:
        return Outcome(run_id, decision, trade, planned, checked, 0, False)

    for s in skips:
        journal.append("skipped", clock(), run_id=run_id, trade_session=trade.isoformat(),
                       symbol=s.symbol, reason=s.reason)  # fmt: skip
    valued = {s: targets.closes[s] for s in symbols if s in targets.closes}
    record_intents(journal, run_id, trade, planned, checked, clock, valued)
    persist()
    sent = send_batch(journal, broker, run_id, trade, clock, deadline)
    return Outcome(run_id, decision, trade, planned, checked, sent, False)


def _target_shares(
    journal: Journal,
    targets: Targets,
    config: LiveConfig,
    decision: date,
    run_id: str,
    dry_run: bool,
    clock: Callable[[], datetime],
    log: Callable[[str], None],
    first_build: bool = False,
) -> dict[str, int] | None:
    """New target shares on a rebalance (or the first build); otherwise the last
    rebalance's, while they are at most ``carry_sessions`` old; otherwise None (hold)."""
    if targets.rebalance:
        reason = "first_build" if first_build else "rebalance"
        if first_build:
            log(f"{decision}: no targets in the journal yet, so the book is built now")
        shares = target_shares(targets.weights, targets.equity, targets.closes)
        check_gross(shares, targets.closes, targets.equity, config.max_gross)
        if not dry_run:
            journal.append("targets", clock(), run_id=run_id, reason=reason,
                           decision_session=decision.isoformat(), shares=shares)  # fmt: skip
        return shares
    last = journal.latest_targets()
    oldest = calendar.sessions_before(decision, config.carry_sessions)
    if last is None or date.fromisoformat(last["decision_session"]) < oldest:
        log(f"{decision} is not a rebalance session: holding")
        return None
    log(f"{decision}: working towards the {last['decision_session']} targets")
    return {s: int(q) for s, q in last["shares"].items()}


def _retry_preflight(
    journal: Journal, broker: Broker, trade: date, positions: list[Position]
) -> dict[str, Decimal]:
    """Before a retry sends anything: the account must be as the batch left it. Nothing
    fills before the open, so the positions must equal the batch's baseline exactly, and
    every open order must belong to the batch. Returns the positions."""
    baseline = journal.baseline(trade)
    if baseline is None:
        raise RunError(f"no position baseline for {trade}: a retry cannot check the account")
    held = {p.symbol: p.qty for p in positions if p.qty}
    base = {s: q for s, q in baseline.items() if q}
    if held != base:
        moved = sorted(s for s in set(held) | set(base) if held.get(s) != base.get(s))
        raise RunError(f"positions changed since the batch was planned ({', '.join(moved[:5])}): "
                       "look before retrying")  # fmt: skip
    fractional = sorted(s for s, q in held.items() if q != q.to_integral_value())
    if fractional:
        raise RunError(f"fractional positions ({', '.join(fractional[:5])}): look before retrying")
    known = {i["client_order_id"] for i in journal.intents(trade)}
    foreign = sorted(o.client_order_id for o in broker.orders(status="open")
                     if o.client_order_id not in known)  # fmt: skip
    if foreign:
        raise RunError(f"open orders outside the batch ({', '.join(foreign[:5])}): "
                       "look before retrying")  # fmt: skip
    return held


def _retry_gross(
    journal: Journal,
    trade: date,
    held: Mapping[str, Decimal],
    intents: list[Event],
    equity: Decimal,
    max_gross: float,
) -> None:
    """A retry values the whole book again, every order of the batch included, against
    the account's equity now: the limit moves with equity, and orders the broker already
    has can fill as well as the ones still to send."""
    marker = journal.batch_marker(trade)
    closes = {s: Decimal(p) for s, p in (marker.get("closes") or {}).items()} if marker else {}
    for i in intents:
        closes.setdefault(i["symbol"], Decimal(i["reference_price"]))
    orders = [
        (i["symbol"], Decimal(i["qty"] if i["side"] == "buy" else -i["qty"]),
         Decimal(i["risk"]["max_notional"]))
        for i in intents
    ]  # fmt: skip
    worst = worst_gross(held, orders, closes)
    if worst > equity * Decimal(repr(max_gross)):
        raise RunError(
            f"on retry the worst-case gross after the open ${worst:,.2f} is over "
            f"{max_gross:.0%} of today's equity ${equity:,.2f}: look before sending the rest"
        )


def _hold_through_actions(
    journal: Journal,
    shares: dict[str, int],
    positions: list[Position],
    trade: date,
    no_trade: Callable[[date, list[str]], Mapping[str, str]],
    log: Callable[[str], None],
) -> dict[str, int]:
    """Carried targets are share counts from an earlier close. A symbol with a split or
    other action at an open since then would be topped up in the wrong units, so it is
    held where it is until the next rebalance."""
    last = journal.latest_targets()
    assert last is not None
    first_trade = calendar.next_session(date.fromisoformat(last["decision_session"]))
    held = {p.symbol: p.qty for p in positions}
    out = dict(shares)
    for session in calendar.sessions(first_trade, trade):
        if session == trade:
            continue  # this session's actions are checked by plan
        for symbol, reason in no_trade(session, sorted(out)).items():
            if symbol in out:
                log(f"  hold {symbol}: {reason} on {session}, after its targets were set")
                out[symbol] = int(held.get(symbol, Decimal(0)))
    return out


def _show(
    planned: list[Planned], checked: list[Checked], skips: list[Skip], log: Callable[[str], None]
) -> None:
    for p, c in zip(planned, checked, strict=True):
        verdict = f"{c.limit_price}" if c.approved else f"REJECTED {c.reason}"
        log(f"  {p.side:4} {p.qty:>6} {p.symbol:6} (now {p.position}, target {p.target}) {verdict}")
    for s in skips:
        log(f"  skip {s.symbol}: {s.reason}")


def accept(journal: Journal, trade_session: date, note: str) -> None:
    """A person explains a session's unexplained differences, so later runs may trade."""
    if not note.strip():
        raise RunError("say what explains the differences")
    day = trade_session.isoformat()
    summaries = [e for e in journal.events()
                 if e.kind == "reconcile_summary" and e["trade_session"] == day]  # fmt: skip
    if not summaries:
        raise RunError(f"{trade_session} has not been reconciled yet: there is nothing to accept")
    last = summaries[-1]
    if not last["unexplained"]:
        raise RunError(f"{trade_session} reconciled with nothing unexplained")
    journal.append("discrepancies_accepted", trade_session=day, summary_seq=last.seq,
                   unexplained=len(last["unexplained"]), note=note.strip())  # fmt: skip


def _shell(command: str) -> Callable[[], None]:
    def persist() -> None:
        done = subprocess.run(command, shell=True, check=False)
        if done.returncode != 0:
            raise RunError(f"saving the journal failed ({command!r} exited {done.returncode})")

    return persist


def main(argv: list[str] | None = None) -> int:
    from praxis.config import alpaca_keys, load_dotenv
    from praxis.live.broker import AlpacaPaperBroker
    from praxis.live.sources import StoreTargets, split_check

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--journal", type=Path, default=Path("journal/live.jsonl"))
    ap.add_argument("--db", type=Path, default=Path("data/praxis.sqlite"))
    ap.add_argument("--acknowledge", default=None, help="run id of a failed run to clear")
    ap.add_argument("--kill-switch", action="store_true", help="reject every order")
    ap.add_argument("--schedule", choices=["daily", "weekly", "monthly"], default="monthly")
    ap.add_argument(
        "--persist-cmd",
        default=None,
        help="shell command that saves the journal somewhere durable; it runs after the "
        "intents are journalled and before the first order is sent, and must succeed",
    )
    ap.add_argument(
        "--accept",
        type=date.fromisoformat,
        metavar="TRADE_SESSION",
        help="accept that session's unexplained differences (with --note)",
    )
    ap.add_argument("--note", default="")
    ap.add_argument(
        "--check-finished",
        action="store_true",
        help="print 'true' if tonight's session needs no live run (read-only), else 'false'",
    )
    args = ap.parse_args(argv)

    if args.check_finished:
        _, trade = sessions_for(utc_now())
        print("true" if nothing_to_do(Journal(args.journal), trade, args.acknowledge) else "false")
        return 0

    if not args.dry_run and not args.accept and not args.persist_cmd:
        print(
            "run failed: a real run must save its journal before sending (--persist-cmd); "
            "run it from the Trade workflow",
            file=sys.stderr,
        )
        return 1

    if args.accept:
        try:
            accept(Journal(args.journal), args.accept, args.note)
        except RunError as e:
            print(f"not accepted: {e}", file=sys.stderr)
            return 1
        print(f"accepted the differences for {args.accept}")
        return 0

    load_dotenv()
    keys = alpaca_keys()
    broker = AlpacaPaperBroker(keys)
    try:
        out = run(
            broker=broker,
            journal=Journal(args.journal),
            source=StoreTargets(args.db, schedule=args.schedule),
            no_trade=split_check(keys),
            dry_run=args.dry_run,
            kill_switch=args.kill_switch,
            acknowledge=args.acknowledge,
            persist=_shell(args.persist_cmd) if args.persist_cmd else lambda: None,
        )
    except RunError as e:
        print(f"run failed: {e}", file=sys.stderr)
        return 1
    approved = sum(c.approved for c in out.checked)
    print(
        f"{'dry run' if args.dry_run else 'run'} {out.run_id}: decision {out.decision_session}, "
        f"trade {out.trade_session}; {len(out.planned)} orders planned, {approved} approved, "
        f"{out.sent} sent"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
