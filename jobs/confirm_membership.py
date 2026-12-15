"""Confirm the S&P 500 membership is unchanged as of today and move the anchor date.

Usage: python jobs/confirm_membership.py [--write]

Downloads Wikipedia's current constituent list and its dated changes and compares them
with the stored files: the same tickers with the same CIKs as the anchor, and no addition
or removal dated after the anchor date. When both hold, the index has not changed since
then, so ``--write`` moves ``anchor_date`` in ``praxis/data/sp500_anchor.csv`` to today
(UTC), the date of the lists it read, and changes nothing else. When they differ, it prints the
difference and exits 2: the files then need a reviewed update (new members' dated changes
and CIKs), which this job never makes. The live job refuses membership more than 35 days
past its anchor date.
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

from build_sp500_universe import SOURCES, USER_AGENT, parse_anchor, parse_changes  # noqa: E402

from praxis.timeutil import utc_now  # noqa: E402
from praxis.universe import Universe  # noqa: E402

ANCHOR = REPO / "praxis" / "data" / "sp500_anchor.csv"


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
        raise SystemExit(2)
    if today <= universe.anchor_date:
        print(f"anchor date is already {universe.anchor_date}")
        return
    print(f"{len(members)} members unchanged since {universe.anchor_date}")
    if args.write:
        text = ANCHOR.read_text(encoding="utf-8")
        ANCHOR.write_text(move_anchor(text, today), encoding="utf-8", newline="\n")
        print(f"anchor date moved to {today}")


if __name__ == "__main__":
    main()
