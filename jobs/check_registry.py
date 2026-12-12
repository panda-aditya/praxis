"""Check that the trial registry and the live journal only ever grow.

Usage: python jobs/check_registry.py [--against REV]

Loads ``registry/trials.jsonl`` and ``journal/live.jsonl`` (which verifies their hash
chains) and, when ``--against`` names a git revision that has them, checks that each
current file keeps that revision's file unchanged as its prefix. CI runs it against the
commit before the push.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.evaluation.trials import Registry, extends  # noqa: E402
from praxis.live.journal import Journal  # noqa: E402

REL = "registry/trials.jsonl"
JOURNAL = "journal/live.jsonl"


def old_text(rev: str, rel: str = REL) -> str | None:
    """The file at ``rev``, or None when there is no baseline (no revision given, the
    all-zero revision of a new branch, or a revision without the file). A revision that
    is given but cannot be found is an error, not a missing baseline."""
    if not rev or set(rev) == {"0"}:
        return None
    found = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
        cwd=REPO,
        capture_output=True,
        check=False,
    )
    if found.returncode != 0:
        raise SystemExit(f"cannot find revision {rev} to compare {rel} against")
    done = subprocess.run(
        ["git", "show", f"{rev}:{rel}"], cwd=REPO, capture_output=True, check=False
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

    jpath = REPO / JOURNAL
    events = Journal(jpath).events()  # raises on a broken chain
    new = jpath.read_text(encoding="utf-8") if jpath.exists() else ""
    old = old_text(args.against, JOURNAL)
    if old is not None and not extends(old, new):
        raise SystemExit(f"{JOURNAL} was changed or truncated since {args.against}: append only")
    print(f"{JOURNAL}: {len(events)} events, ok")


if __name__ == "__main__":
    main()
