"""Confirm the S&P 500 membership is unchanged as of today and move the anchor date.

Usage: python jobs/confirm_membership.py [--write]

Downloads Wikipedia's current constituent list and its dated changes and compares them
with the stored files: the same tickers with the same CIKs as the anchor, and no addition
or removal dated after the anchor date. When both hold, the index has not changed since
then, so ``--write`` moves ``anchor_date`` in ``praxis/data/sp500_anchor.csv`` to today
(UTC), the date of the lists it read, and changes nothing else. When they differ, it prints the
difference and exits 2: the files then need a reviewed update (new members' dated changes
and CIKs), which this job never makes. With ``--write`` it also records the first date the
stored membership may be wrong in ``praxis/data/sp500_unverified.csv`` (the earliest dated
change after the anchor, or the day after the anchor when the lists differ without one);
the live and shadow jobs make no decision on or after that date until a reviewed update
moves the anchor past it. The live job also refuses membership more than 35 days past its
anchor date.
"""

from __future__ import annotations

import argparse
import csv
import io
import sys
import urllib.request
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "jobs"))

from datetime import timedelta  # noqa: E402

from build_sp500_universe import SOURCES, USER_AGENT, parse_anchor, parse_changes  # noqa: E402

from praxis.timeutil import utc_now  # noqa: E402
from praxis.universe import UNVERIFIED_FILE, Universe  # noqa: E402

ANCHOR = REPO / "praxis" / "data" / "sp500_anchor.csv"
UNVERIFIED = REPO / "praxis" / "data" / UNVERIFIED_FILE


def first_unverified(anchor: date, today: date, lists_differ: bool, dated: list[date]) -> date:
    """The first date the stored membership may be wrong."""
    out = list(dated)
    if lists_differ:
        past = [d for d in dated if d <= today]
        out.append(min(past) if past else anchor + timedelta(days=1))
    return min(out)


def open_stop(anchor: date) -> date | None:
    """The earliest recorded stop date the reviewed anchor does not yet cover."""
    if not UNVERIFIED.exists():
        return None
    rows = csv.DictReader(io.StringIO(UNVERIFIED.read_text(encoding="utf-8")))
    live = [d for d in (date.fromisoformat(r["from_date"]) for r in rows) if d > anchor]
    return min(live, default=None)


def record_unverified(on: date, found: date, detail: str, anchor: date) -> None:
    """Keep the earliest unverified date in the file that the reviewed anchor does not
    yet cover (a covered date is moot, so a new, later one replaces it)."""
    if UNVERIFIED.exists():
        rows = list(csv.DictReader(io.StringIO(UNVERIFIED.read_text(encoding="utf-8"))))
        live = [date.fromisoformat(r["from_date"]) for r in rows]
        live = [d for d in live if d > anchor]
        if live and min(live) <= on:
            return
    text = f"from_date,found_on,detail\n{on.isoformat()},{found.isoformat()},{detail}\n"
    UNVERIFIED.write_text(text, encoding="utf-8", newline="\n")


def fetch(name: str) -> str:
    req = urllib.request.Request(SOURCES[name], headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return str(resp.read().decode("utf-8"))


def stored_pairs() -> set[tuple[str, str]]:
    rows = csv.DictReader(io.StringIO(ANCHOR.read_text(encoding="utf-8")))
    return {(r["ticker"], r["cik"]) for r in rows}


def move_anchor(text: str, on: date) -> str:
    rows = list(csv.DictReader(io.StringIO(text)))
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(r | {"anchor_date": on.isoformat()})
    return out.getvalue()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    today = utc_now().date()
    universe = Universe.load()
    stop = open_stop(universe.anchor_date)
    if stop is not None:
        # Only a reviewed update of the membership files clears a stop: lists that agree
        # again (a change undone upstream, or a lagging source) do not.
        print(f"membership unverified from {stop}: a reviewed update must cover it first")
        raise SystemExit(2)
    members = set(universe.members(universe.anchor_date))
    ours = stored_pairs()
    if {t for t, _ in ours} != members:
        raise SystemExit("the anchor file and the replayed membership disagree")
    theirs = {(a.ticker, a.cik) for a in parse_anchor(fetch("current.wikitext"))}
    later = [e for e in parse_changes(fetch("history.wikitext")) if e.date > universe.anchor_date]
    if ours != theirs or later:
        print(f"membership changed since {universe.anchor_date}:")
        print(f"  now listed (ticker, CIK): {sorted(theirs - ours)}")
        print(f"  no longer listed:         {sorted(ours - theirs)}")
        for e in later:
            print(f"  dated change: {e.date} {e.action} {e.ticker}")
        start = first_unverified(
            universe.anchor_date, today, ours != theirs, [e.date for e in later]
        )
        print(f"  unverified from {start}: no live or shadow decision on or after it")
        if args.write:
            detail = f"{len(theirs - ours)} listed;{len(ours - theirs)} delisted;{len(later)} dated"
            record_unverified(start, today, detail, universe.anchor_date)
        raise SystemExit(2)
    if today <= universe.anchor_date:
        print(f"anchor date is already {universe.anchor_date}")
        return
    print(f"{len(members)} members unchanged since {universe.anchor_date}")
    if args.write:
        text = ANCHOR.read_text(encoding="utf-8")
        ANCHOR.write_text(move_anchor(text, today), encoding="utf-8", newline="\n")
        print(f"anchor date moved to {today}")
        if UNVERIFIED.exists():
            UNVERIFIED.unlink()  # the reviewed files now cover it
            print(f"removed praxis/data/{UNVERIFIED_FILE}")


if __name__ == "__main__":
    main()
