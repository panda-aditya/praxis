"""Prospective shadow books: candidates and the rule for a switch, fixed on 2026-12-15.

Every year of the 2017-2025 backtest has been judged many times, so the next model is
chosen on sessions nobody has seen. Each candidate runs from :data:`START` as a simulated
book through the backtest engine, with the incumbent's costs, capital, constraints and
opening-auction fills, every input read point in time. A nightly job recomputes each book
from the start and appends each new session to ``journal/shadow.jsonl`` (hash-chained,
never edited); a recorded session that later recomputes differently is not rewritten, the
difference is appended.

Rule, fixed with the candidates. Judged on the sessions :data:`JUDGED_FROM` to
:data:`JUDGED_TO`, at the first run after the last of them is recorded (a session is
recorded once the next one's data is in). A challenger qualifies only if:

1. its cumulative net return beats the incumbent book's over the period (paired, on
   identical sessions);
2. its paired monthly return is positive in at least :data:`MIN_MONTHS_AHEAD` of 12;
3. its maximum drawdown is at most :data:`MAX_EXTRA_DRAWDOWN` deeper than the incumbent's;
4. its paired return stays positive under the cost stress (10 bp one-way, 100 bp a year
   borrow);
5. its record has no unresolved recomputation difference.

If more than one qualifies, the largest paired return is proposed. With three challengers
one can pass by luck, so a person decides any switch. Not allowed: adding, dropping or
changing a candidate after :data:`START`, or ending the test early.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

from praxis import calendar, chain
from praxis.backtest.engine import Result
from praxis.portfolio.strategy import INCUMBENT, Decision
from praxis.timeutil import to_iso

START = date(2026, 12, 16)  # first decision at the 2026-12-31 close
JUDGED_FROM = date(2027, 1, 4)  # first fills, at that session's open
JUDGED_TO = date(2027, 12, 31)
MIN_MONTHS_AHEAD = 7
MAX_EXTRA_DRAWDOWN = 0.02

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


# --- the record ------------------------------------------------------------------------

KINDS = frozenset({"session", "decision", "difference", "resolved", "judged"})


class ShadowError(RuntimeError):
    pass


def cents(x: float) -> int:
    return round(x * 100)


def book_days(result: Result, stressed: Result) -> dict[date, dict[str, Any]]:
    """Each session of one book as it is recorded: money in whole cents, the session's
    fills as a hash, a hash of the shares held at its close (summed from every fill so
    far, so a later change to the positions is seen there and nowhere else), and the
    equity under the cost stress. Cents are compared exactly: the engine is deterministic
    on one platform, so a one-cent change is a real change."""
    fills: dict[date, list[tuple[str, str, float, float]]] = defaultdict(list)
    for f in result.fills:
        fills[f.session].append((f.symbol, f.side, f.quantity, f.price))
    stressed_equity = {d.session: d.equity for d in stressed.days}
    out: dict[date, dict[str, Any]] = {}
    held: dict[str, float] = defaultdict(float)
    for d in result.days:
        day_fills = sorted(fills[d.session])
        for symbol, side, qty, _ in day_fills:
            held[symbol] += qty if side == "buy" else -qty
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
    return {
        d.session: {t: round(w, 6) for t, w in sorted(d.weights.items()) if round(w, 6)}
        for d in decisions
    }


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
) -> tuple[int, int]:
    """Append every session up to ``through`` after the last recorded one, with the
    decisions made at its close, and compare every recorded session and decision with its
    recomputation, both ways: a recorded one that changed or vanished, and a new one dated
    at or before the last recorded session, are differences. A recorded value is never
    rewritten: each distinct difference is appended once, for a person to investigate.
    Returns (sessions appended, differences appended)."""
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
        for book in sorted(decisions):
            weights = decisions[book].get(d)
            if (book, day) in made or (old and weights is not None):
                differs(book, day, "decision", made.get((book, day)), weights)
            elif weights is not None:
                events.append(("decision", {"book": book, "session": day, "weights": weights}))
    recomputed = {d.isoformat() for d in sessions}
    for day in sorted(recorded):
        if day not in recomputed and day <= limit:
            for book in sorted(recorded[day]):
                differs(book, day, "session", recorded[day][book], None)
    for book, day in sorted(made):
        if day <= limit and date.fromisoformat(day) not in decisions.get(book, {}):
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
    qualifies: bool


TOLERANCE = 1e-9  # for comparing drawdowns computed from whole cents


def judge(rows: Sequence[Mapping[str, Any]]) -> tuple[list[Verdict], str | None]:
    """Rules 1-5 for each challenger, and the one proposed (or None). Only on a record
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
            qualifies=False,
        )
        ok = (
            v.paired > 0
            and v.months_ahead >= MIN_MONTHS_AHEAD
            and v.extra_drawdown <= MAX_EXTRA_DRAWDOWN + TOLERANCE
            and v.stressed_paired > 0
            and v.unresolved == 0
        )
        verdicts.append(replace(v, qualifies=ok))
    qualified = [v for v in verdicts if v.qualifies]
    proposed = max(qualified, key=lambda v: v.paired).book if qualified else None
    return verdicts, proposed


def needs_judging(rows: Sequence[Mapping[str, Any]]) -> bool:
    """No judgment yet, or a difference or resolution recorded after the last one, which
    a new judgment then supersedes."""
    judged = [r["seq"] for r in rows if r["kind"] == "judged"]
    if not judged:
        return True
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
