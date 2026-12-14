"""New filings from EDGAR's daily index, so a store can be kept current cheaply.

EDGAR publishes one ``master`` index per business day listing every filing accepted that
day. :func:`refresh` reads the last few days' indexes, finds periodic reports (10-K, 10-Q
and amendments) from companies Praxis follows whose facts are not stored yet, and
re-ingests only those companies: a handful of requests a day instead of one per company.

EDGAR posts each day's index some days late (a week, in December 2026), and answers a
request for one it has not posted with HTTP 403. So the quarter's directory listing decides
which days exist: a day not listed yet is skipped and read on a later run, while it is still
inside the look-back, and a listed day that cannot be read is an error.

A filing counts as stored once facts from it are in the store. XBRL facts can reach
EDGAR's API a day after the filing itself, so a company whose new report has no facts yet
is fetched again on the next run, for as long as the report is inside the look-back.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta

from praxis.fundamentals import PERIODIC_FORMS
from praxis.ingest.sec_facts import SecData, SecError, cik10, ingest_company
from praxis.store.facts import FactStore

INDEX_URL = "https://www.sec.gov/Archives/edgar/daily-index"


@dataclass(frozen=True)
class IndexEntry:
    cik: str  # ten digits
    form: str
    filed: date
    accn: str


def index_url(day: date) -> str:
    quarter = (day.month - 1) // 3 + 1
    return f"{INDEX_URL}/{day.year}/QTR{quarter}/master.{day:%Y%m%d}.idx"


def parse_master_index(text: str) -> list[IndexEntry]:
    """Rows of a ``master.YYYYMMDD.idx`` file: ``CIK|Company|Form|Date|Filename``, after
    a header that ends in a line of dashes."""
    lines = text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.startswith("-----")) + 1
    except StopIteration:
        raise SecError("daily index without a header") from None
    out: list[IndexEntry] = []
    for line in lines[start:]:
        parts = line.split("|")
        if len(parts) != 5:
            continue
        cik, _, form, filed, filename = parts
        accn = filename.rsplit("/", 1)[-1].removesuffix(".txt")
        filed_on = date(int(filed[:4]), int(filed[4:6]), int(filed[6:8]))
        out.append(IndexEntry(cik10(cik), form.strip(), filed_on, accn))
    return out


def business_days(end: date, days: int) -> list[date]:
    """The ``days`` weekdays up to and including ``end``. EDGAR has no index for
    weekends; a federal holiday's index is simply missing."""
    out: list[date] = []
    d = end
    while len(out) < days:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


def quarter_listing_url(day: date) -> str:
    quarter = (day.month - 1) // 3 + 1
    return f"{INDEX_URL}/{day.year}/QTR{quarter}/index.json"


def published_days(source: SecData, days: Iterable[date]) -> set[date]:
    """The days among ``days`` whose master index EDGAR has posted."""
    out: set[date] = set()
    for url in sorted({quarter_listing_url(d) for d in days}):
        try:
            listing = source.json(url)
        except SecError as e:
            if "HTTP 403" in str(e) or "HTTP 404" in str(e):
                continue  # the quarter's directory does not exist yet
            raise
        for item in listing.get("directory", {}).get("item", []):
            name = str(item.get("name", ""))
            if name.startswith("master.") and name.endswith(".idx"):
                stamp = name.removeprefix("master.").removesuffix(".idx")
                if len(stamp) == 8 and stamp.isdigit():
                    out.add(date(int(stamp[:4]), int(stamp[4:6]), int(stamp[6:])))
    return out


def new_reports(
    source: SecData, days: Iterable[date], ciks: set[str]
) -> tuple[list[IndexEntry], list[date]]:
    """Periodic reports from ``ciks`` in the posted indexes among ``days``, and the days
    not posted yet (holidays among them)."""
    wanted = sorted(set(days))
    posted = published_days(source, wanted)
    out: list[IndexEntry] = []
    for day in wanted:
        if day not in posted:
            continue
        text = source.text(index_url(day))
        out.extend(
            e for e in parse_master_index(text) if e.cik in ciks and e.form in PERIODIC_FORMS
        )
    return out, [d for d in wanted if d not in posted]


def refresh(
    source: SecData, store: FactStore, ciks: set[str], end: date, days: int, since: date
) -> dict[str, int]:
    """Re-ingest every followed company with a recent periodic report whose facts are not
    stored. Returns counts."""
    ours = {cik10(c) for c in ciks}
    entries, unposted = new_reports(source, business_days(end, days), ours)
    stored = store.accessions_with_facts()
    pending = sorted({e.cik for e in entries if e.accn not in stored})
    for cik in pending:
        ingest_company(source, store, cik, since)
    return {"reports": len(entries), "companies": len(pending), "unposted_days": len(unposted)}
