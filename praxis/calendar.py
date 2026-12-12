"""NYSE trading sessions, holidays and early closes.

A thin wrapper over ``exchange_calendars`` (calendar ``XNYS``) that speaks plain
``datetime.date`` for sessions and timezone-aware UTC ``datetime`` for times, so no pandas
types leak into the rest of Praxis.
"""

from __future__ import annotations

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


def _check(d: date) -> pd.Timestamp:
    if isinstance(d, datetime):
        raise TypeError("pass a date, not a datetime")
    cal = _nyse()
    ts = pd.Timestamp(d)
    if not cal.first_session <= ts <= cal.last_session:
        raise ValueError(
            f"{d} is outside the calendar's range "
            f"{cal.first_session.date()}..{cal.last_session.date()}"
        )
    return ts


def _to_utc(ts: pd.Timestamp) -> datetime:
    out: datetime = ts.to_pydatetime()
    return out.astimezone(UTC)


def is_session(d: date) -> bool:
    """True if the NYSE trades on ``d``."""
    return bool(_nyse().is_session(_check(d)))


def sessions(start: date, end: date) -> list[date]:
    """All sessions from ``start`` to ``end``, both inclusive."""
    if end < start:
        return []
    return [ts.date() for ts in _nyse().sessions_in_range(_check(start), _check(end))]


def session_on_or_after(d: date) -> date:
    """``d`` if it is a session, otherwise the next session."""
    result: date = _nyse().date_to_session(_check(d), direction="next").date()
    return result


def session_on_or_before(d: date) -> date:
    """``d`` if it is a session, otherwise the previous session."""
    result: date = _nyse().date_to_session(_check(d), direction="previous").date()
    return result


def next_session(d: date) -> date:
    """The first session strictly after ``d`` (``d`` need not be a session)."""
    ts = _check(d)
    cal = _nyse()
    if cal.is_session(ts):
        result: date = cal.next_session(ts).date()
        return result
    return session_on_or_after(d)


def previous_session(d: date) -> date:
    """The last session strictly before ``d`` (``d`` need not be a session)."""
    ts = _check(d)
    cal = _nyse()
    if cal.is_session(ts):
        result: date = cal.previous_session(ts).date()
        return result
    return session_on_or_before(d)


def _require_session(d: date) -> pd.Timestamp:
    ts = _check(d)
    if not _nyse().is_session(ts):
        raise ValueError(f"{d} is not an NYSE session")
    return ts


def session_open(d: date) -> datetime:
    """The session's opening time, in UTC."""
    return _to_utc(_nyse().session_open(_require_session(d)))


def session_close(d: date) -> datetime:
    """The session's closing time, in UTC (13:00 New York time on early-close days)."""
    return _to_utc(_nyse().session_close(_require_session(d)))


def is_early_close(d: date) -> bool:
    """True if the session closes before the regular 16:00 New York time."""
    ts = _require_session(d)
    return bool(ts in _nyse().early_closes)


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
