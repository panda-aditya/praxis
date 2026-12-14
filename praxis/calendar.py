"""NYSE trading sessions, holidays and early closes.

A thin wrapper over ``exchange_calendars`` (calendar ``XNYS``) that speaks plain
``datetime.date`` for sessions and timezone-aware UTC ``datetime`` for times, so no pandas
types leak into the rest of Praxis.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import cache
from typing import Any
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd

CALENDAR_START = date(2005, 1, 1)


NEW_YORK = ZoneInfo("America/New_York")


@cache
def _nyse() -> Any:
    return xcals.get_calendar("XNYS", start=CALENDAR_START.isoformat())


@dataclass(frozen=True)
class _Table:
    """Every session with its open and close, read once from the calendar. Lookups are
    a bisect or a dict access, which matters: backtests ask millions of times."""

    days: tuple[date, ...]
    index: dict[date, int]
    opens: dict[date, datetime]
    closes: dict[date, datetime]
    early: frozenset[date]


@cache
def _table() -> _Table:
    cal = _nyse()
    days = tuple(ts.date() for ts in cal.sessions)
    opens = {ts.date(): _to_utc(o) for ts, o in cal.opens.items()}
    closes = {ts.date(): _to_utc(c) for ts, c in cal.closes.items()}
    early = frozenset(ts.date() for ts in cal.early_closes if ts.date() in opens)
    return _Table(days, {d: i for i, d in enumerate(days)}, opens, closes, early)


def _check(d: date) -> _Table:
    if isinstance(d, datetime):
        raise TypeError("pass a date, not a datetime")
    t = _table()
    if not t.days[0] <= d <= t.days[-1]:
        raise ValueError(f"{d} is outside the calendar's range {t.days[0]}..{t.days[-1]}")
    return t


def _to_utc(ts: pd.Timestamp) -> datetime:
    out: datetime = ts.to_pydatetime()
    return out.astimezone(UTC)


def covered() -> tuple[date, date]:
    """The first and last sessions the calendar knows."""
    t = _table()
    return t.days[0], t.days[-1]


def is_session(d: date) -> bool:
    """True if the NYSE trades on ``d``."""
    return d in _check(d).index


def sessions(start: date, end: date) -> list[date]:
    """All sessions from ``start`` to ``end``, both inclusive."""
    if end < start:
        return []
    t = _check(start)
    _check(end)
    return list(t.days[bisect_left(t.days, start) : bisect_right(t.days, end)])


def session_on_or_after(d: date) -> date:
    """``d`` if it is a session, otherwise the next session."""
    t = _check(d)
    return t.days[bisect_left(t.days, d)]


def session_on_or_before(d: date) -> date:
    """``d`` if it is a session, otherwise the previous session."""
    t = _check(d)
    return t.days[bisect_right(t.days, d) - 1]


def next_session(d: date) -> date:
    """The first session strictly after ``d`` (``d`` need not be a session)."""
    t = _check(d)
    i = bisect_right(t.days, d)
    if i >= len(t.days):
        raise ValueError(f"no session after {d} in the calendar")
    return t.days[i]


def previous_session(d: date) -> date:
    """The last session strictly before ``d`` (``d`` need not be a session)."""
    t = _check(d)
    i = bisect_left(t.days, d) - 1
    if i < 0:
        raise ValueError(f"no session before {d} in the calendar")
    return t.days[i]


def sessions_before(d: date, n: int) -> date:
    """The session ``n`` sessions before ``d`` (``d`` itself if ``n`` is 0 and ``d`` is a
    session), clamped to the calendar's first session."""
    t = _check(d)
    i = bisect_right(t.days, d) - 1 - n
    return t.days[max(i, 0)]


def _require_session(d: date) -> _Table:
    t = _check(d)
    if d not in t.index:
        raise ValueError(f"{d} is not an NYSE session")
    return t


def session_open(d: date) -> datetime:
    """The session's opening time, in UTC."""
    return _require_session(d).opens[d]


def session_close(d: date) -> datetime:
    """The session's closing time, in UTC (13:00 New York time on early-close days)."""
    return _require_session(d).closes[d]


def is_early_close(d: date) -> bool:
    """True if the session closes before the regular 16:00 New York time."""
    return d in _require_session(d).early


def first_close_after(ts: datetime) -> datetime:
    """The first session close strictly after ``ts`` (a timezone-aware time).

    This is the single rule for when a filing becomes usable. Information released at
    ``ts`` is visible to decisions taken at this close, so orders based on it fill at
    the next session's open:

    - released before a session's close: usable from the next session;
    - released at or after the close (16:00 New York time, 13:00 on early-close days),
      or on a non-trading day: usable from the session after next.
    """
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise ValueError(f"naive datetime {ts!r}")
    ny_date = ts.astimezone(NEW_YORK).date()
    s = session_on_or_after(ny_date)
    close = session_close(s)
    return close if close > ts else session_close(next_session(s))
