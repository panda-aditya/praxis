"""The inputs of the signal, each with the time it became known.

Nothing here hands out a bare number. A caller gets a :class:`Known` and has to say when it
is deciding; asking too early raises. The same holds for minute bars, closing auctions and
fund assets, whose stores check the decision time themselves.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

import numpy as np

from praxis import calendar, holdout
from praxis.funds.leverage import funds_for, multiplier
from praxis.market.actions import adjusted_previous_close
from praxis.market.closing import ClosingAuction, ClosingStore
from praxis.market.minutes import MinuteStore
from praxis.store.funds import FundStore
from praxis.store.prices import CorporateAction, PriceStore
from praxis.timeutil import LookAheadError, require_utc

HALF_HOUR = timedelta(minutes=30)
ENTRY_DELAY = timedelta(minutes=1)
ENTRY_GRACE = timedelta(minutes=5)


@dataclass(frozen=True, slots=True)
class Known[T]:
    value: T
    since: datetime

    def at(self, decision: datetime) -> T:
        if self.since > require_utc(decision):
            raise LookAheadError(f"known only from {self.since}, not at {decision}")
        return self.value


class NoPriceError(LookupError):
    """There was no trade to take a price from."""


@dataclass(frozen=True)
class Window:
    """The half hour the study looks at: before the close, or 14:00 to 14:30 (a placebo)."""

    name: str
    fixed: time | None = None  # New York time; None means counted back from the close
    before_close: timedelta = HALF_HOUR

    def start(self, session: date) -> datetime:
        if self.fixed is None:
            return calendar.session_close(session) - self.before_close
        return datetime.combine(session, self.fixed, calendar.NEW_YORK).astimezone(
            calendar.session_open(session).tzinfo
        )

    def end(self, session: date) -> datetime:
        return self.start(session) + HALF_HOUR

    def exists(self, session: date) -> bool:
        """Early-close days have no afternoon window."""
        return self.fixed is None or not calendar.is_early_close(session)


LAST = Window("last half hour")
EARLIER = Window("the half hour before that", before_close=2 * HALF_HOUR)  # described only
AFTERNOON = Window("14:00 to 14:30", time(14, 0))


class Facts:
    """Prices, volumes and fund assets, computed once each."""

    def __init__(
        self, minutes: MinuteStore, closing: ClosingStore, prices: PriceStore, funds: FundStore
    ):
        self.minutes = minutes
        self.closing = closing
        self.prices = prices
        self.funds = funds
        self._closes: dict[str, dict[date, ClosingAuction]] = {}
        self._opens: dict[str, dict[date, Known[float]]] = {}
        self._actions: dict[str, dict[date, list[CorporateAction]]] = {}
        self._volumes: dict[tuple[str, date, str], Known[float]] = {}
        self._assets: dict[tuple[str, date, datetime, int], float] = {}

    def auction(self, symbol: str, session: date) -> ClosingAuction | None:
        holdout.check(session, symbol)
        if symbol not in self._closes:
            self._closes[symbol] = self.closing.all(symbol)
        return self._closes[symbol].get(session)

    def close(self, symbol: str, session: date) -> Known[float]:
        """The official close, or the last trade before the bell on a day without a listing
        auction."""
        a = self.auction(symbol, session)
        if a is not None:
            return Known(a.price, a.available_at)
        closes = calendar.session_close(session)
        bars = self.minutes.session(symbol, session, closes)
        if not len(bars):
            raise NoPriceError(f"{symbol} didn't trade on {session}")
        return Known(float(bars.close[-1]), closes)

    def opening(self, symbol: str, session: date) -> Known[float] | None:
        """The opening auction's price."""
        holdout.check(session, symbol)
        if symbol not in self._opens:
            span = calendar.covered()[0], holdout.last_open_day()
            price = self.prices.opening_prices(symbol, *span)
            since = self.prices.opening_times(symbol, *span)
            self._opens[symbol] = {d: Known(p, since[d]) for d, p in price.items()}
        return self._opens[symbol].get(session)

    def actions(self, symbol: str, ex_date: date) -> list[CorporateAction]:
        """Splits and dividends going ex on this session, or on a closed day just before it.

        These are the amounts as corrected today. The whole history was downloaded at once, so
        nothing shows whether the vendor first published a different amount. Each one counts
        as known from the open of its ex-date, though funds announce them earlier."""
        holdout.check(ex_date, symbol)
        if symbol not in self._actions:
            by_day: dict[date, list[CorporateAction]] = {}
            for a in self.prices.actions(symbol, datetime(9000, 1, 1, tzinfo=UTC)):
                by_day.setdefault(calendar.session_on_or_after(a.ex_date), []).append(a)
            self._actions[symbol] = by_day
        return self._actions[symbol].get(ex_date, [])

    def previous_close(self, symbol: str, session: date) -> Known[float]:
        """Yesterday's close restated for today's splits and dividends."""
        close = self.close(symbol, calendar.previous_session(session))
        actions = self.actions(symbol, session)
        since = max([close.since, *(a.available_at for a in actions)])
        return Known(adjusted_previous_close(close.value, actions), since)

    def last_price(self, symbol: str, session: date, before: datetime) -> Known[float]:
        """The last trade in this session before a time."""
        bars = self.minutes.session(symbol, session, before, before=before)
        if not len(bars):
            raise NoPriceError(f"{symbol} didn't trade on {session} before {before}")
        return Known(float(bars.close[-1]), before)

    def entry_price(self, symbol: str, session: date, window: Window) -> Known[float]:
        """The first trade from one minute after the window starts. Raises if there's none
        within five minutes."""
        first = window.start(session) + ENTRY_DELAY
        bars = self.minutes.session(
            symbol, session, first + ENTRY_GRACE, first=first, before=first + ENTRY_GRACE
        )
        if not len(bars):
            raise NoPriceError(f"{symbol} didn't trade just after {first}")
        opened = datetime.fromtimestamp(int(bars.start[0]), first.tzinfo)
        return Known(float(bars.open[0]), opened + timedelta(minutes=1))

    def window_volume(self, symbol: str, session: date, window: Window) -> Known[float]:
        """Dollars traded in the window, with the closing auction if the window ends there."""
        key = (symbol, session, window.name)
        if key not in self._volumes:
            start, end = window.start(session), window.end(session)
            bars = self.minutes.session(symbol, session, end, first=start, before=end)
            total, since = float(np.dot(bars.vwap, bars.volume)), end
            if end == calendar.session_close(session):
                a = self.auction(symbol, session)
                if a is not None:
                    total, since = total + a.price * a.size, a.available_at
            self._volumes[key] = Known(total, since)
        return self._volumes[key]

    def assets(self, fund: str, session: date, at: datetime, lag: int) -> float:
        """A fund's assets at the close ``lag`` sessions before ``session``."""
        key = (fund, session, at, lag)
        if key not in self._assets:
            day = calendar.sessions_before(session, lag)
            self._assets[key] = self.funds.assets(fund, day, at, assumed_lag=lag)
        return self._assets[key]

    def estimated_assets(self, fund: str, session: date, at: datetime, lag: int) -> float:
        """A Direxion fund's assets ``lag`` sessions before ``session``: the last quarterly
        filing already public, moved by the fund's own return since. An estimate: investors'
        deposits and withdrawals after the filing's date aren't in it."""
        key = (fund, session, at, lag)
        if key not in self._assets:
            report = self.funds.latest_report(fund, at)
            day = calendar.sessions_before(session, lag)
            start = calendar.session_on_or_before(report.report_date)
            if start > day:
                raise LookAheadError(f"{fund}'s filing for {start} is later than {day}")
            bars = self.prices.bars(fund, start, day, at, "total")
            if not bars or bars[0].session != start or bars[-1].session != day:
                raise NoPriceError(f"{fund} has no daily bar on {start} or {day}")
            self._assets[key] = report.net_assets * bars[-1].close / bars[0].close
        return self._assets[key]


PROSHARES = frozenset({"proshares"})
WITH_DIREXION = frozenset({"proshares", "direxion"})


def forced_flow(
    facts: Facts, traded: str, session: date, at: datetime, lag: int, issuers: frozenset[str]
) -> float:
    """Dollars the funds on this ETF's index must trade per 100% index move (``G``)."""
    total = 0.0
    for t in funds_for(traded, session, issuers):
        if t.issuer == "direxion":
            assets = facts.estimated_assets(t.ticker, session, at, lag)
        else:
            assets = facts.assets(t.ticker, session, at, lag)
        total += assets * multiplier(t.leverage)
    return total
