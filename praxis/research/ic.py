"""Information coefficients, quantile spreads and decay for factor scores.

Research code: it pairs scores at a date with returns over the *following* period, so it
looks forward on purpose. It evaluates signals and never feeds a decision.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from praxis.signals.factors import rank

Panel = Mapping[date, Mapping[str, float]]  # date -> ticker -> value


def pearson(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    if len(xs) < 3:
        return None
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    return sxy / math.sqrt(sxx * syy)


def _pairs(
    scores: Mapping[str, float], returns: Mapping[str, float]
) -> tuple[list[str], list[float], list[float]]:
    keys = sorted(set(scores) & set(returns))
    return keys, [scores[k] for k in keys], [returns[k] for k in keys]


def ic(scores: Mapping[str, float], returns: Mapping[str, float]) -> float | None:
    _, xs, ys = _pairs(scores, returns)
    return pearson(xs, ys)


def rank_ic(scores: Mapping[str, float], returns: Mapping[str, float]) -> float | None:
    keys, _, _ = _pairs(scores, returns)
    if len(keys) < 3:
        return None
    rs = rank({k: scores[k] for k in keys})
    rr = rank({k: returns[k] for k in keys})
    return pearson([rs[k] for k in keys], [rr[k] for k in keys])


def quantile_returns(
    scores: Mapping[str, float], returns: Mapping[str, float], quantiles: int = 5
) -> list[float] | None:
    """Mean return of each score quantile, lowest first. Stocks are split into groups as
    equal in size as possible, in score order (ties broken by ticker)."""
    keys, _, _ = _pairs(scores, returns)
    if len(keys) < quantiles:
        return None
    order = sorted(keys, key=lambda k: (scores[k], k))
    n = len(order)
    out = []
    for q in range(quantiles):
        group = order[q * n // quantiles : (q + 1) * n // quantiles]
        out.append(statistics.fmean(returns[k] for k in group))
    return out


@dataclass(frozen=True)
class Summary:
    periods: int
    mean_ic: float
    mean_rank_ic: float
    rank_ic_t: float  # t-statistic of the mean rank IC
    hit_rate: float  # share of periods with a positive rank IC
    spread: float  # mean top-minus-bottom quantile return per period
    # Sharpe of the top-minus-bottom spread per trading day (its per-period Sharpe scaled
    # by the square root of trading days per period), comparable with a daily backtest's
    # Sharpe; this is what a factor trial contributes to the deflated Sharpe's spread.
    spread_daily_sharpe: float

    def row(self, name: str) -> str:
        return (
            f"| {name} | {self.periods} | {self.mean_ic:+.4f} | {self.mean_rank_ic:+.4f} | "
            f"{self.rank_ic_t:+.2f} | {self.hit_rate:.0%} | {self.spread:+.2%} |"
        )


HEADER = (
    "| factor | periods | mean IC | mean rank IC | t | rank IC > 0 | top - bottom |\n"
    "|---|---|---|---|---|---|---|"
)


def summarise(
    scores: Panel, forward: Panel, quantiles: int = 5, days_per_period: float = 21.0
) -> Summary | None:
    ics, rics, spreads = [], [], []
    for d in sorted(scores):
        if d not in forward:
            continue
        a, b = ic(scores[d], forward[d]), rank_ic(scores[d], forward[d])
        qs = quantile_returns(scores[d], forward[d], quantiles)
        if a is None or b is None or qs is None:
            continue
        ics.append(a)
        rics.append(b)
        spreads.append(qs[-1] - qs[0])
    if len(rics) < 2:
        return None
    sd = statistics.stdev(rics)
    t = statistics.fmean(rics) / (sd / math.sqrt(len(rics))) if sd else 0.0
    spread_sd = statistics.stdev(spreads)
    spread_sharpe = statistics.fmean(spreads) / spread_sd if spread_sd else 0.0
    return Summary(
        periods=len(rics),
        mean_ic=statistics.fmean(ics),
        mean_rank_ic=statistics.fmean(rics),
        rank_ic_t=t,
        hit_rate=sum(1 for r in rics if r > 0) / len(rics),
        spread=statistics.fmean(spreads),
        spread_daily_sharpe=spread_sharpe / math.sqrt(days_per_period),
    )


def decay(scores: Panel, forward_by_horizon: Mapping[int, Panel]) -> dict[int, float | None]:
    """Mean rank IC against returns over each horizon (in periods)."""
    out: dict[int, float | None] = {}
    for h, fwd in sorted(forward_by_horizon.items()):
        vals = [r for d in scores if d in fwd and (r := rank_ic(scores[d], fwd[d])) is not None]
        out[h] = statistics.fmean(vals) if vals else None
    return out
