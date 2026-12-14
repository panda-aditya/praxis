"""Download every member's 8-K results releases (Item 2.02) since 2015 into the store.

Usage: python jobs/ingest_results.py [--db data/praxis.sqlite] [--since 2015-01-01] [--refresh]

Set SEC_USER_AGENT to "<name> <contact email>" (environment or .env) for a full run.
Companies already in the table are skipped unless --refresh is given; stored releases are
never changed.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.config import sec_user_agent  # noqa: E402
from praxis.ingest.sec_events import ReleaseStore, fetch_releases  # noqa: E402
from praxis.ingest.sec_facts import SecData, SecError, cik10, http_fetch  # noqa: E402
from praxis.store.schema import connect  # noqa: E402
from praxis.timeutil import utc_now  # noqa: E402
from praxis.universe import CikMap  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    ap.add_argument("--since", type=date.fromisoformat, default=date(2015, 1, 1))
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()

    store = ReleaseStore(connect(args.db))
    source = SecData(http_fetch(sec_user_agent()))
    ciks = sorted(cik10(c) for c in CikMap.load().ciks(start=args.since))
    done = set() if args.refresh else store.ciks()
    t0 = time.perf_counter()
    added = failed = 0
    for i, cik in enumerate(ciks, 1):
        if cik in done:
            continue
        try:
            added += store.write(fetch_releases(source, cik, args.since), utc_now())
        except SecError as e:
            failed += 1
            print(f"[{i}/{len(ciks)}] {cik}: {e}", flush=True)
            continue
        if i % 50 == 0:
            print(
                f"[{i}/{len(ciks)}] {added} releases, {time.perf_counter() - t0:.0f}s", flush=True
            )
    print(f"{len(ciks)} companies, {added} releases added, {failed} failed", flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
