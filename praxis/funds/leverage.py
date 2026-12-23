"""Which funds must trade when an index moves, and by how much.

A fund that promises ``L`` times an index's daily return has to trade
``assets * (L**2 - L) * index return`` at the end of the day to reset its exposure.

``leverage.csv`` holds each fund's multiple and index with the dates they applied, because
issuers change fund objectives. (The ICE Semiconductor index was only renamed, on 3 November
2023.) ``jobs/check_leverage.py`` compares every row with the
fund's own prospectuses. A day outside a fund's rows raises instead of guessing.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from functools import cache
from itertools import pairwise
from pathlib import Path

TABLE = Path(__file__).with_name("leverage.csv")


class NoTermsError(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class Terms:
    """One fund's objective over ``start`` to ``end`` (both inclusive; no end: still so)."""

    ticker: str
    issuer: str
    cik: str
    series_id: str
    index: str
    traded: str  # the ETF traded against this index; empty when none is
    leverage: int
    start: date
    end: date | None

    def covers(self, day: date) -> bool:
        return self.start <= day and (self.end is None or day <= self.end)


def multiplier(leverage: int) -> int:
    """Dollars traded per dollar of assets for a 100% index move: ``L**2 - L``."""
    return leverage * leverage - leverage


def parse_table(text: str) -> tuple[Terms, ...]:
    out = []
    for r in csv.DictReader(text.splitlines()):
        t = Terms(
            ticker=r["ticker"],
            issuer=r["issuer"],
            cik=r["cik"],
            series_id=r["series_id"],
            index=r["index"],
            traded=r["traded"],
            leverage=int(r["leverage"]),
            start=date.fromisoformat(r["start"]),
            end=date.fromisoformat(r["end"]) if r["end"] else None,
        )
        if t.leverage in (0, 1) or (t.end is not None and t.end < t.start):
            raise ValueError(f"bad row {t}")
        out.append(t)
    by_ticker: dict[str, list[Terms]] = {}
    for t in out:
        by_ticker.setdefault(t.ticker, []).append(t)
    for ticker, rows in by_ticker.items():
        rows.sort(key=lambda t: t.start)
        for a, b in pairwise(rows):
            if a.end is None or a.end >= b.start:
                raise ValueError(f"{ticker}: overlapping rows from {a.start} and {b.start}")
    return tuple(out)


@cache
def table() -> tuple[Terms, ...]:
    return parse_table(TABLE.read_text(encoding="utf-8"))


def tickers(issuer: str) -> list[str]:
    return sorted({t.ticker for t in table() if t.issuer == issuer})


def terms_on(ticker: str, day: date) -> Terms:
    for t in table():
        if t.ticker == ticker and t.covers(day):
            return t
    raise NoTermsError(f"no leverage recorded for {ticker} on {day}")


def funds_for(traded: str, day: date, issuers: frozenset[str]) -> list[Terms]:
    """The funds from ``issuers`` that trade against ``traded``'s index on ``day``."""
    out = [t for t in table() if t.traded == traded and t.issuer in issuers and t.covers(day)]
    if not out:
        raise NoTermsError(f"no funds recorded for {traded} on {day}")
    return sorted(out, key=lambda t: t.ticker)
