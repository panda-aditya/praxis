"""SEC filings and XBRL facts, stored with the time each became usable.

A filing's ``available_at`` is the first session close after EDGAR accepted it
(``praxis.calendar.first_close_after``). Each fact carries its filing's ``available_at``,
and every read takes a decision time and returns only rows available by then, so later
filings (including restatements) can't reach an earlier decision.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Literal

from praxis import calendar
from praxis.timeutil import from_iso, to_iso

AcceptanceSource = Literal["edgar", "filed_date"]

# EDGAR gives a filing the next business day's date when it is accepted after 17:30
# New York time, so a filing dated D was accepted no later than 17:30 on D. With no
# acceptance time on record, Praxis assumes that latest possible time.
_LATEST_SAME_DAY_ACCEPTANCE = time(17, 30)


@dataclass(frozen=True, slots=True)
class Filing:
    accn: str
    cik: str
    form: str
    filed: date
    report_date: date | None
    accepted_at: datetime
    acceptance_source: AcceptanceSource
    sic: int | None = None

    @property
    def available_at(self) -> datetime:
        return calendar.first_close_after(self.accepted_at)


@dataclass(frozen=True, slots=True)
class Fact:
    namespace: str
    tag: str
    unit: str
    start: date | None  # None for instant (balance-sheet) facts
    end: date
    val: float
    fy: int | None
    fp: str | None
    form: str
    filed: date
    accn: str
    available_at: datetime

    @property
    def days(self) -> int | None:
        return (self.end - self.start).days if self.start else None


def assumed_acceptance(filed: date) -> datetime:
    """The latest time a filing dated ``filed`` can have been accepted, in UTC."""
    return datetime.combine(filed, _LATEST_SAME_DAY_ACCEPTANCE, calendar.NEW_YORK).astimezone(UTC)


class FactStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    # --- writes ---------------------------------------------------------------------

    def write_filings(self, filings: Iterable[Filing], ingested_at: datetime) -> int:
        stamp = to_iso(ingested_at)
        rows = [
            (
                f.accn,
                f.cik,
                f.form,
                f.filed.isoformat(),
                f.report_date.isoformat() if f.report_date else None,
                to_iso(f.accepted_at),
                f.acceptance_source,
                to_iso(f.available_at),
                f.sic,
                stamp,
            )
            for f in filings
        ]
        with self.conn:
            self.conn.executemany(
                "INSERT INTO sec_filings VALUES (?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT (accn) DO UPDATE SET sic = COALESCE(excluded.sic, sic)",
                rows,
            )
        return len(rows)

    def write_facts(self, cik: str, facts: Iterable[Fact]) -> int:
        rows = [
            (
                cik,
                f.namespace,
                f.tag,
                f.unit,
                f.start.isoformat() if f.start else "",
                f.end.isoformat(),
                f.val,
                f.fy,
                f.fp,
                f.form,
                f.filed.isoformat(),
                f.accn,
                to_iso(f.available_at),
            )
            for f in facts
        ]
        with self.conn:
            self.conn.executemany(
                "INSERT OR REPLACE INTO sec_facts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows
            )
        return len(rows)

    # --- reads ----------------------------------------------------------------------

    def facts(self, cik: str, as_of: datetime | None = None) -> list[Fact]:
        """Facts for ``cik`` available at ``as_of`` (all of them if None), oldest first.

        Passing None is for building in-memory views that filter by time themselves
        (``praxis.fundamentals.CompanyFacts``); point-in-time code passes a decision time.
        """
        sql = (
            "SELECT namespace, tag, unit, start, end, val, fy, fp, form, filed, accn, "
            "available_at FROM sec_facts WHERE cik = ?"
        )
        args: tuple[str, ...] = (cik,)
        if as_of is not None:
            sql += " AND available_at <= ?"
            args = (cik, to_iso(as_of))
        rows = self.conn.execute(sql + " ORDER BY available_at, accn, tag", args).fetchall()
        # A company's facts repeat the same few tags, units, filings and dates thousands of
        # times; sharing one object per distinct value keeps a full in-memory load small.
        texts: dict[str, str] = {}
        days: dict[str, date] = {}
        moments: dict[str, datetime] = {}

        def text(x: str) -> str:
            return texts.setdefault(x, x)

        def day(x: str) -> date:
            if x not in days:
                days[x] = date.fromisoformat(x)
            return days[x]

        def moment(x: str) -> datetime:
            if x not in moments:
                moments[x] = from_iso(x)
            return moments[x]

        return [
            Fact(
                namespace=text(r[0]),
                tag=text(r[1]),
                unit=text(r[2]),
                start=day(r[3]) if r[3] else None,
                end=day(r[4]),
                val=float(r[5]),
                fy=r[6],
                fp=None if r[7] is None else text(r[7]),
                form=text(r[8]),
                filed=day(r[9]),
                accn=text(r[10]),
                available_at=moment(r[11]),
            )
            for r in rows
        ]

    def filings(self, cik: str, as_of: datetime | None = None) -> list[Filing]:
        sql = (
            "SELECT accn, cik, form, filed, report_date, accepted_at, acceptance_source, sic "
            "FROM sec_filings WHERE cik = ?"
        )
        args: tuple[str, ...] = (cik,)
        if as_of is not None:
            sql += " AND available_at <= ?"
            args = (cik, to_iso(as_of))
        rows = self.conn.execute(sql + " ORDER BY available_at, accn", args).fetchall()
        return [
            Filing(
                accn=r[0],
                cik=r[1],
                form=r[2],
                filed=date.fromisoformat(r[3]),
                report_date=date.fromisoformat(r[4]) if r[4] else None,
                accepted_at=from_iso(r[5]),
                acceptance_source=r[6],
                sic=r[7],
            )
            for r in rows
        ]

    def sic_history(self, cik: str) -> list[tuple[datetime, int]]:
        """(available_at, SIC code) for every filing with a known SIC, in the order they became
        usable (acceptance order within one close)."""
        rows = self.conn.execute(
            "SELECT available_at, sic FROM sec_filings WHERE cik = ? AND sic IS NOT NULL "
            "ORDER BY available_at, accepted_at, accn",
            (cik,),
        )
        return [(from_iso(r[0]), int(r[1])) for r in rows]

    def accessions_with_facts(self) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT DISTINCT accn FROM sec_facts")}

    def stored_sics(self, cik: str) -> dict[str, int]:
        """SIC codes already read from filing headers, by accession number."""
        rows = self.conn.execute(
            "SELECT accn, sic FROM sec_filings WHERE cik = ? AND sic IS NOT NULL", (cik,)
        )
        return {str(a): int(s) for a, s in rows}

    def ciks(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT DISTINCT cik FROM sec_filings")]
