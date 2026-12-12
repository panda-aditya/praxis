"""Download SEC filings, XBRL facts and SIC codes for every S&P 500 member since 2010, then
report how much of the universe has usable fundamentals.

Usage:
  python jobs/ingest_fundamentals.py [--db data/praxis.sqlite] [--since 2008-01-01]
  python jobs/ingest_fundamentals.py --report-only

Set SEC_USER_AGENT to "<name> <contact email>" (environment or .env) for a full run.
Companies already in the store are skipped unless --refresh is given.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.config import sec_user_agent  # noqa: E402
from praxis.ingest.sec_facts import SecData, SecError, http_fetch, ingest_company  # noqa: E402
from praxis.store.coverage import fundamentals_coverage  # noqa: E402
from praxis.store.facts import FactStore  # noqa: E402
from praxis.store.schema import connect  # noqa: E402
from praxis.universe import CikMap, Universe  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    ap.add_argument("--since", type=date.fromisoformat, default=date(2008, 1, 1))
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--report-start", type=date.fromisoformat, default=date(2010, 1, 1))
    args = ap.parse_args()

    universe = Universe.load()
    ciks = CikMap.load()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    store = FactStore(connect(args.db))

    if not args.report_only:
        source = SecData(http_fetch(sec_user_agent()))
        done = set() if args.refresh else set(store.ciks())
        todo = sorted(ciks.ciks() - done)
        print(f"ingesting {len(todo)} companies ({len(done)} already stored)", flush=True)
        failed: list[str] = []
        for i, cik in enumerate(todo, 1):
            try:
                stats = ingest_company(source, store, cik, args.since)
            except SecError as e:
                failed.append(f"{cik}: {e}")
                continue
            if i % 25 == 0 or i == len(todo):
                print(f"  {i}/{len(todo)} last {cik} {stats}", flush=True)
        for f in failed:
            print(f"  failed {f}")

    end = universe.anchor_date
    print(fundamentals_coverage(universe, ciks, store, args.report_start, end).render())


if __name__ == "__main__":
    main()
