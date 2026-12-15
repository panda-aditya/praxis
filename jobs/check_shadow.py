"""Check that the shadow-book journal only ever grows.

Usage: python jobs/check_shadow.py [--against REV]

Loads ``journal/shadow.jsonl`` (which verifies its hash chain) and, when ``--against``
names a git revision that has it, checks that the current file keeps that revision's file
unchanged as its prefix. Kept apart from ``jobs/check_registry.py`` so the live job's push,
which runs that check, never depends on this journal.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "jobs"))

from check_registry import old_text  # noqa: E402

from praxis.evaluation.trials import extends  # noqa: E402
from praxis.research.shadow import ShadowJournal  # noqa: E402

SHADOW = "journal/shadow.jsonl"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--against", default="")
    args = ap.parse_args()
    path = REPO / SHADOW
    rows = ShadowJournal(path).rows()  # raises on a broken chain
    new = path.read_text(encoding="utf-8") if path.exists() else ""
    old = old_text(args.against, SHADOW)
    if old is not None and not extends(old, new):
        raise SystemExit(f"{SHADOW} was changed or truncated since {args.against}: append only")
    print(f"{SHADOW}: {len(rows)} rows, ok")


if __name__ == "__main__":
    main()
