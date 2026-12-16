"""Prospective shadow books: candidates and the rule for a switch, fixed on 2026-12-15.

Every year of the 2017-2025 backtest has been judged many times, so the next model is
chosen on sessions nobody has seen. Each candidate runs from :data:`START` as a simulated
book through the backtest engine, with the incumbent's costs, capital, constraints and
opening-auction fills, every input read point in time. A nightly job recomputes each book
from the start and appends each new session to ``journal/shadow.jsonl`` (hash-chained,
never edited); a recorded session that later recomputes differently is not rewritten, the
difference is appended.

The code that computes the books is pinned: the first run appends a ``pinned`` row with a
hash of :data:`PINNED_CODE`, and every later run refuses to record under different code
unless a person re-pins it with a stated reason. Each decision is recorded at the first run
after its own close, before the open it trades at; a session's valuation is recorded once
the next session's data is in.

Rule, fixed with the candidates (rules 6 and 7 added on 2026-12-15, before the first
decision). Judged on the sessions :data:`JUDGED_FROM` to :data:`JUDGED_TO`, at the first
run after the last of them is recorded. A challenger qualifies only if:

1. its cumulative net return beats the incumbent book's over the period (paired, on
   identical sessions);
2. its paired monthly return is positive in at least :data:`MIN_MONTHS_AHEAD` of 12;
3. its maximum drawdown is at most :data:`MAX_EXTRA_DRAWDOWN` deeper than the incumbent's;
4. its paired return stays positive under the cost stress (10 bp one-way, 100 bp a year
   borrow);
5. its record has no unresolved recomputation difference;
6. every decision it was due to make from the close before :data:`JUDGED_FROM` to the
   close before :data:`JUDGED_TO` (each month end, and each session its own strategy chose
   to decide at) was recorded, and published to main, at least :data:`PUBLISH_MARGIN`
   before the open it trades at (a decision first written after its outcome began is not
   a prospective decision). Publication is shown by a ``published`` row the push appends
   once it has seen the decision on main; a decision without one, or with a later one,
   counts as late;
7. the code was pinned before the first scheduled decision's close and the first recorded
   decision, and never re-pinned after either.

Rules 5 and 6 are paired: a difference or a late decision in the incumbent's record
disqualifies every challenger, as one in its own does.

If more than one qualifies, the largest paired return is proposed. With three challengers
one can pass by luck, so a person decides any switch. Not allowed: adding, dropping or
changing a candidate after :data:`START`, or ending the test early.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from praxis import calendar, chain
from praxis.backtest.engine import Result
from praxis.backtest.strategy import is_rebalance
from praxis.portfolio.strategy import INCUMBENT, Decision
from praxis.timeutil import to_iso

START = date(2026, 12, 16)  # first decision at the 2026-12-31 close
JUDGED_FROM = date(2027, 1, 4)  # first fills, at that session's open
JUDGED_TO = date(2027, 12, 31)
MIN_MONTHS_AHEAD = 7
MAX_EXTRA_DRAWDOWN = 0.02
# A decision must be on main this long before the open it trades at (rule 6).
PUBLISH_MARGIN = timedelta(minutes=15)


def first_decision_close() -> datetime:
    """The close of the first scheduled decision (the first month end from
    :data:`START`): after it, the pinned code can no longer change without breaking
    rule 7."""
    d = START
    while not is_rebalance(d, calendar.next_session(d), "monthly"):
        d = calendar.next_session(d)
    return calendar.session_close(d)


# Blends as registered by P12a (jobs/p12a.py), unchanged.
CANDIDATES: dict[str, dict[str, float]] = {
    "incumbent": {INCUMBENT: 1.0},
    "risk_factor_stability_alone": {"risk_factor_stability": 1.0},
    "risk_factor_stability_blend": {INCUMBENT: 0.75, "risk_factor_stability": 0.25},
    "fixed_blend": {
        INCUMBENT: 0.5,
        "quality": 0.125,
        "revision": 0.125,
        "drift": 0.125,
        "risk_factor_stability": 0.125,
    },
}
BASELINE = "incumbent"

# The code that computes, records and publishes the books (every module the job's
# subcommands and the workflow's ingestion jobs load, the dependency lock, the push
# script and the workflow), pinned at the first run. Data files (membership, corrections)
# are inputs read point in time, not code, so they are not pinned.
PINNED_CODE = (
    "jobs/check_registry.py",
    "jobs/check_shadow.py",
    "jobs/ingest_auctions.py",
    "jobs/ingest_fundamentals.py",
    "jobs/ingest_prices.py",
    "jobs/shadow.py",
    "praxis/__init__.py",
    "praxis/backtest/__init__.py",
    "praxis/backtest/costs.py",
    "praxis/backtest/data.py",
    "praxis/backtest/engine.py",
    "praxis/backtest/pit.py",
    "praxis/backtest/strategy.py",
    "praxis/calendar.py",
    "praxis/chain.py",
    "praxis/config.py",
    "praxis/evaluation/__init__.py",
    "praxis/evaluation/trials.py",
    "praxis/evaluation/version.py",
    "praxis/fundamentals.py",
    "praxis/ingest/__init__.py",
    "praxis/ingest/alpaca_bars.py",
    "praxis/ingest/corrections.py",
    "praxis/ingest/sec_index.py",
    "praxis/ingest/sec_events.py",
    "praxis/ingest/sec_facts.py",
    "praxis/live/__init__.py",
    "praxis/live/journal.py",
    "praxis/portfolio/__init__.py",
    "praxis/portfolio/optimise.py",
    "praxis/portfolio/risk_model.py",
    "praxis/portfolio/strategy.py",
    "praxis/quarters.py",
    "praxis/research/__init__.py",
    "praxis/research/ic.py",
    "praxis/research/shadow.py",
    "praxis/research/sleeve_inputs.py",
    "praxis/sectors.py",
    "praxis/signals/__init__.py",
    "praxis/signals/factors.py",
    "praxis/signals/sleeves.py",
    "praxis/store/__init__.py",
    "praxis/store/coverage.py",
    "praxis/store/facts.py",
    "praxis/store/prices.py",
    "praxis/store/schema.py",
    "praxis/text/__init__.py",
    "praxis/text/features.py",
    "praxis/text/fetch.py",
    "praxis/text/finbert.py",
    "praxis/text/pipeline.py",
    "praxis/text/sections.py",
    "praxis/text/signals.py",
    "praxis/text/store.py",
    "praxis/timeutil.py",
    "praxis/universe.py",
    ".github/workflows/shadow.yml",
    "jobs/push_shadow.sh",
    "pyproject.toml",
    "uv.lock",
)


def fingerprint(repo: Path) -> str:
    """A hash of :data:`PINNED_CODE` (line endings normalised, so a checkout on any
    platform gives the same hash)."""
    h = hashlib.sha256()
    for rel in PINNED_CODE:
        text = (repo / rel).read_bytes().replace(b"\r\n", b"\n")
        h.update(rel.encode() + b"\0" + hashlib.sha256(text).digest())
    return h.hexdigest()


# --- the record ------------------------------------------------------------------------

KINDS = frozenset(
    {"pinned", "session", "decision", "published", "difference", "resolved", "judged"}
)


class ShadowError(RuntimeError):
    pass


def cents(x: float) -> int:
    return round(x * 100)


def book_days(result: Result, stressed: Result) -> dict[date, dict[str, Any]]:
    """Each session of one book as it is recorded: money in whole cents, the session's
    fills as a hash, a hash of the shares the engine held at its close (after corporate
    actions, ticker changes, fills and delisting exits, so a later change to the positions
    is seen there even when equity is unchanged), and the equity under the cost stress.
    Cents are compared exactly: the engine is deterministic on one platform, so a one-cent
    change is a real change."""
    fills: dict[date, list[tuple[str, str, float, float]]] = {}
    for f in result.fills:
        fills.setdefault(f.session, []).append((f.symbol, f.side, f.quantity, f.price))
    stressed_equity = {d.session: d.equity for d in stressed.days}
    out: dict[date, dict[str, Any]] = {}
    for d in result.days:
        day_fills = sorted(fills.get(d.session, []))
        held = result.closing[d.session]
        positions = sorted((t, round(q, 6)) for t, q in held.items() if round(q, 6))
        out[d.session] = {
            "equity": cents(d.equity),
            "cash": cents(d.cash),
            "long": cents(d.long_value),
            "short": cents(d.short_value),
            "trading_costs": cents(d.trading_costs),
            "borrow_costs": cents(d.borrow_costs),
            "fills": chain.line_hash({"fills": day_fills})[:16],
            "positions": chain.line_hash({"positions": positions})[:16],
            "stressed_equity": cents(stressed_equity[d.session]),
        }
    return out


def decision_weights(decisions: Sequence[Decision]) -> dict[date, dict[str, float]]:
    """Each decision's weights exactly as the engine sizes orders from them (JSON keeps
    a float exactly), so a recomputation that would trade differently always differs."""
    return {d.session: {t: w for t, w in sorted(d.weights.items()) if w} for d in decisions}


class ShadowJournal:
    """``journal/shadow.jsonl``: hash-chained and append-only, like the live journal."""

    def __init__(self, path: Path):
        self.path = path

    def rows(self) -> list[dict[str, Any]]:
        return chain.read(self.path, ShadowError)

    def append(self, events: Sequence[tuple[str, dict[str, Any]]], now: datetime) -> int:
        for kind, _ in events:
            if kind not in KINDS:
                raise ShadowError(f"unknown event kind {kind!r}")
        with chain.locked(self.path, error=ShadowError):
            rows = chain.read(self.path, ShadowError)
            prev = rows[-1]["hash"] if rows else chain.GENESIS
            for i, (kind, data) in enumerate(events, len(rows) + 1):
                body = {"seq": i, "kind": kind, "at": to_iso(now), "data": data, "prev_hash": prev}
                prev = chain.append(self.path, body)["hash"]
        return len(events)


def _value_hash(x: Any) -> str:
    return chain.line_hash({"value": x})[:16]


def record(
    journal: ShadowJournal,
    sessions: Mapping[date, Mapping[str, dict[str, Any]]],
    decisions: Mapping[str, Mapping[date, dict[str, float]]],
    through: date,
    code: str,
    now: datetime,
    decided_through: date | None = None,
) -> tuple[int, int]:
    """Append every session up to ``through`` after the last recorded one, and every
    decision up to ``decided_through`` (default ``through``; a decision can be recorded at
    its own close, before its session's valuation is final), and compare every recorded
    session and decision with its recomputation, both ways: a recorded one that changed or
    vanished, and a new one dated at or before the last recorded one, are differences. A
    recorded value is never rewritten: each distinct difference is appended once, for a
    person to investigate. Returns (sessions appended, differences appended)."""
    rows = journal.rows()
    recorded = {r["data"]["session"]: r["data"]["books"] for r in rows if r["kind"] == "session"}
    made = {
        (r["data"]["book"], r["data"]["session"]): r["data"]["weights"]
        for r in rows
        if r["kind"] == "decision"
    }
    flagged = {
        (r["data"]["book"], r["data"]["session"], r["data"]["what"],
         _value_hash(r["data"]["recomputed"]))
        for r in rows
        if r["kind"] == "difference"
    }  # fmt: skip
    last = max(recorded, default="")
    events: list[tuple[str, dict[str, Any]]] = []

    def differs(book: str, session: str, what: str, was: Any, now_: Any) -> None:
        key = (book, session, what, _value_hash(now_))
        if was != now_ and key not in flagged:
            flagged.add(key)
            events.append(
                ("difference", {"book": book, "session": session, "what": what,
                                "recorded": was, "recomputed": now_})
            )  # fmt: skip

    added = 0
    limit = through.isoformat()
    for d in sorted(sessions):
        day = d.isoformat()
        if day > limit:
            break
        old = day <= last
        if day in recorded:
            for book in sorted(set(recorded[day]) | set(sessions[d])):
                differs(book, day, "session", recorded[day].get(book), sessions[d].get(book))
        elif old:
            for book in sorted(sessions[d]):
                differs(book, day, "session", None, sessions[d][book])
        else:
            events.append(("session", {"session": day, "books": dict(sessions[d]), "code": code}))
            added += 1
    dlimit = max(through, decided_through or through).isoformat()
    for book in sorted(decisions):
        last_made = max((s for b, s in made if b == book), default="")
        for d, weights in sorted(decisions[book].items()):
            day = d.isoformat()
            if day > dlimit:
                break
            if (book, day) in made or day <= max(last, last_made):
                differs(book, day, "decision", made.get((book, day)), weights)
            else:
                events.append(("decision", {"book": book, "session": day, "weights": weights}))
    recomputed = {d.isoformat() for d in sessions}
    for day in sorted(recorded):
        if day not in recomputed and day <= limit:
            for book in sorted(recorded[day]):
                differs(book, day, "session", recorded[day][book], None)
    for book, day in sorted(made):
        if day <= dlimit and date.fromisoformat(day) not in decisions.get(book, {}):
            differs(book, day, "decision", made[(book, day)], None)
    found = sum(kind == "difference" for kind, _ in events)
    if events:
        journal.append(events, now)
    return added, found


def unresolved(
    rows: Sequence[Mapping[str, Any]], through: date | None = None
) -> list[Mapping[str, Any]]:
    """Differences no ``resolved`` row refers to, dated at or before ``through`` if given."""
    done = {r["data"]["difference"] for r in rows if r["kind"] == "resolved"}
    return [
        r
        for r in rows
        if r["kind"] == "difference"
        and r["seq"] not in done
        and (through is None or r["data"]["session"] <= through.isoformat())
    ]


# --- the judgment -----------------------------------------------------------------------


@dataclass(frozen=True)
class Standing:
    """One book over the judged sessions recorded so far."""

    book: str
    cumulative: float
    stressed_cumulative: float
    max_drawdown: float
    monthly: dict[str, float]  # "YYYY-MM" -> return


def _judged_sessions(rows: Sequence[Mapping[str, Any]], until: date) -> tuple[Any, list[Any]]:
    """The books at the close of the session just before :data:`JUDGED_FROM` (None if that
    session is not recorded), and every recorded judged session up to ``until``."""
    days = sorted(
        (r["data"]["session"], r["data"]["books"]) for r in rows if r["kind"] == "session"
    )
    first, last = JUDGED_FROM.isoformat(), min(until, JUDGED_TO).isoformat()
    base = calendar.previous_session(JUDGED_FROM).isoformat()
    before = [b for s, b in days if s == base]
    return (before[0] if before else None), [(s, b) for s, b in days if first <= s <= last]


def standings(rows: Sequence[Mapping[str, Any]], until: date) -> dict[str, Standing]:
    """Each book from the close before :data:`JUDGED_FROM` to the last recorded session
    at or before ``until`` (and :data:`JUDGED_TO`)."""
    base_day, judged = _judged_sessions(rows, until)
    if base_day is None or not judged:
        return {}
    out: dict[str, Standing] = {}
    for book in CANDIDATES:
        base, base_s = base_day[book]["equity"], base_day[book]["stressed_equity"]
        peak, worst, month_start = base, 0.0, base
        monthly: dict[str, float] = {}
        for i, (s, books) in enumerate(judged):
            eq = books[book]["equity"]
            peak = max(peak, eq)
            worst = min(worst, eq / peak - 1)
            if i + 1 == len(judged) or judged[i + 1][0][:7] != s[:7]:
                monthly[s[:7]] = eq / month_start - 1
                month_start = eq
        end = judged[-1][1][book]
        out[book] = Standing(
            book=book,
            cumulative=end["equity"] / base - 1,
            stressed_cumulative=end["stressed_equity"] / base_s - 1,
            max_drawdown=worst,
            monthly=monthly,
        )
    return out


@dataclass(frozen=True)
class Verdict:
    book: str
    paired: float
    months_ahead: int
    extra_drawdown: float
    stressed_paired: float
    unresolved: int
    late_decisions: int  # its own and the incumbent's (rule 6)
    repinned: bool  # rule 7
    qualifies: bool


def deadline(session: str) -> datetime:
    """When a decision at ``session``'s close must be on main: :data:`PUBLISH_MARGIN`
    before the next open."""
    d = date.fromisoformat(session)
    return calendar.session_open(calendar.next_session(d)) - PUBLISH_MARGIN


def acknowledgements(
    rows: Sequence[Mapping[str, Any]], published: int
) -> list[tuple[str, dict[str, Any]]]:
    """``published`` rows for the decisions among the first ``published`` rows (those now
    on main) that have none yet. The push appends them once it has seen its decisions on
    main, so each row's time is no earlier than the decision's publication."""
    acked = {r["data"]["decision"] for r in rows if r["kind"] == "published"}
    return [
        ("published", {"book": r["data"]["book"], "session": r["data"]["session"],
                       "decision": r["seq"]})
        for r in rows[:published]
        if r["kind"] == "decision" and r["seq"] not in acked
    ]  # fmt: skip


def late_decisions(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """For each book, its decisions due from the close before :data:`JUDGED_FROM` to the
    close before :data:`JUDGED_TO` that were missing or not seen on main by their deadline
    (no ``published`` row, or one after it). Due: every month end, and every other session
    at which that book recorded a decision or the recomputation found one."""
    first = calendar.previous_session(JUDGED_FROM)
    window = [d for d in calendar.sessions(first, JUDGED_TO) if d < JUDGED_TO]
    month_ends = {d.isoformat() for d in window
                  if is_rebalance(d, calendar.next_session(d), "monthly")}  # fmt: skip
    lo, hi = first.isoformat(), JUDGED_TO.isoformat()
    recorded: dict[tuple[str, str], datetime] = {}
    acked: dict[int, datetime] = {}  # decision seq -> when it was seen on main
    first_seq: dict[tuple[str, str], int] = {}
    # A decision the recomputation found but the record never had is still owed, whether
    # or not its difference was later resolved.
    owed: set[tuple[str, str]] = set()
    for r in rows:
        key = (r["data"].get("book", ""), r["data"].get("session", ""))
        if r["kind"] == "decision":
            if key not in recorded:
                recorded[key] = datetime.fromisoformat(r["at"])
                first_seq[key] = r["seq"]
        elif r["kind"] == "published":
            acked.setdefault(r["data"]["decision"], datetime.fromisoformat(r["at"]))
        elif r["kind"] == "difference" and r["data"].get("what") == "decision":
            owed.add(key)
    out: dict[str, int] = {}
    for book in CANDIDATES:
        own = {s for b, s in set(recorded) | owed if b == book and lo <= s < hi}
        late = 0
        for day in sorted(month_ends | own):
            at = recorded.get((book, day))
            seen = acked.get(first_seq[(book, day)]) if at is not None else None
            late += seen is None or seen > deadline(day)
        out[book] = late
    return out


def repinned(rows: Sequence[Mapping[str, Any]]) -> bool:
    """Rule 7 fails: no pin before the first scheduled decision's close and the first
    recorded decision, or any pin after either. Pins before both change nothing that was
    decided."""
    pins = [r for r in rows if r["kind"] == "pinned"]
    first_decision = min((r["seq"] for r in rows if r["kind"] == "decision"), default=None)
    closes = first_decision_close()
    late = [p for p in pins if datetime.fromisoformat(p["at"]) >= closes
            or (first_decision is not None and p["seq"] > first_decision)]  # fmt: skip
    if late:
        return True
    return first_decision is not None and not pins


TOLERANCE = 1e-9  # for comparing drawdowns computed from whole cents


def judge(rows: Sequence[Mapping[str, Any]]) -> tuple[list[Verdict], str | None]:
    """Rules 1-7 for each challenger, and the one proposed (or None). Only on a record
    with every session from the close before :data:`JUDGED_FROM` to :data:`JUDGED_TO`.
    Every comparison is paired with the incumbent book, so an unresolved difference in
    the incumbent's record disqualifies every challenger, as one in its own does."""

    base_day, judged = _judged_sessions(rows, JUDGED_TO)
    expected = [d.isoformat() for d in calendar.sessions(JUDGED_FROM, JUDGED_TO)]
    if base_day is None or [s for s, _ in judged] != expected:
        got = [s for s, _ in judged]
        missing = sorted(set(expected) - set(got))
        raise ShadowError(
            f"the record is not complete from the close before {JUDGED_FROM} to "
            f"{JUDGED_TO}: {len(missing)} judged sessions missing"
        )
    st = standings(rows, JUDGED_TO)
    base = st[BASELINE]
    open_ = unresolved(rows, JUDGED_TO)
    base_open = sum(r["data"]["book"] == BASELINE for r in open_)
    late = late_decisions(rows)
    pin_broken = repinned(rows)
    verdicts: list[Verdict] = []
    for book, s in st.items():
        if book == BASELINE:
            continue
        ahead = sum(s.monthly[m] - base.monthly[m] > 0 for m in base.monthly)
        v = Verdict(
            book=book,
            paired=s.cumulative - base.cumulative,
            months_ahead=ahead,
            extra_drawdown=base.max_drawdown - s.max_drawdown,
            stressed_paired=s.stressed_cumulative - base.stressed_cumulative,
            unresolved=sum(r["data"]["book"] == book for r in open_) + base_open,
            late_decisions=late[book] + late[BASELINE],
            repinned=pin_broken,
            qualifies=False,
        )
        ok = (
            v.paired > 0
            and v.months_ahead >= MIN_MONTHS_AHEAD
            and v.extra_drawdown <= MAX_EXTRA_DRAWDOWN + TOLERANCE
            and v.stressed_paired > 0
            and v.unresolved == 0
            and v.late_decisions == 0
            and not v.repinned
        )
        verdicts.append(replace(v, qualifies=ok))
    qualified = [v for v in verdicts if v.qualifies]
    proposed = max(qualified, key=lambda v: v.paired).book if qualified else None
    return verdicts, proposed


def needs_judging(rows: Sequence[Mapping[str, Any]]) -> bool:
    """No judgment yet, or a difference, resolution, re-pin or late publication recorded
    after the last one, which a new judgment then supersedes."""
    judged = [r["seq"] for r in rows if r["kind"] == "judged"]
    if not judged:
        return True
    if any(r["kind"] in ("pinned", "published") and r["seq"] > judged[-1] for r in rows):
        return True  # rule 6 or 7 may no longer hold
    session = {r["seq"]: r["data"]["session"] for r in rows if r["kind"] == "difference"}
    last = JUDGED_TO.isoformat()
    for r in rows:
        if r["seq"] <= judged[-1]:
            continue
        if r["kind"] == "difference" and r["data"]["session"] <= last:
            return True
        if r["kind"] == "resolved" and session.get(r["data"]["difference"], "") <= last:
            return True
    return False
