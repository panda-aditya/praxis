"""Closing-auction prices: the official close, and what a closing order fills at.

Only the listing exchange's auction counts. Other exchanges print small ones at other
prices, and those are ignored even on a day the listing exchange printed none, as on 20 March
2017, when NYSE Arca's closing auction failed. Such a day has no official close here.

Known from the print's own time: normally just after the close, but hours later on 12 August
2019, when the consolidated tape broke.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from praxis import calendar, holdout
from praxis.ingest.alpaca_bars import AlpacaData
from praxis.timeutil import LookAheadError, from_iso, require_utc, to_iso

SOURCE = "alpaca:sip:auction"

# The listing exchange's codes, each from the date it applies. Nasdaq's is T or Q.
_LISTING: dict[str, tuple[tuple[date, str], ...]] = {
    **dict.fromkeys(("SPY", "IWM", "DIA", "XLP", "VIG", "MDY"), ((date(2016, 1, 1), "P"),)),
    **dict.fromkeys(("QQQ", "SOXX"), ((date(2016, 1, 1), "TQ"),)),
    "USMV": ((date(2016, 1, 1), "P"), (date(2017, 8, 2), "Z")),
}


def listing(symbol: str, session: date) -> str:
    return [codes for since, codes in _LISTING[symbol] if since <= session][-1]


@dataclass(frozen=True, slots=True)
class ClosingAuction:
    symbol: str
    session: date
    price: float
    size: float
    exchange: str
    available_at: datetime


class MissingCloseError(LookupError):
    pass


def parse(symbol: str, day: dict[str, Any]) -> ClosingAuction | None:
    session = date.fromisoformat(str(day["d"]))
    holdout.check(session, symbol)
    codes = listing(symbol, session)
    prints = [
        p
        for p in day.get("c") or []
        if p.get("c") == "6"
        and str(p.get("x") or "?") in codes
        and float(p.get("p") or 0) > 0
        and float(p.get("s") or 0) > 0
    ]
    if not prints or not calendar.is_session(session):
        return None
    p = max(prints, key=lambda p: (float(p["s"]), str(p.get("x", ""))))
    stamp, _, rest = str(p["t"]).replace("Z", "").partition(".")
    printed = datetime.fromisoformat(stamp).replace(tzinfo=UTC)
    if rest.strip("0"):
        printed += timedelta(seconds=1)  # stored times keep whole seconds: round up
    closes = calendar.session_close(session)
    same_day = printed.astimezone(calendar.NEW_YORK).date() == session
    if printed < closes - timedelta(seconds=1) or not same_day:
        raise ValueError(f"{symbol} {session}: a closing auction at {printed}")
    return ClosingAuction(
        symbol,
        session,
        float(p["p"]),
        float(p["s"]),
        str(p.get("x", "")),
        max(printed, closes),
    )


def fetch(data: AlpacaData, symbols: Sequence[str], start: date, end: date) -> list[ClosingAuction]:
    best: dict[tuple[str, date], ClosingAuction] = {}
    for symbol, day in data.auction_days(symbols, start, end):
        a = parse(symbol, day)
        # A day may be split across pages: keep its largest print.
        if a and ((symbol, a.session) not in best or a.size > best[symbol, a.session].size):
            best[symbol, a.session] = a
    return [best[k] for k in sorted(best)]


class ClosingStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        (last,) = conn.execute("SELECT MAX(session) FROM closing_auctions").fetchone()
        if last is not None:
            holdout.check(date.fromisoformat(last), "this store's closing auctions")

    def write(self, auctions: Iterable[ClosingAuction], ingested_at: datetime) -> int:
        """Add auctions and return how many were new. One that differs from the stored price
        raises: a result must not change because the vendor changed its history."""
        added = 0
        with self.conn:
            for a in auctions:
                holdout.check(a.session, a.symbol)
                row = (a.symbol, a.session.isoformat(), a.price, a.size, a.exchange, SOURCE,
                       to_iso(a.available_at))  # fmt: skip
                old = self.conn.execute(
                    "SELECT symbol, session, price, size, exchange, source, available_at "
                    "FROM closing_auctions WHERE symbol = ? AND session = ?",
                    row[:2],
                ).fetchone()
                if old is None:
                    self.conn.execute(
                        "INSERT INTO closing_auctions VALUES (?,?,?,?,?,?,?,?)",
                        (*row, to_iso(ingested_at)),
                    )
                    added += 1
                elif tuple(old) != row:
                    raise ValueError(f"the vendor changed {a.symbol} {a.session}: {old} to {row}")
        return added

    def get(self, symbol: str, session: date, at: datetime) -> ClosingAuction:
        """That session's closing auction, for a decision at ``at``."""
        holdout.check(session, symbol)
        if calendar.session_close(session) > require_utc(at):
            raise LookAheadError(f"{symbol}: the close of {session} isn't known at {at}")
        r = self.conn.execute(
            "SELECT price, size, exchange, available_at FROM closing_auctions "
            "WHERE symbol = ? AND session = ?",
            (symbol, session.isoformat()),
        ).fetchone()
        if r is None:
            raise MissingCloseError(f"no closing auction for {symbol} on {session}")
        known = from_iso(str(r[3]))
        if known > at:
            raise LookAheadError(f"{symbol}: the close of {session} is known only from {known}")
        return ClosingAuction(symbol, session, float(r[0]), float(r[1]), str(r[2]), known)

    def all(self, symbol: str) -> dict[date, ClosingAuction]:
        """Every stored auction, with no regard to the decision time: for checks and for
        outcomes, never for a signal."""
        rows = self.conn.execute(
            "SELECT session, price, size, exchange, available_at FROM closing_auctions "
            "WHERE symbol = ? ORDER BY session",
            (symbol,),
        ).fetchall()
        return {
            (d := date.fromisoformat(r[0])): ClosingAuction(
                symbol, d, float(r[1]), float(r[2]), str(r[3]), from_iso(str(r[4]))
            )
            for r in rows
        }


def log_gap(a: float, b: float) -> float:
    """The gap between two prices in basis points."""
    return abs(math.log(a / b)) * 1e4
