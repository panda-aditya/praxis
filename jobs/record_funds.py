"""Save today's copy of every ProShares and Direxion fund file.

Usage: python jobs/record_funds.py [--root data/fund_files]

Run once a day. Exits with an error if any file could not be fetched or read; the others
are saved either way.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.funds import snapshots  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description="Save today's fund files.")
    ap.add_argument("--root", type=Path, default=REPO / "data" / "fund_files")
    args = ap.parse_args()
    known = {(c.ticker, c.sha256) for c in snapshots.read_log(args.root)}
    copies, problems = snapshots.record(args.root, snapshots.every_file(), snapshots.http_fetch())
    new = sum((c.ticker, c.sha256) not in known for c in copies)
    print(f"{len(copies)} files fetched, {new} new, {len(problems)} problems")
    for p in problems:
        print("PROBLEM", p)
    if problems:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
