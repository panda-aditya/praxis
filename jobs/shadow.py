"""Run the shadow books: the incumbent and three challengers as simulated books from
2026-12-16, recorded nightly in ``journal/shadow.jsonl`` and judged on 2027 by the rule in
``praxis/research/shadow.py``.

Usage:
  python jobs/shadow.py refresh            # new results 8-Ks and 10-K/10-Q text from EDGAR
  python jobs/shadow.py record             # recompute every book, append new sessions
  python jobs/shadow.py record --repin REASON # after a change to the pinned code
  python jobs/shadow.py resolve SEQ REASON # record why a difference is not a problem
  python jobs/shadow.py ack --against REV  # after a push: note decisions seen on main

``record`` recomputes each book from the start with every input read point in time, then
appends each session not yet recorded, up to the session before the latest one whose data
is complete (so a late bar or auction price is not recorded half-known), and each decision
up to that latest complete session, so a month-end decision is written at the first run
after its close, before the open it trades at. The first run pins the code that computes
the books (``shadow.PINNED_CODE``); a run under different code records nothing and fails
until a person re-pins it with a reason, which rule 7 then counts against every
challenger. A recorded session that recomputes differently is never rewritten: the
difference is appended and the command exits 3 after recording, so the workflow fails and
a person looks. After the last judged session it also appends the judgment, once.

``ack`` runs in the push, after it has fetched main back: each decision now on main gets a
``published`` row timed when it was seen there. Rule 6 counts a decision as on time only
if that row is no later than its deadline (``shadow.PUBLISH_MARGIN`` before the open it
trades at), so a slow or failed push can only make a decision late, never early.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "jobs"))

from praxis import calendar  # noqa: E402
from praxis.backtest.data import MemoryPrices, load_fundamentals, load_market  # noqa: E402
from praxis.backtest.engine import Config, run  # noqa: E402
from praxis.config import sec_user_agent  # noqa: E402
from praxis.evaluation.version import code_version  # noqa: E402
from praxis.ingest.sec_events import ReleaseStore, fetch_releases  # noqa: E402
from praxis.ingest.sec_facts import SecData, SecError, http_fetch  # noqa: E402
from praxis.portfolio.strategy import FactorPortfolio  # noqa: E402
from praxis.research import shadow  # noqa: E402
from praxis.research.sleeve_inputs import STRESS, build_sleeves  # noqa: E402
from praxis.signals.sleeves import SLEEVE_VERSION  # noqa: E402
from praxis.store.facts import FactStore  # noqa: E402
from praxis.store.prices import PriceStore  # noqa: E402
from praxis.store.schema import connect  # noqa: E402
from praxis.text.pipeline import fetch_company  # noqa: E402
from praxis.text.store import TextStore  # noqa: E402
from praxis.timeutil import utc_now  # noqa: E402
from praxis.universe import CikMap, Universe  # noqa: E402

JOURNAL = REPO / "journal" / "shadow.jsonl"
# The drift sleeve ranks each reaction against the sector's over the previous 252
# sessions, and Risk Factors stability compares a filing with the previous one of its form
# (a year back for a 10-K); both reach about a year before the first decision.
RELEASES_FROM = date(2025, 6, 1)
TEXT_FROM = date(2024, 11, 1)
WARM_UP = timedelta(days=400)
MIN_BARS = 0.98  # share of members with a bar for a session to count as complete
MIN_AUCTIONS = 0.90  # share of those bars with an opening-auction price
STUCK = 6  # sessions the record may fall behind before the job fails
FINAL = 3  # sessions after which a fill at the first trade (no auction price) is final


def refresh(db: Path, text_db: Path, budget_minutes: float) -> None:
    """Fetch what is new for every company that was a member since :data:`TEXT_FROM`. A
    failure for a current member fails the job, so nothing is recorded from a store that
    lacks its filings; one for a former member is reported. Stops early (and fails) after
    ``budget_minutes``, so a first run's long download leaves time to save what it got."""
    conn = connect(db)
    releases = ReleaseStore(conn)
    text = TextStore.open(text_db)
    source = SecData(http_fetch(sec_user_agent()))
    cik_map = CikMap.load()
    today = utc_now().date()
    ciks = sorted(cik_map.ciks(start=TEXT_FROM))
    current = cik_map.ciks(start=today)
    t0 = time.perf_counter()
    added = fetched = 0
    failed: list[str] = []
    for i, cik in enumerate(ciks, 1):
        if time.perf_counter() - t0 > budget_minutes * 60:
            print(f"stopped after {budget_minutes:.0f} minutes at {i - 1}/{len(ciks)}")
            raise SystemExit(1)
        try:
            added += releases.write(fetch_releases(source, cik, RELEASES_FROM), utc_now())
            fetched += fetch_company(source, text, cik, TEXT_FROM, today)["fetched"]
        except SecError as e:
            failed.append(cik)
            print(f"[{i}/{len(ciks)}] {cik}: {e}", flush=True)
        if i % 50 == 0:
            print(f"[{i}/{len(ciks)}] {time.perf_counter() - t0:.0f}s", flush=True)
    print(f"{len(ciks)} companies: {added} releases, {fetched} filings added, {len(failed)} failed")
    if set(failed) & current:
        raise SystemExit(f"current members failed: {sorted(set(failed) & current)}")


def complete_until(market: MemoryPrices, universe: Universe, sessions: list[date]) -> date | None:
    """The last session of the unbroken run, from the first, whose bars and opening-auction
    prices are in for nearly every member: a session missing data stops the record there,
    even when a later one is complete."""
    last = None
    for d in sessions:
        members = universe.members(d)
        bars = [t for t in members if market.bar(t, d) is not None]
        auctions = [t for t in bars if market.has_auction(t, d)]
        if len(bars) < MIN_BARS * len(members) or len(auctions) < MIN_AUCTIONS * len(bars):
            break
        last = d
    return last


def pin(journal: shadow.ShadowJournal, repin: str | None) -> bool:
    """Pin the code at the first run; afterwards, True only if it is unchanged (or a
    person re-pins it now, with a reason)."""
    fp = shadow.fingerprint(REPO)
    rows = journal.rows()
    pins = [r for r in rows if r["kind"] == "pinned"]
    if not pins:
        if any(r["kind"] == "decision" for r in rows):
            print("decisions recorded before any pin: the record cannot be pinned now")
            return False
        journal.append([("pinned", {"fingerprint": fp, "reason": None})], utc_now())
        print(f"pinned the books' code: {fp[:16]}")
        return True
    if pins[-1]["data"]["fingerprint"] == fp:
        if repin:
            print("the code is unchanged: nothing to re-pin")
        return True
    if not any(r["kind"] == "decision" for r in rows) and utc_now() < shadow.first_decision_close():
        repin = repin or "changed before the first decision"
    if not repin:
        print(
            "the books' code changed since it was pinned: nothing recorded. Re-pin with "
            "`jobs/shadow.py record --repin REASON` (rule 7 then counts against every "
            "challenger), or restore the pinned code."
        )
        return False
    journal.append([("pinned", {"fingerprint": fp, "reason": repin})], utc_now())
    print(f"re-pinned the books' code: {fp[:16]} ({repin})")
    return True


def record(
    db: Path, text_db: Path, journal_path: Path, start: date, repin: str | None = None
) -> int:
    if not pin(shadow.ShadowJournal(journal_path), repin):
        return 1
    now = utc_now()
    done = [d for d in calendar.sessions(start, now.date()) if calendar.session_close(d) <= now]
    if len(done) < 2:
        print("nothing to record before the second session after the start")
        return 0
    t0 = time.perf_counter()
    conn = connect(db)
    end = done[-1]
    universe = Universe.load().carried_forward(end)
    ciks = CikMap.load()
    market = load_market(PriceStore(conn), universe, start - WARM_UP, end)
    complete = complete_until(market, universe, done)
    pending = universe.unverified_from
    if complete is not None and pending is not None and complete >= pending:
        print(f"membership unverified from {pending}: recording stops before it")
        before = calendar.previous_session(pending)
        complete = before if before >= done[0] else None
    journal = shadow.ShadowJournal(journal_path)
    open_before = len(shadow.unresolved(journal.rows()))
    if open_before:
        print(f"{open_before} unresolved differences: see journal/shadow.jsonl")
    if complete is None or complete == done[0]:
        behind = len(done)
        print(f"no session with complete data yet ({behind} sessions closed)")
        return 3 if open_before else 1 if behind > STUCK else 0
    # The engine's last session makes no decision (there is no next open to fill it), so
    # the record stops one session earlier.
    through = calendar.previous_session(complete)
    fundamentals = load_fundamentals(FactStore(conn), ciks)
    releases = ReleaseStore(conn).all()
    if not releases:
        raise SystemExit("no results releases: run jobs/shadow.py refresh first")
    text = TextStore.open(text_db)
    if not text.ciks():
        raise SystemExit("no filing text: run jobs/shadow.py refresh first")
    sleeves, _ = build_sleeves(
        FactStore(conn), fundamentals, releases, text, universe, ciks, market
    )
    print(f"loaded in {time.perf_counter() - t0:.0f}s", flush=True)

    # The last complete session decides too, so its decision is recorded tonight.
    config = Config(start, complete, schedule="monthly", decide_last=True)
    sessions: dict[date, dict[str, dict[str, Any]]] = {}
    decisions: dict[str, dict[date, dict[str, float]]] = {}
    for book, blend in shadow.CANDIDATES.items():

        def make(blend: dict[str, float] = blend, book: str = book) -> FactorPortfolio:
            if book == shadow.BASELINE:
                return FactorPortfolio()
            return FactorPortfolio(blend=blend, sleeves=sleeves, sleeve_version=SLEEVE_VERSION)

        t = time.perf_counter()
        strategy = make()
        result = run(strategy, market, universe, config, fundamentals)
        stressed = run(make(), market, universe, replace(config, costs=STRESS), fundamentals)
        # An order priced at a session's first trade because its auction price is missing
        # (filled or not, in either book) waits
        # (up to FINAL sessions; the source sometimes never has one) for the price, so the
        # session is not sealed before a late price can arrive.
        attempted = [(f.session, f.symbol) for f in [*result.fills, *stressed.fills]]
        attempted += [(u.session, u.symbol) for u in [*result.unfilled, *stressed.unfilled]]
        for session, symbol in attempted:
            recent = len([x for x in done if x > session]) < FINAL
            if recent and session <= through and not market.has_auction(symbol, session):
                through = calendar.previous_session(session)
        for d, row in shadow.book_days(result, stressed).items():
            sessions.setdefault(d, {})[book] = row
        decisions[book] = shadow.decision_weights(strategy.decisions)
        print(f"{book}: {time.perf_counter() - t:.0f}s", flush=True)

    added, found = shadow.record(
        journal, sessions, decisions, through, code_version(REPO), utc_now(),
        decided_through=complete,
    )  # fmt: skip
    rows = journal.rows()
    # The calendar reaches a year ahead, so the last judged session is known only from
    # 2027 on. A difference or resolution after a judgment brings a new one.
    if (
        shadow.needs_judging(rows)
        and calendar.covered()[1] >= shadow.JUDGED_TO
        and through >= calendar.session_on_or_before(shadow.JUDGED_TO)
    ):
        verdicts, proposed = shadow.judge(rows)
        journal.append(
            [("judged", {"verdicts": [asdict(v) for v in verdicts], "proposed": proposed})],
            utc_now(),
        )
        rows = journal.rows()
    if journal_path == JOURNAL:
        write_report(rows, through)
    behind = len([d for d in done if d > through])
    open_ = len(shadow.unresolved(rows))
    print(
        f"recorded through {through}: {added} sessions added, {found} new differences, "
        f"{open_} unresolved"
    )
    if open_:
        return 3
    if behind > STUCK:
        print(f"the record is {behind} sessions behind the market: data missing", flush=True)
        return 1
    return 0


def write_report(rows: list[dict[str, Any]], through: date) -> None:
    st = shadow.standings(rows, through)
    open_ = shadow.unresolved(rows)
    judged = [r for r in rows if r["kind"] == "judged"]
    lines = [
        "# Shadow books",
        "",
        "Three challengers and the incumbent, run as simulated books from "
        f"{shadow.START} with opening-auction fills and the backtest's costs. Judged on "
        f"{shadow.JUDGED_FROM} to {shadow.JUDGED_TO} by the rule fixed in "
        "[`praxis/research/shadow.py`](../praxis/research/shadow.py); "
        f"recorded in [`journal/shadow.jsonl`](../journal/shadow.jsonl). Recorded through "
        f"{through}.",
        "",
    ]
    if st:
        base = st[shadow.BASELINE]
        lines += [
            "| book | return | vs incumbent | worst drawdown | months ahead |",
            "|---|---|---|---|---|",
        ]
        for book, s in st.items():
            ahead = sum(s.monthly[m] - base.monthly[m] > 0 for m in base.monthly)
            vs = "" if book == shadow.BASELINE else f"{s.cumulative - base.cumulative:+.2%}"
            months = "" if book == shadow.BASELINE else f"{ahead} of {len(base.monthly)}"
            lines.append(
                f"| {book} | {s.cumulative:+.2%} | {vs} | {s.max_drawdown:+.2%} | {months} |"
            )
    else:
        lines.append(f"Nothing judged yet: the first judged session is {shadow.JUDGED_FROM}.")
    lines += ["", f"Unresolved recomputation differences: {len(open_)}."]
    if judged:
        j = judged[-1]["data"]
        lines += ["", f"**Judged.** Proposed: {j['proposed'] or 'none'}. A person decides."]
    out = REPO / "reports" / "shadow.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    payload = {
        "through": through.isoformat(),
        "standings": {k: asdict(v) for k, v in st.items()},
        "unresolved": len(open_),
        "judged": judged[-1]["data"] if judged else None,
    }
    out.with_suffix(".json").write_text(
        json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )


def resolve(seq: int, reason: str) -> None:
    journal = shadow.ShadowJournal(JOURNAL)
    rows = journal.rows()
    if not any(r["seq"] == seq and r["kind"] == "difference" for r in rows):
        raise SystemExit(f"no difference with seq {seq}")
    journal.append([("resolved", {"difference": seq, "reason": reason})], utc_now())


def ack(journal_path: Path, against: str) -> int:
    """Append a ``published`` row, timed now, for each decision already on ``against``
    (main as just fetched) that has none: proof of when it was seen published."""
    from check_registry import old_text

    journal = shadow.ShadowJournal(journal_path)
    rows = journal.rows()
    old = old_text(against, "journal/shadow.jsonl") if against else None
    on_main = [line for line in (old or "").splitlines() if line.strip()]
    local = [line for line in journal_path.read_text(encoding="utf-8").splitlines()
             if line.strip()] if journal_path.exists() else []  # fmt: skip
    if local[: len(on_main)] != on_main:
        raise SystemExit(f"the journal on {against} is not a prefix of this one: no ack")
    published = len(on_main)
    now = utc_now()
    acks = shadow.acknowledgements(rows, published)
    if acks:
        journal.append(acks, now)
        for _, data in acks:
            due = shadow.deadline(data["session"])
            note = "" if now <= due else f" (after its deadline {due:%Y-%m-%d %H:%M} UTC)"
            print(f"decision seen on main: {data['book']} {data['session']}{note}")
    return len(acks)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["refresh", "record", "resolve", "ack"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    ap.add_argument("--text-db", type=Path, default=REPO / "data" / "text.sqlite")
    ap.add_argument("--journal", type=Path, default=JOURNAL, help="a copy, to test the job")
    ap.add_argument("--start", type=date.fromisoformat, default=shadow.START)
    ap.add_argument("--budget-minutes", type=float, default=240.0)
    ap.add_argument("--repin", help="the reason for recording under changed pinned code")
    ap.add_argument("--against", default="", help="ack: the revision now on main")
    a = ap.parse_args()
    if a.journal.resolve() == JOURNAL.resolve() and a.start != shadow.START:
        raise SystemExit("another start date is a test: give it its own --journal")
    if a.command == "refresh":
        refresh(a.db, a.text_db, a.budget_minutes)
    elif a.command == "record":
        raise SystemExit(record(a.db, a.text_db, a.journal, a.start, a.repin))
    elif a.command == "ack":
        ack(a.journal, a.against)
    else:
        if len(a.args) != 2:
            raise SystemExit("usage: jobs/shadow.py resolve SEQ REASON")
        resolve(int(a.args[0]), a.args[1])


if __name__ == "__main__":
    main()
