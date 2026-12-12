"""The point-in-time guard: what a strategy may see at a decision time.

A strategy never touches a store directly. It gets a ``PointInTime`` view fixed to one
decision time (a session's close), and every read goes through the guard:

- asking for data dated after the decision session raises ``LookAheadError``;
- every row returned is checked, and one whose ``available_at`` is later than the
  decision time raises ``LookAheadError`` even if a store failed to filter it.

The stores already filter by ``available_at``; the guard is the second line of defence,
and the reason a deliberately leaky strategy fails loudly instead of quietly winning.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Protocol, TypeVar

from praxis import calendar
from praxis.fundamentals import CompanyFacts, Snapshot
from praxis.sectors import SectorHistory
from praxis.store.prices import Adjustment, Bar, CorporateAction
from praxis.timeutil import require_utc
from praxis.universe import CikMap, Universe


class LookAheadError(RuntimeError):
    """A read would have used information not available at the decision time."""


class _Timed(Protocol):
    @property
    def available_at(self) -> datetime: ...


T = TypeVar("T", bound=_Timed)


class PriceSource(Protocol):
    def bars(
        self, symbol: str, start: date, end: date, as_of: datetime, adjustment: Adjustment = ...
    ) -> list[Bar]: ...

    def actions(self, symbol: str, as_of: datetime) -> list[CorporateAction]: ...


@dataclass
class Guard:
    decision_time: datetime
    reads: int = 0

    def __post_init__(self) -> None:
        self.decision_time = require_utc(self.decision_time)

    def request(self, end: date, session: date) -> None:
        if end > session:
            raise LookAheadError(f"asked for data through {end} at the close of {session}")

    def rows(self, rows: Iterable[T]) -> list[T]:
        out = list(rows)
        self.reads += len(out)
        for r in out:
            if r.available_at > self.decision_time:
                raise LookAheadError(
                    f"{r!r} became available at {r.available_at}, after the decision "
                    f"time {self.decision_time}"
                )
        return out

    def time(self, available_at: datetime | None, what: str) -> None:
        if available_at is not None and available_at > self.decision_time:
            raise LookAheadError(f"{what} became available at {available_at}")


@dataclass
class Fundamentals:
    """Company facts for the CIKs in a universe, loaded once and read point in time."""

    ciks: CikMap
    facts: Mapping[str, CompanyFacts]
    sectors: Mapping[str, SectorHistory] = field(default_factory=dict)


class PointInTime:
    """Everything a strategy may read at the close of ``session``.

    The sources are kept private and read only through methods that fix the time, so a
    strategy has no supported way to reach later data.

    The decision session's own bar is visible at its close, but without volume, trade
    count or VWAP: daily totals from the data vendor include after-hours trades, which
    are not known until the evening.
    """

    def __init__(
        self,
        session: date,
        universe: Universe,
        prices: PriceSource,
        fundamentals: Fundamentals | None = None,
    ):
        self.session = session
        self._universe = universe
        self._prices = prices
        self._fundamentals = fundamentals
        self.guard = Guard(calendar.session_close(session))

    @property
    def decision_time(self) -> datetime:
        return self.guard.decision_time

    def members(self) -> frozenset[str]:
        return self._universe.members(self.session)

    def bars(
        self, symbol: str, start: date, end: date | None = None, adjustment: Adjustment = "split"
    ) -> list[Bar]:
        end = end or self.session
        self.guard.request(end, self.session)
        rows = self.guard.rows(
            self._prices.bars(symbol, start, end, self.decision_time, adjustment)
        )
        return [
            replace(b, volume=None, vwap=None, trade_count=None) if b.session == self.session else b
            for b in rows
        ]

    def history(self, symbol: str, sessions: int, adjustment: Adjustment = "split") -> list[Bar]:
        """The last ``sessions`` bars up to and including the decision session."""
        start = self.session
        for _ in range(sessions + 10):  # a little slack for missing bars
            if start <= calendar.CALENDAR_START:
                break
            start = calendar.previous_session(start)
        return self.bars(symbol, start, self.session, adjustment)[-sessions:]

    def actions(self, symbol: str) -> list[CorporateAction]:
        """Corporate actions for ``symbol`` known at the decision time."""
        return self.guard.rows(
            [
                a
                for a in self._prices.actions(symbol, self.decision_time)
                if a.ex_date <= self.session
            ]
        )

    def _company(self, ticker: str) -> str | None:
        if self._fundamentals is None:
            raise LookAheadError("no fundamentals were given to this view")
        return self._fundamentals.ciks.cik(ticker, self.session)

    def fundamentals_of(self, ticker: str) -> Snapshot | None:
        cik = self._company(ticker)
        assert self._fundamentals is not None
        company = self._fundamentals.facts.get(cik) if cik else None
        if company is None:
            return None
        snap = company.snapshot(self.decision_time)
        self.guard.time(snap.latest_available_at, f"fundamentals of {ticker}")
        return snap

    def sector(self, ticker: str) -> str | None:
        cik = self._company(ticker)
        assert self._fundamentals is not None
        history = self._fundamentals.sectors.get(cik) if cik else None
        return history.sector(self.decision_time) if history else None


def closes(bars: Sequence[Bar]) -> list[float]:
    return [b.close for b in bars]
