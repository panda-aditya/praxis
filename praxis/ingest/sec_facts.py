"""SEC EDGAR filings, XBRL facts and SIC codes.

Three EDGAR sources are joined by accession number:

- the submissions index (``data.sec.gov/submissions``) gives each filing's form, date and
  ``acceptanceDateTime``, which is UTC (checked against the Eastern-time
  ``ACCEPTANCE-DATETIME`` in filing headers);
- ``companyfacts`` gives the XBRL facts and the accession each came from;
- each annual report's header gives the SIC code assigned to the company at that time.

A fact whose accession is missing from the index is dated from its filing date at the
latest possible acceptance time (``praxis.store.facts.assumed_acceptance``), and marked so.
Today's SIC code from the index is never used: it would put today's sector on past dates.

HTTP goes through an injectable ``fetch`` function so tests run without the network.
"""

from __future__ import annotations

import gzip
import http.client
import json
import re
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any

from praxis import calendar
from praxis.fundamentals import ANNUAL_FORMS, PERIODIC_FORMS, WANTED_TAGS
from praxis.store.facts import Fact, FactStore, Filing, assumed_acceptance
from praxis.timeutil import utc_now

DATA_URL = "https://data.sec.gov"
ARCHIVES_URL = "https://www.sec.gov/Archives/edgar/data"
Fetch = Callable[[str], bytes]


class SecError(RuntimeError):
    pass


def http_fetch(
    user_agent: str, *, min_interval: float = 0.125, retries: int = 5, pause: float = 1.0
) -> Fetch:
    """A fetch function that identifies itself, stays under EDGAR's 10 requests a second,
    and retries rate limits, server errors and dropped connections."""
    last = [0.0]

    def fetch(url: str) -> bytes:
        for attempt in range(retries + 1):
            wait = last[0] + min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            last[0] = time.monotonic()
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
                raise SecError(f"HTTP {e.code} for {url}") from None
            # A body cut off mid-transfer fails to decompress (EOFError, zlib.error).
            except (OSError, http.client.HTTPException, EOFError, zlib.error) as e:
                if attempt < retries:
                    time.sleep(pause * 2**attempt)
                    continue
                raise SecError(f"network error for {url}: {e!r}") from None
        raise SecError(f"gave up on {url}")  # pragma: no cover

    return fetch


def cik10(cik: str | int) -> str:
    return str(int(cik)).zfill(10)


# --- Parsing ------------------------------------------------------------------------


def _acceptance(text: str | None) -> datetime | None:
    if not text:
        return None
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def filings_from_submissions(
    cik: str, pages: Iterable[dict[str, Any]], since: date
) -> list[Filing]:
    """Periodic filings (10-K, 10-Q and amendments) from submissions index pages: the
    ``filings.recent`` block of the main document and any older ``files`` pages."""
    out: dict[str, Filing] = {}
    for page in pages:
        cols = page.get("filings", {}).get("recent", page)
        n = len(cols.get("accessionNumber", []))
        for i in range(n):
            form = cols["form"][i]
            filed = date.fromisoformat(cols["filingDate"][i])
            if form not in PERIODIC_FORMS or filed < since:
                continue
            accepted = _acceptance(cols.get("acceptanceDateTime", [None] * n)[i])
            report = cols.get("reportDate", [""] * n)[i]
            accn = cols["accessionNumber"][i]
            out[accn] = Filing(
                accn=accn,
                cik=cik,
                form=form,
                filed=filed,
                report_date=date.fromisoformat(report) if report else None,
                accepted_at=accepted or assumed_acceptance(filed),
                acceptance_source="edgar" if accepted else "filed_date",
            )
    return sorted(out.values(), key=lambda f: (f.accepted_at, f.accn))


def facts_from_companyfacts(
    cik: str, doc: dict[str, Any], filings: dict[str, Filing], since: date
) -> tuple[list[Fact], list[Filing]]:
    """The facts Praxis reads, each dated by its filing's availability. Returns the facts
    and any filings that had to be created from a fact's filing date."""
    facts: list[Fact] = []
    extra: dict[str, Filing] = {}
    for namespace, wanted in WANTED_TAGS.items():
        for tag, body in (doc.get("facts", {}).get(namespace) or {}).items():
            if tag not in wanted:
                continue
            for unit, rows in (body.get("units") or {}).items():
                for r in rows:
                    form, accn, val = r.get("form"), r.get("accn"), r.get("val")
                    if form not in PERIODIC_FORMS or not accn or val is None or not r.get("end"):
                        continue
                    filed = date.fromisoformat(r["filed"])
                    if filed < since:
                        continue
                    filing = filings.get(accn) or extra.get(accn)
                    if filing is None:
                        filing = Filing(
                            accn=accn,
                            cik=cik,
                            form=form,
                            filed=filed,
                            report_date=None,
                            accepted_at=assumed_acceptance(filed),
                            acceptance_source="filed_date",
                        )
                        extra[accn] = filing
                    facts.append(
                        Fact(
                            namespace=namespace,
                            tag=tag,
                            unit=unit,
                            start=date.fromisoformat(r["start"]) if r.get("start") else None,
                            end=date.fromisoformat(r["end"]),
                            val=float(val),
                            fy=r.get("fy"),
                            fp=r.get("fp"),
                            form=form,
                            filed=filed,
                            accn=accn,
                            available_at=filing.available_at,
                        )
                    )
    return facts, list(extra.values())


_HEADER_SIC = re.compile(r"<ASSIGNED-SIC>\s*(\d+)")
_HEADER_ACCEPTED = re.compile(r"<ACCEPTANCE-DATETIME>\s*(\d{14})")


def parse_header(text: str) -> tuple[datetime | None, int | None]:
    """(acceptance time in UTC, SIC code) from a filing's SGML header. The header's time
    is New York local time. The first SIC in the header is the filer's own."""
    accepted = None
    m = _HEADER_ACCEPTED.search(text)
    if m:
        d = m.group(1)
        local = datetime(
            int(d[:4]), int(d[4:6]), int(d[6:8]), int(d[8:10]), int(d[10:12]), int(d[12:]),
            tzinfo=calendar.NEW_YORK,
        )  # fmt: skip
        accepted = local.astimezone(UTC)
    s = _HEADER_SIC.search(text)
    return accepted, int(s.group(1)) if s else None


def header_url(cik: str, accn: str) -> str:
    return f"{ARCHIVES_URL}/{int(cik)}/{accn.replace('-', '')}/{accn}.hdr.sgml"


# --- Ingest -------------------------------------------------------------------------


class SecData:
    def __init__(self, fetch: Fetch):
        self._fetch = fetch

    def json(self, url: str) -> dict[str, Any]:
        doc: dict[str, Any] = json.loads(self._fetch(url))
        return doc

    def text(self, url: str) -> str:
        return self._fetch(url).decode("latin-1")

    def submissions(self, cik: str, since: date) -> list[Filing]:
        main = self.json(f"{DATA_URL}/submissions/CIK{cik}.json")
        pages = [main]
        for extra in main.get("filings", {}).get("files", []):
            if date.fromisoformat(extra["filingTo"]) >= since:
                pages.append(self.json(f"{DATA_URL}/submissions/{extra['name']}"))
        return filings_from_submissions(cik, pages, since)

    def company_facts(self, cik: str) -> dict[str, Any]:
        try:
            return self.json(f"{DATA_URL}/api/xbrl/companyfacts/CIK{cik}.json")
        except SecError as e:
            if "HTTP 404" in str(e):  # no XBRL facts at all (e.g. delisted before 2009)
                return {}
            raise

    def header(self, cik: str, accn: str) -> tuple[datetime | None, int | None]:
        return parse_header(self._fetch(header_url(cik, accn)).decode("latin-1"))


def sic_filings(filings: list[Filing]) -> list[Filing]:
    """The filings whose headers are read for SIC codes: every annual report, plus the
    first periodic filing so a company has a sector from its first filing on."""
    chosen = [f for f in filings if f.form in ANNUAL_FORMS]
    if filings and filings[0] not in chosen:
        chosen.insert(0, filings[0])
    return chosen


def ingest_company(source: SecData, store: FactStore, cik: str, since: date) -> dict[str, int]:
    cik = cik10(cik)
    filings = source.submissions(cik, since)
    by_accn = {f.accn: f for f in filings}
    facts, extra = facts_from_companyfacts(cik, source.company_facts(cik), by_accn, since)

    # A filing's header never changes, so a SIC code already stored is not fetched again.
    known = store.stored_sics(cik)
    with_sic: list[Filing] = []
    for f in sic_filings(filings):
        sic = known[f.accn] if f.accn in known else source.header(cik, f.accn)[1]
        with_sic.append(replace(f, sic=sic))
    sics = {f.accn: f for f in with_sic}
    all_filings = [sics.get(f.accn, f) for f in filings] + extra

    now = utc_now()
    store.write_filings(all_filings, now)
    store.write_facts(cik, facts)
    return {
        "filings": len(all_filings),
        "facts": len(facts),
        "dated_from_filing_date": len(extra),
        "sic_headers": len(with_sic),
    }
