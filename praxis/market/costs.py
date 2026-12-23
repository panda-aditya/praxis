"""Trading costs measured from quotes, fixed before any strategy result is read.

On every tenth session of 2016-2023 the bid-ask spread is averaged over the first ten seconds
after 15:31 New York time (29 minutes before the close), when the pressure trade enters.

Round-trip cost, in basis points of the traded value:

    the mean sampled spread for that ETF and year + ``EXTRA_BP``

A trade that crosses the spread once pays half of it, and an exit in the closing auction
pays none, so charging the whole spread already leaves room. ``EXTRA_BP`` covers slippage
between the decision and the fill, and the exchange and regulatory fees on a sale.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from praxis import calendar, holdout
from praxis.market import DEVELOPMENT
from praxis.timeutil import to_iso

EVERY = 10  # sessions between samples
WINDOW = timedelta(seconds=10)
EXTRA_BP = 1.0


@dataclass(frozen=True, slots=True)
class SpreadSample:
    symbol: str
    session: date
    quotes: int
    spread_bp: float
    mid: float
    available_at: datetime


def sample_sessions(start: date, end: date) -> list[date]:
    return calendar.sessions(start, end)[::EVERY]


def entry_time(session: date) -> datetime:
    """One minute after the signal: 15:31, or 12:31 on an early-close day."""
    return calendar.session_close(session) - timedelta(minutes=29)


def _time(text: str) -> datetime:
    stamp, _, rest = text.replace("Z", "").partition(".")
    return datetime.fromisoformat(f"{stamp}.{(rest + '000000')[:6]}").replace(tzinfo=UTC)


def measure(symbol: str, session: date, rows: Iterable[Mapping[str, Any]]) -> SpreadSample | None:
    """The time-weighted spread over the window, from the first usable quote in it. A quote
    counts until the next one; one-sided and crossed quotes don't count at all."""
    start, end = entry_time(session), entry_time(session) + WINDOW
    quotes = [
        (_time(str(r["t"])), float(r["bp"]), float(r["ap"]))
        for r in rows
        if float(r["bp"]) > 0 and float(r["ap"]) >= float(r["bp"])
    ]
    quotes = [q for q in quotes if start <= q[0] < end]
    if not quotes:
        return None
    total = weight = 0.0
    for (t, bid, ask), later in zip(quotes, [*(q[0] for q in quotes[1:]), end], strict=True):
        seconds = (later - t).total_seconds()
        total += seconds * (ask - bid) / ((ask + bid) / 2) * 1e4
        weight += seconds
    if weight <= 0:
        return None
    _, bid, ask = quotes[0]
    return SpreadSample(symbol, session, len(quotes), total / weight, (ask + bid) / 2, end)


def write(conn: sqlite3.Connection, samples: Iterable[SpreadSample], at: datetime) -> None:
    rows = []
    for s in samples:
        holdout.check(s.session, s.symbol)
        rows.append((s.symbol, s.session.isoformat(), s.quotes, s.spread_bp, s.mid,
                     to_iso(s.available_at), to_iso(at)))  # fmt: skip
    with conn:
        conn.executemany("INSERT OR IGNORE INTO spread_samples VALUES (?,?,?,?,?,?,?)", rows)


def yearly_spreads(conn: sqlite3.Connection) -> dict[str, dict[int, tuple[float, int]]]:
    """Each symbol's mean sampled spread by year, in basis points, and the sample count.
    Development years only, whatever the table holds."""
    found: dict[str, dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
    for symbol, session, bp in conn.execute(
        "SELECT symbol, session, spread_bp FROM spread_samples WHERE session BETWEEN ? AND ? "
        "ORDER BY symbol, session",
        [d.isoformat() for d in DEVELOPMENT],
    ):
        found[symbol][int(session[:4])].append(float(bp))
    return {s: {y: (sum(v) / len(v), len(v)) for y, v in years.items()}
            for s, years in found.items()}  # fmt: skip


def round_trip_bp(spread_bp: float) -> float:
    return spread_bp + EXTRA_BP
