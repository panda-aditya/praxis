"""Requests to SEC EDGAR, and one fund's filings of a given form.

EDGAR gives every fund a series id, and its company browser lists filings by series. A
filing's full text file starts with a header that holds the acceptance time, in New York
time. That time, never the period a filing covers, says when it could first be read.

HTTP goes through an injectable ``fetch`` function, so tests run without the network.
"""

from __future__ import annotations

import gzip
import http.client
import re
import threading
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime

from praxis.calendar import NEW_YORK

Fetch = Callable[[str], bytes]
BROWSE_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={series}&type={form}"
    "&dateb=&owner=include&start={start}&count=100&output=atom"
)
PAGE = 100


class EdgarError(RuntimeError):
    pass


def http_fetch(
    user_agent: str, *, min_interval: float = 0.125, retries: int = 5, pause: float = 1.0
) -> Fetch:
    """A fetch function that identifies itself, stays under EDGAR's 10 requests a second
    across threads, and retries rate limits, server errors and dropped connections."""
    lock = threading.Lock()
    next_slot = [0.0]

    def wait_turn() -> None:
        with lock:
            now = time.monotonic()
            slot = max(now, next_slot[0])
            next_slot[0] = slot + min_interval
        time.sleep(slot - now)

    def fetch(url: str) -> bytes:
        for attempt in range(retries + 1):
            wait_turn()
            req = urllib.request.Request(
                url, headers={"User-Agent": user_agent, "Accept-Encoding": "gzip"}
            )
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    body: bytes = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        body = gzip.decompress(body)
                    return body
            except urllib.error.HTTPError as e:
                if e.code in (403, 429, 500, 502, 503, 504) and attempt < retries:
                    time.sleep(pause * 2**attempt)
                    continue
                raise EdgarError(f"HTTP {e.code} for {url}") from None
            # A body cut off mid-transfer fails to decompress (EOFError, zlib.error).
            except (OSError, http.client.HTTPException, EOFError, zlib.error) as e:
                if attempt < retries:
                    time.sleep(pause * 2**attempt)
                    continue
                raise EdgarError(f"network error for {url}: {e!r}") from None
        raise EdgarError(f"gave up on {url}")  # pragma: no cover

    return fetch


@dataclass(frozen=True, slots=True)
class FilingRef:
    accession: str
    form: str
    filed: date
    text_url: str


def _field(entry: str, name: str) -> str:
    m = re.search(rf"<{name}>([^<]*)</{name}>", entry)
    if m is None:
        raise EdgarError(f"a filing entry has no {name}")
    return m.group(1).strip()


def series_filings(fetch: Fetch, series_id: str, form: str) -> list[FilingRef]:
    """Every filing of ``form`` (and its amendments) by one fund, oldest first."""
    out: dict[str, FilingRef] = {}
    start = 0
    while True:
        body = fetch(BROWSE_URL.format(series=series_id, form=form, start=start))
        text = body.decode("utf-8", "replace")
        if "<feed" not in text:
            raise EdgarError(f"no filing list for {series_id} {form}")
        entries = text.split("<entry>")[1:]
        for entry in entries:
            kind = _field(entry, "filing-type")
            if kind not in (form, f"{form}/A"):  # EDGAR matches by prefix
                continue
            accession = _field(entry, "accession-number")
            folder = _field(entry, "filing-href").rsplit("/", 1)[0]
            out[accession] = FilingRef(
                accession=accession,
                form=kind,
                filed=date.fromisoformat(_field(entry, "filing-date")),
                text_url=f"{folder}/{accession}.txt",
            )
        if len(entries) < PAGE:
            return sorted(out.values(), key=lambda f: (f.filed, f.accession))
        start += PAGE


_ACCEPTED = re.compile(r"<ACCEPTANCE-DATETIME>\s*(\d{14})")


def accepted_at(text: str) -> datetime:
    """The acceptance time in a filing's header, in UTC."""
    m = _ACCEPTED.search(text)
    if m is None:
        raise EdgarError("the filing's header has no acceptance time")
    local = datetime.strptime(m.group(1), "%Y%m%d%H%M%S").replace(tzinfo=NEW_YORK)
    return local.astimezone(UTC)
