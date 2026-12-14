"""The point-in-time guard: what a strategy may see at a decision time.

A strategy never touches a store directly. It gets a ``PointInTime`` view fixed to one
decision time (a session's close), and every read goes through the guard:

- asking for data dated after the decision session raises ``LookAheadError``;
- every row returned is checked, and one whose ``available_at`` is later than the
  decision time raises ``LookAheadError`` even if a store failed to filter it.

The stores already filter by ``available_at``; the guard is the second line of defence,
and the reason a deliberately leaky strategy fails loudly instead of quietly winning.

Price history follows the company, not the ticker: over a ticker change known by the
decision, earlier sessions come from the earlier ticker (whose own later history, if the
ticker passed to another security, is never mixed in), joined raw and adjusted once.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Protocol, TypeVar

from praxis import calendar
from praxis.fundamentals import CompanyFacts, Snapshot
from praxis.sectors import SectorHistory
from praxis.store.prices import Adjustment, Bar, CorporateAction, adjust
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

    @property
    def has_fundamentals(self) -> bool:
        return self._fundamentals is not None

    def members(self) -> frozenset[str]:
        return self._universe.members(self.session)

    def ticker_now(self, ticker: str, on: date) -> str:
        """The ticker, at this decision, of the stock that traded as ``ticker`` on ``on``."""
        return self._universe.latest_ticker(ticker, on, until=self.session)

    def bars(
        self, symbol: str, start: date, end: date | None = None, adjustment: Adjustment = "split"
    ) -> list[Bar]:
        end = end or self.session
        self.guard.request(end, self.session)
        pieces = self._universe.ticker_history(symbol, start, end, self.session)
        if not pieces:
            return []  # the window predates the stock's use of this ticker
        if len(pieces) == 1 and pieces[0][0] == symbol and pieces[0][1] <= start:
            found = self._prices.bars(symbol, start, end, self.decision_time, adjustment)
        else:
            found = self._across_renames(symbol, start, end, adjustment)
        rows = self.guard.rows(found)
        return [
            replace(b, volume=None, vwap=None, trade_count=None) if b.session == self.session else b
            for b in rows
        ]

    def _across_renames(
        self, symbol: str, start: date, end: date, adjustment: Adjustment
    ) -> list[Bar]:
        t = self.decision_time
        # Every ticker the stock has had up to the decision, each with its own dates: its
        # actions in that span adjust the whole joined history, and dividends need the
        # close before them, which may fall before ``start`` or under an earlier ticker.
        chain = self._universe.ticker_history(symbol, date.min, self.session, self.session)
        raw = [
            replace(b, symbol=symbol)
            for ticker, lo, hi in chain
            if lo <= end and hi >= start
            for b in self._prices.bars(ticker, max(lo, start), min(hi, end), t, "raw")
        ]
        if adjustment == "raw" or not raw:
            return raw
        # An earlier ticker's actions run through the day of the change: one filed under
        # the old ticker on that day (a spin-off on the day of a new name) is this stock's.
        upto = [chain[k + 1][1] if k + 1 < len(chain) else hi for k, (_, _, hi) in enumerate(chain)]
        actions = self.guard.rows(
            replace(a, symbol=symbol)
            for (ticker, lo, _), last in zip(chain, upto, strict=True)
            for a in self._prices.actions(ticker, t)
            if lo <= a.ex_date <= last and (adjustment == "total" or a.kind == "split")
        )

        def close_before(ex: date) -> float | None:
            for ticker, lo, hi in reversed(chain):
                if lo < ex:
                    last = min(hi, ex - timedelta(days=1))
                    found = self._prices.bars(ticker, max(lo, ex - timedelta(days=15)), last,
                                              t, "raw")  # fmt: skip
                    return found[-1].close if found else None
            return None

        return adjust(raw, actions, close_before)

    def history(self, symbol: str, sessions: int, adjustment: Adjustment = "split") -> list[Bar]:
        """The last ``sessions`` bars up to and including the decision session."""
        start = calendar.sessions_before(self.session, sessions + 10)  # slack for gaps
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
