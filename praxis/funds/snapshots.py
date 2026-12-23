"""Dated copies of the fund files, exactly as downloaded.

Direxion's file is replaced every day, so a day not copied is lost. ProShares' file keeps
its history but doesn't say when a row appeared or whether it changed later: comparing
dated copies answers both.

Each file goes to ``<root>/<source>/<ticker>/<time fetched>.csv.gz`` if it differs from the
last copy. Every fetch, changed or not, adds a line to ``<root>/log.jsonl``. Raw vendor
files stay out of git.

Copies come from two places: ``ops/recorder`` makes one every day, with only the newest rows
of ProShares' files, and ``jobs/record_funds.py`` brings those here and then fetches every
file in full.
"""

from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from praxis.funds import direxion, leverage, proshares
from praxis.funds.fund_day import AvailabilitySource, FundDay, FundVersion, same_assets
from praxis.timeutil import from_iso, require_utc, to_iso, utc_now

LOG = "log.jsonl"
OVERLAP = timedelta(hours=1)
URLS = {proshares.SOURCE: proshares.URL, direxion.SOURCE: direxion.URL}


class SnapshotError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Download:
    body: bytes
    last_modified: datetime | None


Fetch = Callable[[str], Download]


@dataclass(frozen=True, slots=True)
class Copy:
    """One log line: a file as it was at ``fetched_at``."""

    source: str
    ticker: str
    fetched_at: str
    last_modified: str  # the server's time for the file; empty if it gave none
    sha256: str
    size: int
    path: str  # relative to the root; an unchanged file points at the earlier copy
    partial: bool = False  # the file was cut after its newest rows

    @property
    def published_at(self) -> datetime:
        """The latest the file can have been published: the server's time for it, or the
        time it was fetched."""
        return from_iso(self.last_modified or self.fetched_at)


def http_fetch(*, retries: int = 4, pause: float = 2.0) -> Fetch:
    def fetch(url: str) -> Download:
        for attempt in range(retries + 1):
            req = urllib.request.Request(url, headers={"User-Agent": "Praxis-Research"})
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    stamp = resp.headers.get("Last-Modified")
                    when = require_utc(parsedate_to_datetime(stamp)) if stamp else None
                    return Download(resp.read(), when)
            except urllib.error.HTTPError as e:
                if e.code not in (429, 500, 502, 503, 504) or attempt == retries:
                    raise SnapshotError(f"HTTP {e.code} for {url}") from None
            except (OSError, http.client.HTTPException) as e:
                if attempt == retries:
                    raise SnapshotError(f"network error for {url}: {e!r}") from None
            time.sleep(pause * 2**attempt)
        raise SnapshotError(f"gave up on {url}")  # pragma: no cover

    return fetch


def parse(source: str, ticker: str, body: bytes, published_at: datetime) -> list[FundDay]:
    if source == proshares.SOURCE:
        return proshares.parse_history(ticker, body)
    if source == direxion.SOURCE:
        return [direxion.parse_holdings(ticker, body, published_at)]
    raise ValueError(f"unknown source {source}")


def read_log(root: Path) -> list[Copy]:
    path = root / LOG
    if not path.exists():
        return []
    return [Copy(**json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines()]


def body_of(root: Path, copy: Copy) -> bytes:
    body = gzip.decompress((root / copy.path).read_bytes())
    if hashlib.sha256(body).hexdigest() != copy.sha256:
        raise SnapshotError(f"{copy.path} is not the file that was logged")
    return body


def latest(log: Sequence[Copy], source: str, ticker: str, *, full: bool = False) -> Copy | None:
    """The last copy of a file, or with ``full`` the last one that wasn't cut."""
    for c in reversed(log):
        if (c.source, c.ticker) == (source, ticker) and not (full and c.partial):
            return c
    return None


def every_file() -> list[tuple[str, str]]:
    return [(s, t) for s in (proshares.SOURCE, direxion.SOURCE) for t in leverage.tickers(s)]


def record(
    root: Path,
    files: Sequence[tuple[str, str]],
    fetch: Fetch,
    now: Callable[[], datetime] = utc_now,
    workers: int = 4,
) -> tuple[list[Copy], list[str]]:
    """Copy each file. Returns the log lines added and what went wrong. One failing file
    doesn't stop the others, and a file that no longer parses is still kept."""
    log = read_log(root)

    def one(item: tuple[str, str]) -> tuple[Copy | None, str]:
        source, ticker = item
        try:
            got = fetch(URLS[source].format(ticker=ticker))
        except SnapshotError as e:
            return None, f"{ticker}: {e}"
        fetched = require_utc(now())
        copy = _save(root, latest(log, source, ticker), source, ticker, fetched, got)
        try:
            parse(source, ticker, got.body, copy.published_at)
        except ValueError as e:
            return copy, f"{ticker}: saved, but it can't be read: {e}"
        return copy, ""

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(one, files))
    copies = [c for c, _ in results if c is not None]
    _append(root, copies)
    return copies, [problem for _, problem in results if problem]


def _save(
    root: Path,
    before: Copy | None,
    source: str,
    ticker: str,
    fetched: datetime,
    got: Download,
    *,
    partial: bool = False,
) -> Copy:
    digest = hashlib.sha256(got.body).hexdigest()
    if before is not None and before.sha256 == digest:
        rel = before.path
    else:
        rel = f"{source}/{ticker}/{fetched:%Y%m%dT%H%M%SZ}.csv.gz"
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        part.write_bytes(gzip.compress(got.body, mtime=0))
        part.replace(path)
    return Copy(
        source=source,
        ticker=ticker,
        fetched_at=to_iso(fetched),
        last_modified=to_iso(got.last_modified) if got.last_modified else "",
        sha256=digest,
        size=len(got.body),
        path=rel,
        partial=partial,
    )


def _append(root: Path, copies: Sequence[Copy]) -> None:
    if copies:
        root.mkdir(parents=True, exist_ok=True)
        with (root / LOG).open("a", encoding="utf-8", newline="\n") as f:
            f.writelines(json.dumps(asdict(c), sort_keys=True) + "\n" for c in copies)


def add_run(root: Path, run: Mapping[str, Any]) -> int:
    """Add the copies of one run of ``ops/recorder`` and return how many were new.

    Runs must be added in order, before any later copy: the log is read as a history. A run
    that finished while the files were being fetched here comes too late by minutes, and is
    skipped because the copy already held says the same. Anything later than that raises."""
    log = read_log(root)
    have = {(c.source, c.ticker, c.fetched_at) for c in log}
    copies: list[Copy] = []
    for f in run["files"]:
        source, ticker = str(f["source"]), str(f["ticker"])
        if (source, ticker) not in every_file():
            raise SnapshotError(f"the run holds an unknown file: {source}/{ticker}")
        fetched = from_iso(f["fetchedAt"])
        if (source, ticker, to_iso(fetched)) in have:
            continue
        before = latest(log, source, ticker)
        if before is not None and from_iso(before.fetched_at) > fetched:
            if from_iso(before.fetched_at) - fetched <= OVERLAP:
                continue
            raise SnapshotError(f"{ticker}: a copy of {fetched} came after {before.fetched_at}")
        stamp = from_iso(f["lastModified"]) if f["lastModified"] else None
        got = Download(str(f["text"]).encode("utf-8"), stamp)
        copies.append(_save(root, before, source, ticker, fetched, got, partial=f["partial"]))
    _append(root, copies)
    return len(copies)


@dataclass(frozen=True, slots=True)
class Replay:
    versions: list[FundVersion]  # oldest first
    problems: list[str]  # copies that can't be read, and rows that vanished
    copies: int


def replay(root: Path) -> Replay:
    """Every version of every fund day, from all the saved copies in the order fetched. The
    same copies always give the same versions. A copy that can't be read is reported and
    skipped, so it can't hide a later one."""
    versions: list[FundVersion] = []
    problems: list[str] = []
    held: dict[tuple[str, str], dict[date, float]] = {}
    sha: dict[tuple[str, str], str] = {}
    log = read_log(root)
    for copy in log:
        key = (copy.source, copy.ticker)
        if sha.get(key) == copy.sha256:
            continue
        sha[key] = copy.sha256
        try:
            days = parse(copy.source, copy.ticker, body_of(root, copy), copy.published_at)
        except ValueError as e:
            problems.append(f"{copy.ticker} copy of {copy.fetched_at}: {e}")
            continue
        first = key not in held
        known = held.setdefault(key, {})
        for d in days:
            if d.session in known and same_assets(known[d.session], d.assets):
                continue
            known[d.session] = d.assets
            how: AvailabilitySource = "assumed" if first else "observed"
            versions.append(FundVersion(d, from_iso(copy.fetched_at), how))
        if copy.source == proshares.SOURCE:
            oldest = days[0].session if copy.partial else date.min
            gone = sorted({s for s in known if s >= oldest} - {d.session for d in days})
            if gone:
                problems.append(
                    f"{copy.ticker} copy of {copy.fetched_at}: {len(gone)} rows vanished, "
                    f"first {gone[0]}"
                )
    return Replay(versions, problems, len(log))


@dataclass(frozen=True, slots=True)
class Publication:
    """A close that a saved copy showed for the first time."""

    ticker: str
    session: str
    file_time: str  # the server's time for that copy
    seen_at: str  # when it was fetched: the only proof that it was public


def publications(root: Path, source: str = proshares.SOURCE) -> list[Publication]:
    """When each close's assets appeared. A fund's first copy is left out: its newest row may
    have been there for days."""
    file_time = {(c.ticker, c.fetched_at): to_iso(c.published_at) for c in read_log(root)}
    out: list[Publication] = []
    seen: set[tuple[str, date]] = set()
    for v in replay(root).versions:
        key = (v.day.ticker, v.day.session)
        if v.day.source == source and key not in seen and v.availability_source == "observed":
            at = to_iso(v.seen_at)
            out.append(
                Publication(
                    v.day.ticker, v.day.session.isoformat(), file_time[(v.day.ticker, at)], at
                )
            )
        seen.add(key)
    return out
