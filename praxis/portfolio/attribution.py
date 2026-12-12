"""Exposures and return attribution for a long-short book.

For each holding period, stock returns are regressed across stocks on the factor scores at
the start of the period (with an intercept), giving each factor's return for the period.
The book's return then splits exactly into:

    market      net weight x intercept
    factor k    book exposure to k (sum of w_i z_ik) x factor k's return
    specific    whatever is left, the part no factor explains

Separately, the return from each sector is the sum of w_i r_i over the stocks in it.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np

from praxis.portfolio.optimise import UNKNOWN_SECTOR

Scores = Mapping[str, Mapping[str, float]]  # factor -> ticker -> z-score


@dataclass(frozen=True)
class Exposures:
    gross: float
    net: float
    beta: float
    factors: dict[str, float]
    sectors: dict[str, float]  # net weight per sector


def exposures(
    weights: Mapping[str, float],
    scores: Scores,
    sectors: Mapping[str, str | None],
    betas: Mapping[str, float],
) -> Exposures:
    sec: dict[str, float] = defaultdict(float)
    for t, w in weights.items():
        sec[sectors.get(t) or UNKNOWN_SECTOR] += w
    return Exposures(
        gross=sum(abs(w) for w in weights.values()),
        net=sum(weights.values()),
        beta=sum(w * betas.get(t, 1.0) for t, w in weights.items()),
        factors={
            f: sum(w * z.get(t, 0.0) for t, w in weights.items()) for f, z in sorted(scores.items())
        },
        sectors=dict(sorted(sec.items())),
    )


@dataclass
class Attribution:
    total: float = 0.0
    market: float = 0.0
    factors: dict[str, float] = field(default_factory=dict)
    specific: float = 0.0
    sectors: dict[str, float] = field(default_factory=dict)

    def add(self, other: Attribution) -> None:
        self.total += other.total
        self.market += other.market
        self.specific += other.specific
        for k, v in other.factors.items():
            self.factors[k] = self.factors.get(k, 0.0) + v
        for k, v in other.sectors.items():
            self.sectors[k] = self.sectors.get(k, 0.0) + v


def attribute(
    weights: Mapping[str, float],
    returns: Mapping[str, float],
    scores: Scores,
    sectors: Mapping[str, str | None],
) -> Attribution:
    """One period's book return, split by source. ``returns`` covers the stocks to fit the
    factor returns on (the whole cross-section, not just the book); a held stock with no
    return counts as zero."""
    names: Sequence[str] = sorted(scores)
    tickers = sorted(returns)
    total = sum(w * returns.get(t, 0.0) for t, w in weights.items())
    sec: dict[str, float] = defaultdict(float)
    for t, w in weights.items():
        sec[sectors.get(t) or UNKNOWN_SECTOR] += w * returns.get(t, 0.0)
    if len(tickers) <= len(names) + 1:
        return Attribution(total, 0.0, dict.fromkeys(names, 0.0), total, dict(sorted(sec.items())))
    design = np.column_stack(
        [np.ones(len(tickers))] + [[scores[f].get(t, 0.0) for t in tickers] for f in names]
    )
    r = np.array([returns[t] for t in tickers])
    coef, *_ = np.linalg.lstsq(design, r, rcond=None)
    net = sum(weights.values())
    market = net * float(coef[0])
    factors = {
        f: float(coef[k + 1]) * sum(w * scores[f].get(t, 0.0) for t, w in weights.items())
        for k, f in enumerate(names)
    }
    specific = total - market - sum(factors.values())
    return Attribution(total, market, factors, specific, dict(sorted(sec.items())))
