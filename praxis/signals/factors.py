"""Classic equity factors, computed point in time.

Each factor reads only what a ``PointInTime`` view allows at its decision time and returns
raw values for the tickers it can score; a ticker it can't score is left out, never
filled with zero. ``cross_section`` then turns raw values into comparable scores.

Higher is always better (more expected return), so the signs are:

- ``momentum``: total return from 12 months to 1 month ago (252 to 21 sessions).
- ``reversal``: minus the total return over the last month (21 sessions).
- ``earnings_yield``: latest fiscal year's net income over market value.
- ``book_to_price``: latest shareholders' equity over market value.
- ``gross_profitability``: gross profit over total assets (Novy-Marx).
- ``low_accruals``: minus (net income less operating cash flow) over average total assets.
- ``low_leverage``: minus liabilities (assets less equity) over total assets.
- ``low_volatility``: minus the standard deviation of daily returns over 252 sessions.

Market value is the latest cover-page share count, scaled by any splits since its date that
are known at the decision time, times the unadjusted close.
"""

from __future__ import annotations

import itertools
import math
import statistics
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import timedelta

from praxis.backtest.pit import PointInTime
from praxis.fundamentals import Annual, Snapshot

MOMENTUM_LOOKBACK, MOMENTUM_SKIP = 252, 21
REVERSAL_LOOKBACK = 21
VOLATILITY_LOOKBACK = 252
MIN_VOL_OBSERVATIONS = 200
# Fundamentals older than this (fiscal year end to decision) are treated as missing.
MAX_FUNDAMENTALS_AGE = timedelta(days=450)

Raw = dict[str, float]
Factor = Callable[[PointInTime, Iterable[str]], Raw]


def _total_closes(pit: PointInTime, ticker: str, sessions: int) -> list[float]:
    return [b.close for b in pit.history(ticker, sessions, adjustment="total")]


def momentum(pit: PointInTime, tickers: Iterable[str]) -> Raw:
    out: Raw = {}
    for t in tickers:
        c = _total_closes(pit, t, MOMENTUM_LOOKBACK + 1)
        if len(c) == MOMENTUM_LOOKBACK + 1 and c[0] > 0:
            out[t] = c[-1 - MOMENTUM_SKIP] / c[0] - 1
    return out


def reversal(pit: PointInTime, tickers: Iterable[str]) -> Raw:
    out: Raw = {}
    for t in tickers:
        c = _total_closes(pit, t, REVERSAL_LOOKBACK + 1)
        if len(c) == REVERSAL_LOOKBACK + 1 and c[0] > 0:
            out[t] = -(c[-1] / c[0] - 1)
    return out


def low_volatility(pit: PointInTime, tickers: Iterable[str]) -> Raw:
    out: Raw = {}
    for t in tickers:
        c = _total_closes(pit, t, VOLATILITY_LOOKBACK + 1)
        rets = [math.log(b / a) for a, b in itertools.pairwise(c) if a > 0 and b > 0]
        if len(rets) >= MIN_VOL_OBSERVATIONS:
            out[t] = -statistics.pstdev(rets)
    return out


def market_value(pit: PointInTime, ticker: str, snap: Snapshot) -> float | None:
    if not snap.shares_outstanding or snap.shares_outstanding_as_of is None:
        return None
    bars = pit.bars(ticker, pit.session, pit.session, adjustment="raw")
    if not bars:
        return None
    shares = snap.shares_outstanding
    for a in pit.actions(ticker):
        if a.kind == "split" and a.ratio and a.ex_date > snap.shares_outstanding_as_of:
            shares *= a.ratio
    return shares * bars[-1].close


def _fresh(pit: PointInTime, snap: Snapshot | None) -> Annual | None:
    if snap is None or snap.latest is None:
        return None
    if pit.session - snap.latest.period_end > MAX_FUNDAMENTALS_AGE:
        return None
    return snap.latest


def _previous(snap: Snapshot, year: Annual) -> Annual | None:
    earlier = [a for a in snap.annual if a.period_end < year.period_end]
    return earlier[-1] if earlier else None


def earnings_yield(pit: PointInTime, tickers: Iterable[str]) -> Raw:
    out: Raw = {}
    for t in tickers:
        snap = pit.fundamentals_of(t)
        year = _fresh(pit, snap)
        if snap is None or year is None or year.net_income is None:
            continue
        mv = market_value(pit, t, snap)
        if mv:
            out[t] = year.net_income / mv
    return out


def book_to_price(pit: PointInTime, tickers: Iterable[str]) -> Raw:
    out: Raw = {}
    for t in tickers:
        snap = pit.fundamentals_of(t)
        if _fresh(pit, snap) is None or snap is None or snap.total_equity is None:
            continue
        mv = market_value(pit, t, snap)
        if mv:
            out[t] = snap.total_equity / mv
    return out


def gross_profitability(pit: PointInTime, tickers: Iterable[str]) -> Raw:
    out: Raw = {}
    for t in tickers:
        year = _fresh(pit, pit.fundamentals_of(t))
        if year and year.gross_profit is not None and year.total_assets:
            out[t] = year.gross_profit / year.total_assets
    return out


def low_accruals(pit: PointInTime, tickers: Iterable[str]) -> Raw:
    out: Raw = {}
    for t in tickers:
        snap = pit.fundamentals_of(t)
        year = _fresh(pit, snap)
        if snap is None or year is None or year.net_income is None:
            continue
        if year.operating_cash_flow is None or not year.total_assets:
            continue
        prev = _previous(snap, year)
        assets = year.total_assets
        if prev is not None and prev.total_assets:
            assets = (assets + prev.total_assets) / 2
        out[t] = -(year.net_income - year.operating_cash_flow) / assets
    return out


def low_leverage(pit: PointInTime, tickers: Iterable[str]) -> Raw:
    out: Raw = {}
    for t in tickers:
        snap = pit.fundamentals_of(t)
        if _fresh(pit, snap) is None or snap is None:
            continue
        if snap.total_assets and snap.total_equity is not None:
            out[t] = -(snap.total_assets - snap.total_equity) / snap.total_assets
    return out


FACTORS: dict[str, Factor] = {
    "momentum": momentum,
    "reversal": reversal,
    "earnings_yield": earnings_yield,
    "book_to_price": book_to_price,
    "gross_profitability": gross_profitability,
    "low_accruals": low_accruals,
    "low_leverage": low_leverage,
    "low_volatility": low_volatility,
}


# --- cross-sectional transforms ---------------------------------------------------------


def winsorise(raw: Mapping[str, float], p: float = 0.01) -> Raw:
    """Clip values to the ``p`` and ``1 - p`` quantiles of the cross-section."""
    if len(raw) < 3 or p <= 0:
        return dict(raw)
    xs = sorted(raw.values())
    lo, hi = _quantile(xs, p), _quantile(xs, 1 - p)
    return {k: min(max(v, lo), hi) for k, v in raw.items()}


def _quantile(sorted_xs: list[float], q: float) -> float:
    """Linear interpolation between order statistics (numpy's default)."""
    pos = q * (len(sorted_xs) - 1)
    i = math.floor(pos)
    j = min(i + 1, len(sorted_xs) - 1)
    return sorted_xs[i] + (sorted_xs[j] - sorted_xs[i]) * (pos - i)


def rank(raw: Mapping[str, float]) -> Raw:
    """Ranks scaled to [-0.5, 0.5], ties sharing their average rank."""
    n = len(raw)
    if n == 0:
        return {}
    if n == 1:
        return dict.fromkeys(raw, 0.0)
    order = sorted(raw, key=lambda k: (raw[k], k))
    out: Raw = {}
    i = 0
    while i < n:
        j = i
        while j + 1 < n and raw[order[j + 1]] == raw[order[i]]:
            j += 1
        avg = (i + j) / 2
        for k in order[i : j + 1]:
            out[k] = avg / (n - 1) - 0.5
        i = j + 1
    return out


def neutralise(values: Mapping[str, float], groups: Mapping[str, str | None]) -> Raw:
    """Subtract each group's mean, so scores compare stocks within their sector. A stock
    with no known sector is grouped with the others that have none."""
    members: dict[str | None, list[str]] = defaultdict(list)
    for k in values:
        members[groups.get(k)].append(k)
    out: Raw = {}
    for keys in members.values():
        mean = sum(values[k] for k in keys) / len(keys)
        for k in keys:
            out[k] = values[k] - mean
    return out


def zscore(values: Mapping[str, float]) -> Raw:
    if len(values) < 2:
        return dict.fromkeys(values, 0.0)
    mean = statistics.fmean(values.values())
    sd = statistics.pstdev(values.values())
    if sd == 0:
        return dict.fromkeys(values, 0.0)
    return {k: (v - mean) / sd for k, v in values.items()}


def cross_section(
    raw: Mapping[str, float],
    sectors: Mapping[str, str | None] | None = None,
    winsor_p: float = 0.01,
) -> Raw:
    """Winsorise, rank, neutralise by sector, then scale to unit standard deviation."""
    ranked = rank(winsorise(raw, winsor_p))
    if sectors is not None:
        ranked = neutralise(ranked, sectors)
    return zscore(ranked)
