"""Hash-chained, append-only JSON-lines files: the trial registry and the live journal.

Each line stores the hash of the line before it and a hash of itself, so editing,
deleting or reordering a past line breaks the chain and the file refuses to load. The
chain cannot catch the last lines being dropped or the whole file being rewritten, so CI
also checks that each push extends the previous file byte for byte (:func:`extends`).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


class ChainError(RuntimeError):
    pass


def canonical(x: Any) -> str:
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def line_hash(body: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical(body).encode()).hexdigest()


def extends(old: str, new: str) -> bool:
    """Whether the text ``new`` keeps every line of ``old`` unchanged, in order, and only
    adds lines after them."""
    return new.startswith(old) and (not old or old.endswith("\n"))


@contextmanager
def locked(
    path: Path, timeout: float = 30.0, error: type[Exception] = ChainError
) -> Iterator[None]:
    """An exclusive lock on a file next to ``path``, so two writers cannot both append
    the same sequence number. The operating system holds the lock and drops it when the
    process ends, so a crash cannot leave it stuck; the file itself stays."""
    lock = path.with_name(path.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                _lock(fd)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise error(f"{lock} is held by another writer") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


if sys.platform == "win32":
    import msvcrt

    def _lock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


def read(path: Path, error: type[Exception] = ChainError) -> list[dict[str, Any]]:
    """Every line of a chained file, checked: each line's ``prev_hash`` is the hash of
    the line before, its ``hash`` matches its contents and ``seq`` counts from 1. The
    returned rows keep their ``hash``."""
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    prev = GENESIS
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            raise error(f"line {n} is blank")
        row = json.loads(line)
        stored = row.pop("hash", None)
        if row.get("prev_hash") != prev:
            raise error(f"line {n}: chain broken (a past line was changed or removed)")
        if line_hash(row) != stored:
            raise error(f"line {n}: contents do not match their hash (edited)")
        if row.get("seq") != n:
            raise error(f"line {n}: out of sequence")
        rows.append({**row, "hash": stored})
        prev = stored
    return rows


def append(path: Path, body: Mapping[str, Any]) -> dict[str, Any]:
    """Write one line whose body already carries ``seq`` and ``prev_hash``; the caller
    holds the lock and has just read the file."""
    row = {**json.loads(canonical(body)), "hash": line_hash(body)}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(canonical(row) + "\n")
    return row
