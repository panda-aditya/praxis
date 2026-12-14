"""Download Nasdaq's TotalView-ITCH 5.0 sample days and keep a few stocks from each.

Usage: python jobs/ingest_itch.py [--out data/itch] [--only 2019-01-30 ...] [--keep-raw]

One file at a time: download it (resuming a partial download), check it against Nasdaq's
md5 where one is published, split out the fixed list of stocks, rebuild each stock's book
to check it, write ``<out>/<date>/manifest.json``, and delete the raw file. A day with a
manifest is skipped, so the job can be stopped and run again.

The stocks are fixed before any result is seen: the five of LOBSTER's free samples.
Raw files are never committed or redistributed.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import shutil
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, date, datetime
from http.client import HTTPResponse
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.lob.itch import replay, split  # noqa: E402

BASE = "https://emi.nasdaq.com/ITCH/Nasdaq%20ITCH/"
AGENT = "praxis-research/1.0"
SYMBOLS = ("AAPL", "AMZN", "GOOG", "INTC", "MSFT")
# file name -> trading day. The two "itch50_05_*" files carry no year; Nasdaq posted them
# in June 2026, and 15 and 18 May 2026 are a Friday and a Monday, so 2026 is inferred.
FILES: dict[str, date] = {
    "01302019.NASDAQ_ITCH50.gz": date(2019, 1, 30),
    "03272019.NASDAQ_ITCH50.gz": date(2019, 3, 27),
    "07302019.NASDAQ_ITCH50.gz": date(2019, 7, 30),
    "08302019.NASDAQ_ITCH50.gz": date(2019, 8, 30),
    "S101819-v50.txt.gz": date(2019, 10, 18),
    "10302019.NASDAQ_ITCH50.gz": date(2019, 10, 30),
    "12302019.NASDAQ_ITCH50.gz": date(2019, 12, 30),
    "01302020.NASDAQ_ITCH50.gz": date(2020, 1, 30),
    "S071321-v50.txt.gz": date(2021, 7, 13),
    "S081321-v50.txt.gz": date(2021, 8, 13),
    "S112825-v50.txt.gz": date(2025, 11, 28),
    "S120825-v50.txt.gz": date(2025, 12, 8),
    "S120925-v50.txt.gz": date(2025, 12, 9),
    "S121025-v50.txt.gz": date(2025, 12, 10),
    "S121125-v50.txt.gz": date(2025, 12, 11),
    "S121225-v50.txt.gz": date(2025, 12, 12),
    "S121625-v50.txt.gz": date(2025, 12, 16),
    "S121725-v50.txt.gz": date(2025, 12, 17),
    "S121825-v50.txt.gz": date(2025, 12, 18),
    "itch50_05_15.gz": date(2026, 5, 15),
    "itch50_05_18.gz": date(2026, 5, 18),
    "S061226-v50.txt.gz": date(2026, 6, 12),
}
INFERRED = {"itch50_05_15.gz", "itch50_05_18.gz"}


def _get(url: str, start: int = 0) -> HTTPResponse:
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    if start:
        req.add_header("Range", f"bytes={start}-")
    r: HTTPResponse = urllib.request.urlopen(req, timeout=120)
    return r


def published_md5(name: str) -> str | None:
    """Nasdaq's md5 for ``name``, or None where it publishes none."""
    for attempt in range(1, 6):
        try:
            with _get(BASE + name + ".md5sum") as r:
                text = r.read().decode("ascii", "replace")
            words = text.split()
            return words[0].lower() if words else None
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == 5:
                raise
        except OSError:
            if attempt == 5:
                raise
        time.sleep(10 * attempt)
    return None


def download(name: str, dest: Path) -> tuple[int, str]:
    """Download ``name`` to ``dest``, resuming a partial file; returns size and md5."""
    part = dest.with_suffix(dest.suffix + ".part")
    md5 = hashlib.md5()  # the checksum Nasdaq publishes
    have = part.stat().st_size if part.exists() else 0
    if have:
        with part.open("rb") as f:
            for block in iter(lambda: f.read(1 << 22), b""):
                md5.update(block)
    for attempt in range(1, 6):
        try:
            with _get(BASE + name, have) as r:
                if have and r.status != 206:
                    raise RuntimeError(f"{name}: the server ignored the resume request")
                total = have + int(r.headers["Content-Length"])
                with part.open("ab") as f:
                    t0, last = time.perf_counter(), 0.0
                    for block in iter(lambda: r.read(1 << 22), b""):
                        f.write(block)
                        md5.update(block)
                        have += len(block)
                        now = time.perf_counter()
                        if now - last > 60:
                            last = now
                            rate = have / max(now - t0, 1) / 1e6
                            print(f"  {have / 1e9:.1f}/{total / 1e9:.1f} GB ({rate:.0f} MB/s)",
                                  flush=True)  # fmt: skip
            if have != total:
                raise RuntimeError(f"{name}: got {have} of {total} bytes")
            break
        except (OSError, RuntimeError) as e:
            if attempt == 5:
                raise
            print(f"  attempt {attempt} failed ({e}); resuming", flush=True)
            time.sleep(30 * attempt)
            have = part.stat().st_size
    part.replace(dest)
    return have, md5.hexdigest()


def ingest(name: str, day: date, out: Path, keep_raw: bool) -> None:
    day_dir = out / day.isoformat()
    if (day_dir / "manifest.json").exists():
        print(f"{day}: done already", flush=True)
        return
    raw_dir = out / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw = raw_dir / name
    t0 = time.perf_counter()
    expected = published_md5(name)
    size, md5 = download(name, raw)
    if expected is not None and md5 != expected:
        raw.unlink()
        raise RuntimeError(f"{name}: md5 {md5} does not match Nasdaq's {expected}")
    print(f"{day}: downloaded {size / 1e9:.1f} GB in {time.perf_counter() - t0:.0f}s", flush=True)
    t1 = time.perf_counter()
    # Reading to the end checks the gzip CRC, so a file without a published md5 is checked
    # too.
    with gzip.open(raw, "rb") as f:
        s = split(f, SYMBOLS, day_dir)
    print(f"{day}: split {s.messages:,} messages in {time.perf_counter() - t1:.0f}s", flush=True)
    stocks = {}
    for sym in SYMBOLS:
        r = replay(day_dir / f"{sym}.itch.gz")
        if r.crossed:
            raise RuntimeError(f"{day} {sym}: {r.crossed} of {r.checks} checks crossed")
        stocks[sym] = {
            "locate": s.locates[sym],
            "messages": s.kept[sym],
            "by_type": dict(sorted(r.messages.items())),
            "checks": r.checks,
            "crossed": r.crossed,
            "last_bid": r.last_bid,
            "last_ask": r.last_ask,
            "open_orders_at_end": r.open_orders,
        }
        mid = (r.last_bid + r.last_ask) / 2e4 if r.last_bid and r.last_ask else None
        print(f"  {sym}: {s.kept[sym]:,} messages, last mid {mid}", flush=True)
    manifest = {
        "day": day.isoformat(),
        "day_inferred": name in INFERRED,
        "source": BASE + name,
        "bytes": size,
        "md5": md5,
        "md5_published": expected,
        "messages": s.messages,
        "stocks": stocks,
        "processed_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    (day_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    if not keep_raw:
        raw.unlink()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=REPO / "data" / "itch")
    ap.add_argument("--only", nargs="+", type=date.fromisoformat, help="only these days")
    ap.add_argument("--keep-raw", action="store_true", help="keep each raw file")
    args = ap.parse_args()
    for name, day in sorted(FILES.items(), key=lambda kv: kv[1]):
        if args.only and day not in args.only:
            continue
        free = shutil.disk_usage(args.out.parent if args.out.parent.exists() else REPO).free
        if free < 30e9:
            raise SystemExit(f"only {free / 1e9:.0f} GB free; stopping before {day}")
        ingest(name, day, args.out, args.keep_raw)


if __name__ == "__main__":
    main()
