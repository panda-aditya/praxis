"""8-K results releases (Item 2.02) from EDGAR's submissions index, with acceptance times.

P12a's earnings-event sleeve needs, for each company and quarter, the first 8-K reporting
results of operations, and exactly when it became public. The submissions index lists every
8-K with its items (``"2.02,9.01"``) and ``acceptanceDateTime`` (UTC), the same source and
time convention as the periodic filings in ``praxis.ingest.sec_facts``.

Only original 8-Ks are kept: an amendment (8-K/A) is not the first news of the results. A
release is usable from the first session close after acceptance.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from praxis import calendar
from praxis.ingest.sec_facts import DATA_URL, SecData, _acceptance, cik10
from praxis.store.facts import AcceptanceSource, assumed_acceptance
from praxis.timeutil import from_iso, to_iso

RESULTS_ITEM = "2.02"


@dataclass(frozen=True, slots=True)
class Release:
    accn: str
    cik: str
    form: str
    filed: date
    items: str
    accepted_at: datetime
    acceptance_source: AcceptanceSource

    @property
    def available_at(self) -> datetime:
        return calendar.first_close_after(self.accepted_at)


def releases_from_submissions(
    cik: str, pages: Iterable[dict[str, Any]], since: date
) -> list[Release]:
    """Original 8-Ks carrying Item 2.02, from submissions index pages."""
    out: dict[str, Release] = {}
    for page in pages:
        cols = page.get("filings", {}).get("recent", page)
        n = len(cols.get("accessionNumber", []))
        items_col = cols.get("items", [""] * n)
        accepted_col = cols.get("acceptanceDateTime", [None] * n)
        for i in range(n):
            if cols["form"][i] != "8-K":
                continue
            items = items_col[i] or ""
            if RESULTS_ITEM not in [x.strip() for x in items.split(",")]:
                continue
            filed = date.fromisoformat(cols["filingDate"][i])
            if filed < since:
                continue
            accepted = _acceptance(accepted_col[i])
            accn = cols["accessionNumber"][i]
            out[accn] = Release(
                accn=accn,
                cik=cik,
                form="8-K",
                filed=filed,
                items=items,
                accepted_at=accepted or assumed_acceptance(filed),
                acceptance_source="edgar" if accepted else "filed_date",
            )
    return sorted(out.values(), key=lambda r: (r.accepted_at, r.accn))


def fetch_releases(source: SecData, cik: str, since: date) -> list[Release]:
    cik = cik10(cik)
    main = source.json(f"{DATA_URL}/submissions/CIK{cik}.json")
    pages = [main]
    for extra in main.get("filings", {}).get("files", []):
        if date.fromisoformat(extra["filingTo"]) >= since:
            pages.append(source.json(f"{DATA_URL}/submissions/{extra['name']}"))
    return releases_from_submissions(cik, pages, since)


class ReleaseStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def write(self, releases: Iterable[Release], ingested_at: datetime) -> int:
        """Insert releases not stored yet; a stored release is never changed."""
        rows = [
            (r.accn, r.cik, r.form, r.filed.isoformat(), r.items, to_iso(r.accepted_at),
             r.acceptance_source, to_iso(r.available_at), to_iso(ingested_at))
            for r in releases
        ]  # fmt: skip
        with self.conn:
            before = self.conn.total_changes
            self.conn.executemany(
                "INSERT OR IGNORE INTO results_releases VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
            )
            return self.conn.total_changes - before

    def ciks(self) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT DISTINCT cik FROM results_releases")}

    def all(self) -> list[Release]:
        """Every stored release, in order of acceptance. Research reads them through
        ``available_at``, which each carries."""
        rows = self.conn.execute(
            """SELECT accn, cik, form, filed, items, accepted_at, acceptance_source
               FROM results_releases ORDER BY accepted_at, accn"""
        )
        return [
            Release(r[0], r[1], r[2], date.fromisoformat(r[3]), r[4], from_iso(r[5]), r[6])
            for r in rows
        ]
