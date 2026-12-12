"""The code version a trial was run with, for the trial registry.

A run from uncommitted code must not claim to be the last commit, so a working tree that
differs from HEAD in the code that produces results is recorded as
``<commit>+dirty.<hash>``, where the hash covers the diff and any new files.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

# The paths whose contents can change a result.
CODE_PATHS = ("praxis", "jobs", "pyproject.toml", "uv.lock")


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True).stdout


def code_version(repo: Path) -> str:
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    diff = _git(repo, "diff", "HEAD", "--binary", "--", *CODE_PATHS)
    new = _git(repo, "ls-files", "--others", "--exclude-standard", "-z", "--", *CODE_PATHS)
    names = sorted(n for n in new.decode().split("\0") if n)
    if not diff and not names:
        return head
    h = hashlib.sha256(diff)
    for name in names:
        h.update(name.encode() + b"\0" + (repo / name).read_bytes() + b"\0")
    return f"{head}+dirty.{h.hexdigest()[:12]}"
