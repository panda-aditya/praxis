"""The signal: how hard leveraged ETFs must push an ETF into the close.

For ETF ``u`` on session ``t``, decided at the start of the window (15:30 in New York):

    r_day = last price before the decision / adjusted previous close - 1
    G     = sum over funds of assets * (L**2 - L), with assets from ``ASSET_LAG`` sessions ago
    V     = median dollar volume of the same window over the previous 20 sessions
    I     = G / V
    p     = I * r_day

Every input is asked for as of the decision time, so using anything later raises.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial

from praxis import calendar, holdout
from praxis.flow.facts import LAST, PROSHARES, Facts, NoPriceError, Window, forced_flow
from praxis.market.actions import held_overnight

# Fund assets are from two sessions before the signal. When ProShares published each day's
# figures in 2016-2023 can't be shown, so yesterday's may not have been public by 15:30.
# The result with one session's lag is reported as a sensitivity check.
ASSET_LAG = 2
VOLUME_SESSIONS = 20
HISTORY = 252  # sessions behind each standardisation and threshold
VOLATILITY_WINDOWS = 63


@dataclass(frozen=True, slots=True)
class Signal:
    symbol: str
    session: date
    at: datetime
    r_day: float
    flow: float  # G, dollars per 100% index move
    volume: float  # V, dollars
    intensity: float  # I
    pressure: float  # p


def day_return(facts: Facts, symbol: str, session: date, at: datetime) -> float:
    now = facts.last_price(symbol, session, at).at(at)
    return now / facts.previous_close(symbol, session).at(at) - 1


def median_volume(
    facts: Facts, symbol: str, session: date, at: datetime, window: Window = LAST
) -> float:
    """Over the previous 20 sessions that had this window."""
    values: list[float] = []
    day = session
    while len(values) < VOLUME_SESSIONS:
        day = calendar.previous_session(day)
        if window.exists(day):
            values.append(facts.window_volume(symbol, day, window).at(at))
    return statistics.median(values)


def compute(
    facts: Facts,
    symbol: str,
    session: date,
    *,
    window: Window = LAST,
    lag: int = ASSET_LAG,
    issuers: frozenset[str] = PROSHARES,
    intensity_of: str | None = None,
) -> Signal:
    """The signal for one ETF and session. ``intensity_of`` borrows another ETF's ``I``
    (the placebos use QQQ's); the day's return is always the ETF's own."""
    holdout.check(session, symbol)
    at = window.start(session)
    source = intensity_of or symbol
    flow = forced_flow(facts, source, session, at, lag, issuers)
    volume = median_volume(facts, source, session, at, window)
    r = day_return(facts, symbol, session, at)
    return Signal(symbol, session, at, r, flow, volume, flow / volume, flow / volume * r)


# --- what a trade earns ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Outcome:
    """A holding window: its return, and when that return was known."""

    session: date  # the session of the signal
    value: float
    ended: date  # the session it finished in
    since: datetime


def window_return(facts: Facts, symbol: str, session: date, window: Window = LAST) -> Outcome:
    """From one minute after the signal to the end of the window. In the last half hour the
    exit is the closing auction, and a session without one has no outcome."""
    entry = facts.entry_price(symbol, session, window)
    if window.fixed is None:
        a = facts.auction(symbol, session)
        if a is None:
            raise NoPriceError(f"{symbol} had no closing auction on {session}")
        price, since = a.price, a.available_at
    else:
        out = facts.last_price(symbol, session, window.end(session))
        price, since = out.value, out.since
    return Outcome(session, price / entry.value - 1, session, since)


def overnight_return(facts: Facts, symbol: str, session: date, *, to_close: bool) -> Outcome:
    """From the close to the next open or the next close, with splits and dividends whose
    ex-date falls in between."""
    after = calendar.next_session(session)
    holdout.check(after, symbol)
    entry = facts.auction(symbol, session)
    if entry is None:
        raise NoPriceError(f"{symbol} had no closing auction on {session}")
    if to_close:
        a = facts.auction(symbol, after)
        if a is None:
            raise NoPriceError(f"{symbol} had no closing auction on {after}")
        price, since = a.price, a.available_at
    else:
        o = facts.opening(symbol, after)
        if o is None:
            raise NoPriceError(f"{symbol} had no opening auction on {after}")
        price, since = o.value, o.since
    actions = facts.actions(symbol, after)
    shares, cash = held_overnight(actions)
    since = max([since, *(a.available_at for a in actions)])
    return Outcome(session, (shares * price + cash) / entry.price - 1, after, since)


@dataclass(frozen=True)
class Trade:
    """A holding window. ``overnight`` says, before any price is read, whether it ends in the
    session after the signal."""

    overnight: bool
    outcome: Callable[[Facts, str, date], Outcome]

    def __call__(self, facts: Facts, symbol: str, session: date) -> Outcome:
        return self.outcome(facts, symbol, session)

    def ends(self, session: date) -> date:
        return calendar.next_session(session) if self.overnight else session


pressure_trade = Trade(False, window_return)
reversal_to_open = Trade(True, partial(overnight_return, to_close=False))
reversal_to_close = Trade(True, partial(overnight_return, to_close=True))


# --- size ------------------------------------------------------------------------------


class NotEnoughHistoryError(LookupError):
    pass


class Volatility:
    """Each ETF's volatility over a trade's own holding window."""

    def __init__(self, facts: Facts, trade: Trade):
        self.facts = facts
        self.trade = trade
        self._outcomes: dict[tuple[str, date], Outcome | None] = {}

    def _outcome(self, symbol: str, session: date) -> Outcome | None:
        key = (symbol, session)
        if key not in self._outcomes:
            try:
                self._outcomes[key] = self.trade(self.facts, symbol, session)
            except NoPriceError:
                self._outcomes[key] = None
        return self._outcomes[key]

    def at_open(self, symbol: str, session: date, first: date) -> float:
        """The standard deviation of the last 63 holding windows that ended before
        ``session`` began, looking back no further than ``first``."""
        opens = calendar.session_open(session)
        values: list[float] = []
        day = session
        while len(values) < VOLATILITY_WINDOWS:
            if day <= first:
                raise NotEnoughHistoryError(f"{symbol}: under 63 windows before {session}")
            day = calendar.previous_session(day)
            if self.trade.ends(day) >= session:
                continue  # still open this morning: its exit price must not even be read
            got = self._outcome(symbol, day)
            if got is not None and got.since < opens:
                values.append(got.value)
        return statistics.stdev(values)


def weights(volatility: Volatility, symbols: Sequence[str], session: date, first: date) -> dict[
    str, float
]:  # fmt: skip
    """Each ETF's share of equity when it trades: the same risk for each, and exactly 1.0
    times equity if all of them trade at once. An ETF that doesn't trade leaves its share in
    cash, so no single signal can take the whole account."""
    inverse = {s: 1 / volatility.at_open(s, session, first) for s in symbols}
    total = sum(inverse.values())
    return {s: v / total for s, v in inverse.items()}


def threshold(history: Sequence[float], quantile: float) -> float:
    """The quantile of ``|p|`` over the previous 252 sessions (today's isn't in it)."""
    if len(history) < HISTORY:
        raise NotEnoughHistoryError(f"{len(history)} of {HISTORY} sessions")
    values = sorted(abs(p) for p in history[-HISTORY:])
    place = quantile * (len(values) - 1)
    low = int(place)
    high = min(low + 1, len(values) - 1)
    return values[low] + (place - low) * (values[high] - values[low])
