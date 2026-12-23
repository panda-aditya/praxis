"""One fund's size at one close, and the checks on a run of them."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from praxis import calendar

# How a version's availability is known. ``observed``: an earlier copy of the file didn't have
# it, so it is taken as public only from the fetch that first showed it. ``assumed``: it was
# already in the first saved copy, so nothing shows when it appeared.
AvailabilitySource = Literal["observed", "assumed"]


@dataclass(frozen=True, slots=True)
class FundDay:
    ticker: str
    session: date  # the close these values describe
    nav: float
    shares: float
    assets: float
    source: str


@dataclass(frozen=True, slots=True)
class FundVersion:
    """One fund day as a saved file stated it. A later correction is another version."""

    day: FundDay
    seen_at: datetime  # when the first copy showing it was fetched: proof it was public
    availability_source: AvailabilitySource

    def available_at(self, assumed_lag: int) -> datetime:
        return available_from(self.day.session, self.seen_at, self.availability_source, assumed_lag)


def available_from(
    session: date, seen_at: datetime, how: AvailabilitySource, assumed_lag: int
) -> datetime:
    """When a value may first be used. An observed one: from the fetch that showed it. An
    assumed one: from the open ``assumed_lag`` sessions after its close, or from the fetch
    if that was earlier."""
    if assumed_lag < 1:
        raise ValueError("a close's assets can't be public before the next session's open")
    if how == "observed":
        return seen_at
    day = session
    for _ in range(assumed_lag):
        day = calendar.next_session(day)
    return min(seen_at, calendar.session_open(day))


def same_assets(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-9 * max(abs(a), abs(b))


def assets_error(day: FundDay) -> float:
    """How far stated assets are from NAV times shares, as a fraction of stated assets."""
    return abs(day.nav * day.shares - day.assets) / day.assets


def missing_sessions(days: Sequence[date], start: date, end: date) -> list[list[date]]:
    """Runs of consecutive sessions from ``start`` to ``end`` with no row."""
    have = set(days)
    runs: list[list[date]] = []
    previous_missing = False
    for s in calendar.sessions(start, end):
        missing = s not in have
        if missing and previous_missing:
            runs[-1].append(s)
        elif missing:
            runs.append([s])
        previous_missing = missing
    return runs
