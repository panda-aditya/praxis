"""Check that the trial registry only ever grows.

Usage: python jobs/check_registry.py [--against REV]

Loads ``registry/trials.jsonl`` (which verifies its hash chain) and, when ``--against``
names a git revision that has a registry, checks that the current file keeps that
revision's file unchanged as its prefix. CI runs it against the commit before the push.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.evaluation.trials import Registry, extends  # noqa: E402

REL = "registry/trials.jsonl"


def old_text(rev: str) -> str | None:
    if not rev or set(rev) == {"0"}:
        return None
    done = subprocess.run(
        ["git", "show", f"{rev}:{REL}"], cwd=REPO, capture_output=True, check=False
    )
    return done.stdout.decode("utf-8") if done.returncode == 0 else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--against", default="")
    args = ap.parse_args()
    path = REPO / REL
    reg = Registry(path)  # raises on a broken chain
    new = path.read_text(encoding="utf-8") if path.exists() else ""
    old = old_text(args.against)
    if old is not None and not extends(old, new):
        raise SystemExit(f"{REL} was changed or truncated since {args.against}: append only")
    print(f"{REL}: {len(reg.trials)} trials, {reg.distinct_configs()} configurations, ok")


if __name__ == "__main__":
    main()
