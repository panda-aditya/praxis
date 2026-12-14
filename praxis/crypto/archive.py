"""Move finished days of a recording from the recorder's disk to an archive folder.

The recorder writes ``<root>/<stream>/<YYYY-MM-DD>/<HH>.<start>.tsv.gz``. A day is finished
once it is more than ``keep_days`` UTC days old (at least two, so the day being written and
the one before it are never touched). Each file of a finished day is copied to the same place
under the archive, the copy is read back and compared by SHA-256, and only then is the
original deleted. A file already in the archive with the same contents is just deleted here;
one with different contents stops the run, since that should never happen. Nothing in the
archive is ever overwritten or deleted.

The archive can be any folder, such as the one Google Drive for desktop syncs;
``praxis.crypto.check`` reads both places together.

    python -m praxis.crypto.archive --to "G:/My Drive/praxis-crypto" --keep-days 30
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

STREAMS = ("depth", "snapshot", "trade")
MIN_KEEP_DAYS = 2


class ArchiveConflict(RuntimeError):
    """A file in the archive differs from the one being archived."""


@dataclass
class Moved:
    days: int = 0
    files: int = 0
    bytes: int = 0


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def finished_days(root: Path, stream: str, today: dt.date, keep_days: int) -> list[Path]:
    """The day folders of one stream old enough to archive, oldest first."""
    if keep_days < MIN_KEEP_DAYS:
        raise ValueError(f"keep_days must be at least {MIN_KEEP_DAYS}")
    cutoff = today - dt.timedelta(days=keep_days)
    out = []
    for d in sorted((root / stream).glob("????-??-??")):
        try:
            day = dt.date.fromisoformat(d.name)
        except ValueError:
            continue
        if d.is_dir() and day < cutoff:
            out.append(d)
    return out


def archive(
    root: Path, to: Path, keep_days: int = 30, today: dt.date | None = None, dry_run: bool = False
) -> Moved:
    today = today or dt.datetime.now(dt.UTC).date()
    moved = Moved()
    for stream in STREAMS:
        for day in finished_days(root, stream, today, keep_days):
            dest_day = to / stream / day.name
            files = sorted(p for p in day.iterdir() if p.is_file())
            for src in files:
                dest = dest_day / src.name
                size = src.stat().st_size
                if dry_run:
                    moved.files += 1
                    moved.bytes += size
                    continue
                digest = _sha256(src)
                if dest.exists():
                    if _sha256(dest) != digest:
                        raise ArchiveConflict(f"{dest} exists and differs from {src}")
                else:
                    dest_day.mkdir(parents=True, exist_ok=True)
                    part = dest.with_name(dest.name + ".part")
                    shutil.copyfile(src, part)
                    if _sha256(part) != digest:
                        part.unlink()
                        raise OSError(f"the copy of {src} does not match it")
                    part.replace(dest)
                src.unlink()
                moved.files += 1
                moved.bytes += size
            if not dry_run and not any(day.iterdir()):
                day.rmdir()
            moved.days += 1
    return moved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Move finished days of a recording to an archive.")
    parser.add_argument("--root", default="data/crypto")
    parser.add_argument("--to", required=True, help="the archive, e.g. a Google Drive folder")
    parser.add_argument("--keep-days", type=int, default=30)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    to = Path(args.to)
    if not to.parent.exists():
        print(f"{to.parent} is not there (is the archive drive connected?)", file=sys.stderr)
        return 1
    m = archive(Path(args.root), to, args.keep_days, dry_run=args.dry_run)
    verb = "would move" if args.dry_run else "moved"
    print(f"{verb} {m.files} files ({m.bytes / 1e9:.2f} GB) from {m.days} stream-days to {to}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
