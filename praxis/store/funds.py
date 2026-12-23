"""Fund assets as they were known at a given time.

Every read takes the decision time. Asking for a value that wasn't public yet raises
:class:`LookAheadError`; it is never returned, skipped or replaced by an older one silently.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import date, datetime

from praxis.funds.fund_day import FundVersion, available_from
from praxis.funds.nport import FundReport
from praxis.timeutil import from_iso, to_iso


class LookAheadError(RuntimeError):
    pass


class MissingFundDataError(LookupError):
    pass


class FundStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def replace_days(self, versions: Iterable[FundVersion]) -> int:
        """Store the versions a replay of the saved copies gave, in place of the last
        replay's. The copies are never edited, so this only ever adds to the history: if a
        stored version would change or vanish, it raises and nothing is written."""
        rows: list[tuple[object, ...]] = []
        count: dict[tuple[str, str], int] = {}
        for v in versions:
            key = (v.day.ticker, v.day.session.isoformat())
            count[key] = count.get(key, 0) + 1
            rows.append(
                (*key, count[key], v.day.nav, v.day.shares, v.day.assets, v.day.source,
                 to_iso(v.available_at(1)), v.availability_source, to_iso(v.seen_at))
            )  # fmt: skip
        with self.conn:
            lost = set(self.conn.execute("SELECT * FROM fund_days")) - set(rows)
            if lost:
                raise ValueError(f"{len(lost)} stored fund days would change, one is {min(lost)}")
            before = self.conn.execute("SELECT count(*) FROM fund_days").fetchone()[0]
            self.conn.execute("DELETE FROM fund_days")
            self.conn.executemany("INSERT INTO fund_days VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
        return len(rows) - int(before)

    def write_reports(self, reports: Iterable[FundReport], ingested_at: datetime) -> int:
        """Add filings and return how many were new. A filing never changes, so a different
        version of one is an error."""
        stamp = to_iso(ingested_at)
        added = 0
        with self.conn:
            for r in reports:
                row = (r.accession, r.ticker, r.series_id, r.form, r.report_date.isoformat(),
                       r.net_assets, to_iso(r.available_at))  # fmt: skip
                old = self.conn.execute(
                    "SELECT accession, ticker, series_id, form, report_date, net_assets, "
                    "available_at FROM fund_reports WHERE accession = ?",
                    (r.accession,),
                ).fetchone()
                if old is None:
                    added += 1
                    self.conn.execute(
                        "INSERT INTO fund_reports VALUES (?,?,?,?,?,?,?,?)", (*row, stamp)
                    )
                elif tuple(old) != row:
                    raise ValueError(f"filing {r.accession} differs from the stored one")
        return added

    def assets(self, ticker: str, session: date, at: datetime, *, assumed_lag: int) -> float:
        """The fund's assets at ``session``'s close, as known at ``at``: the newest version
        public by then.

        ``assumed_lag`` is how many sessions after its close a row counts as public when no
        saved copy shows when it appeared. It has no default, because it is the study's
        choice between yesterday's assets (1) and the day before's (2)."""
        rows = self.conn.execute(
            "SELECT assets, availability_source, seen_at FROM fund_days "
            "WHERE ticker = ? AND session = ? ORDER BY version DESC",
            (ticker, session.isoformat()),
        ).fetchall()
        if not rows:
            raise MissingFundDataError(f"no assets for {ticker} at the {session} close")
        now = from_iso(to_iso(at))
        public = [available_from(session, from_iso(r[2]), r[1], assumed_lag) for r in rows]
        for row, since in zip(rows, public, strict=True):
            if since <= now:
                return float(row[0])
        raise LookAheadError(
            f"{ticker} assets for {session} were public at {to_iso(min(public))}, "
            f"not at {to_iso(at)}"
        )

    def latest_report(self, ticker: str, at: datetime) -> FundReport:
        """The filing for the latest date among those EDGAR had accepted by ``at``; the
        last accepted one if it was amended."""
        row = self.conn.execute(
            "SELECT accession, ticker, series_id, form, report_date, net_assets, available_at "
            "FROM fund_reports WHERE ticker = ? AND available_at <= ? "
            "ORDER BY report_date DESC, available_at DESC, accession DESC LIMIT 1",
            (ticker, to_iso(at)),
        ).fetchone()
        if row is None:
            raise MissingFundDataError(f"no filing for {ticker} was public at {to_iso(at)}")
        return FundReport(
            accession=row[0],
            ticker=row[1],
            series_id=row[2],
            form=row[3],
            report_date=date.fromisoformat(row[4]),
            net_assets=float(row[5]),
            available_at=from_iso(row[6]),
        )

    def accessions(self) -> frozenset[str]:
        return frozenset(r[0] for r in self.conn.execute("SELECT accession FROM fund_reports"))

    def sessions(self, ticker: str) -> list[date]:
        rows = self.conn.execute(
            "SELECT DISTINCT session FROM fund_days WHERE ticker = ? ORDER BY session", (ticker,)
        )
        return [date.fromisoformat(r[0]) for r in rows]
