"""Check the records that must never change, and the ones that may only grow.

Usage: python jobs/check_records.py [--against REV]

1. ``archive/v1/`` holds exactly the files recorded at the tag ``v1-factor-portfolio``: the
   v1 registry, journals and reports, moved there unchanged, and the files already in
   ``archive/v1/`` at the tag. Git's own object ids are compared, so line endings in a
   checkout don't matter. The tag must still point at the commit pinned here.
2. ``registry/flow_trials.jsonl`` and ``journal/flow.jsonl`` load (which verifies their hash
   chains) and, when ``--against`` names a git revision, keep that revision's file unchanged
   as their prefix. CI compares with the commit before the push.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.evaluation.trials import Registry  # noqa: E402
from praxis.live.journal import Journal  # noqa: E402

V1_TAG = "v1-factor-portfolio"
V1_COMMIT = "317e2c4443f5c97a46b36f9a6a2c591f69b90e59"
ARCHIVE = "archive/v1/"
MOVED = ("registry/", "journal/", "reports/")
REQUIRED = (
    "archive/v1/README.md",
    "archive/v1/account-before-closeout.json",
    "archive/v1/closeout.jsonl",
    "archive/v1/final-account.json",
    "archive/v1/registry/trials.jsonl",
    "archive/v1/journal/live.jsonl",
    "archive/v1/journal/shadow.jsonl",
    "archive/v1/reports/portfolio.json",
)

REGISTRY = "registry/flow_trials.jsonl"
JOURNAL = "journal/flow.jsonl"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, check=False)


def commit_of(repo: Path, rev: str) -> str:
    done = _git(repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    if done.returncode != 0:
        raise SystemExit(f"cannot find revision {rev}")
    return done.stdout.decode().strip()


def tree(repo: Path, rev: str, *prefixes: str) -> dict[str, str]:
    """Path to mode and object id, for every file under ``prefixes`` at ``rev``."""
    done = _git(repo, "ls-tree", "-r", "-z", rev, "--", *prefixes)
    if done.returncode != 0:
        raise SystemExit(f"cannot list the files at {rev}: {done.stderr.decode().strip()}")
    out = {}
    for entry in done.stdout.decode("utf-8").split("\0"):
        if entry:
            meta, path = entry.split("\t", 1)
            out[path] = meta
    return out


def check_archive(
    repo: Path, tag: str, commit: str, required: tuple[str, ...] = REQUIRED, rev: str = "HEAD"
) -> int:
    """The number of archived files, once every one matches the tag."""
    if commit_of(repo, f"refs/tags/{tag}") != commit:
        raise SystemExit(f"the tag {tag} no longer points at {commit}")
    at_tag = tree(repo, commit, ARCHIVE, *MOVED)
    want = {p if p.startswith(ARCHIVE) else ARCHIVE + p: meta for p, meta in at_tag.items()}
    missing = sorted(set(required) - want.keys())
    if missing or len(want) != len(at_tag):
        raise SystemExit(f"the tag {tag} doesn't hold every v1 record: {', '.join(missing)}")
    have = tree(repo, rev, ARCHIVE)
    wrong = sorted(p for p in want.keys() | have.keys() if want.get(p) != have.get(p))
    if wrong:
        raise SystemExit(f"{ARCHIVE} differs from the tag {tag}: {', '.join(wrong)}")
    return len(have)


def old_bytes(repo: Path, rev: str, rel: str) -> bytes | None:
    """The file at ``rev``, or None when there is no baseline (no revision given, the
    all-zero revision of a new branch, or a revision without the file). A revision that
    is given but cannot be found is an error, not a missing baseline."""
    if not rev or set(rev) == {"0"}:
        return None
    if rel not in tree(repo, commit_of(repo, rev), rel):
        return None
    done = _git(repo, "show", f"{rev}:{rel}")
    if done.returncode != 0:
        raise SystemExit(f"cannot read {rel} at {rev}: {done.stderr.decode().strip()}")
    return done.stdout


def check_grows(repo: Path, rel: str, against: str) -> None:
    """The working file, byte for byte, only adds whole lines to the one at ``against``.
    ``.gitattributes`` keeps these files' line endings as LF in every checkout, so the
    bytes here are the bytes committed."""
    path = repo / rel
    new = path.read_bytes() if path.exists() else None
    old = old_bytes(repo, against, rel)
    if old is not None and (new is None or not new.startswith(old)):
        raise SystemExit(f"{rel} was changed, truncated or removed since {against}: append only")
    if new and (not new.endswith(b"\n") or b"\r" in new):
        raise SystemExit(f"{rel} must hold whole lines ending in LF")


def main() -> None:
    ap = argparse.ArgumentParser(description="Check the archived and append-only records.")
    ap.add_argument("--against", default="")
    args = ap.parse_args()

    print(f"{ARCHIVE}: {check_archive(REPO, V1_TAG, V1_COMMIT)} files match {V1_TAG}")

    reg = Registry(REPO / REGISTRY)  # raises on a broken chain
    check_grows(REPO, REGISTRY, args.against)
    print(f"{REGISTRY}: {len(reg.trials)} trials, {reg.distinct_configs()} configurations, ok")

    events = Journal(REPO / JOURNAL).events()  # raises on a broken chain
    check_grows(REPO, JOURNAL, args.against)
    print(f"{JOURNAL}: {len(events)} events, ok")


if __name__ == "__main__":
    main()
