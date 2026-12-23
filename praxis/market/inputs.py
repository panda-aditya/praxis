"""One fingerprint for every stored input of the study, so a result can be tied to the data
that was checked."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import date, timedelta

from praxis import holdout, market
from praxis.market.minutes import MinuteStore, digest

# Everything the signal and the outcomes read, without when it was downloaded.
_QUERIES = (
    "SELECT symbol, session, open, high, low, close, volume, available_at FROM bars "
    "WHERE session BETWEEN :first AND :last ORDER BY symbol, session",
    "SELECT symbol, session, price, size, exchange, available_at FROM opening_auctions "
    "WHERE session BETWEEN :first AND :last ORDER BY symbol, session",
    "SELECT symbol, session, price, size, exchange, available_at FROM closing_auctions "
    "WHERE session BETWEEN :first AND :last ORDER BY symbol, session",
    "SELECT id, symbol, kind, ex_date, ratio, cash, available_at FROM corporate_actions "
    "WHERE ex_date BETWEEN :first AND :last ORDER BY id",
    "SELECT ticker, session, version, assets, availability_source, seen_at FROM fund_days "
    "WHERE session BETWEEN :before AND :last ORDER BY ticker, session, version",
    "SELECT accession, ticker, report_date, net_assets, available_at FROM fund_reports "
    "WHERE report_date <= :last ORDER BY accession",
)


def fingerprint(conn: sqlite3.Connection, minutes: MinuteStore, first: date, last: date) -> str:
    holdout.check(last)
    h = hashlib.sha256()
    span = {"first": first.isoformat(), "last": last.isoformat(),
            "before": (first - timedelta(days=14)).isoformat()}  # fmt: skip
    for query in _QUERIES:
        for row in conn.execute(query, span):
            h.update(repr(row).encode())
        h.update(b"|")
    for symbol in market.MINUTE_SYMBOLS:
        for year in range(first.year, last.year + 1):
            h.update(f"{symbol}{year}{digest(minutes.year(symbol, year))}".encode())
    return h.hexdigest()
