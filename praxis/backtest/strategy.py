"""The strategy interface, shared by the backtester and live trading.

At each rebalance a strategy sees a ``PointInTime`` view fixed to that session's close and
the current book, and returns target weights: signed fractions of equity (negative for
shorts). Anything it leaves out is closed. Orders are worked out by the caller, so the
same strategy object runs unchanged in a backtest and in the live job.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Literal, Protocol

from praxis.backtest.pit import PointInTime

Schedule = Literal["daily", "weekly", "monthly"]


@dataclass(frozen=True)
class Book:
    """Holdings at a decision time, valued at that close."""

    cash: float
    shares: Mapping[str, float]
    prices: Mapping[str, float]

    @property
    def equity(self) -> float:
        return self.cash + sum(q * self.prices[s] for s, q in self.shares.items())

    def weight(self, symbol: str) -> float:
        e = self.equity
        return self.shares.get(symbol, 0.0) * self.prices.get(symbol, 0.0) / e if e else 0.0


class Strategy(Protocol):
    name: str

    def target_weights(self, pit: PointInTime, book: Book) -> Mapping[str, float]: ...


def is_rebalance(session: date, next_session: date | None, schedule: Schedule) -> bool:
    """Daily: every session. Weekly and monthly: the last session of the week or month."""
    if schedule == "daily" or next_session is None:
        return True
    if schedule == "weekly":
        return next_session.isocalendar()[:2] != session.isocalendar()[:2]
    return (next_session.year, next_session.month) != (session.year, session.month)
