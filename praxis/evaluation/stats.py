"""Performance statistics that account for how many things were tried.

- ``sharpe``: mean over standard deviation of per-period returns (not annualised).
- ``probabilistic_sharpe``: the probability that the true Sharpe ratio exceeds a benchmark,
  given the sample length, skewness and kurtosis (Bailey and Lopez de Prado, 2012).
- ``expected_max_sharpe``: the Sharpe ratio the best of N unskilled trials would show by
  luck alone, given the variance of the trials' Sharpe ratios.
- ``deflated_sharpe``: the probabilistic Sharpe ratio against that expected maximum
  (Bailey and Lopez de Prado, "The Deflated Sharpe Ratio", 2014).
- ``pbo``: the probability of backtest overfitting by combinatorially symmetric
  cross-validation (Bailey, Borwein, Lopez de Prado and Zhu, 2017).

Kurtosis is the plain (not excess) kurtosis: 3 for a normal distribution.
"""

from __future__ import annotations

import itertools
import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist

EULER_GAMMA = 0.5772156649015329
_N = NormalDist()


def sharpe(returns: Sequence[float]) -> float:
    if len(returns) < 2:
        raise ValueError("need at least two returns")
    sd = statistics.stdev(returns)
    return statistics.fmean(returns) / sd if sd else 0.0


def annualised_sharpe(returns: Sequence[float], periods_per_year: float = 252) -> float:
    return sharpe(returns) * math.sqrt(periods_per_year)


def skewness(xs: Sequence[float]) -> float:
    m = statistics.fmean(xs)
    sd = statistics.pstdev(xs)
    return sum((x - m) ** 3 for x in xs) / len(xs) / sd**3 if sd else 0.0


def kurtosis(xs: Sequence[float]) -> float:
    m = statistics.fmean(xs)
    sd = statistics.pstdev(xs)
    return sum((x - m) ** 4 for x in xs) / len(xs) / sd**4 if sd else 3.0


def probabilistic_sharpe(
    sr: float, benchmark: float, n: int, skew: float = 0.0, kurt: float = 3.0
) -> float:
    """P(true Sharpe > benchmark) for an observed per-period ``sr`` over ``n`` periods."""
    if n < 2:
        raise ValueError("need at least two observations")
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr**2
    if denom <= 0:
        raise ValueError("skewness and kurtosis give a non-positive variance")
    return _N.cdf((sr - benchmark) * math.sqrt(n - 1) / math.sqrt(denom))


def expected_max_sharpe(trials: int, sharpe_variance: float) -> float:
    """Expected maximum per-period Sharpe ratio among ``trials`` independent unskilled
    trials whose Sharpe ratios have this variance."""
    if trials < 1:
        raise ValueError("need at least one trial")
    if trials == 1:
        return 0.0
    z1 = _N.inv_cdf(1 - 1 / trials)
    z2 = _N.inv_cdf(1 - 1 / (trials * math.e))
    return math.sqrt(sharpe_variance) * ((1 - EULER_GAMMA) * z1 + EULER_GAMMA * z2)


def deflated_sharpe(
    sr: float, n: int, trials: int, sharpe_variance: float, skew: float = 0.0, kurt: float = 3.0
) -> float:
    return probabilistic_sharpe(sr, expected_max_sharpe(trials, sharpe_variance), n, skew, kurt)


@dataclass(frozen=True)
class Pbo:
    pbo: float  # share of splits where the in-sample best is below the out-of-sample median
    logits: tuple[float, ...]
    splits: int


def pbo(returns: Sequence[Sequence[float]], blocks: int = 16) -> Pbo:
    """CSCV over a T x N matrix of per-period returns (rows are periods, columns are the
    configurations tried). Rows are cut into ``blocks`` equal groups; every half of the
    groups is a training set and the other half its test set."""
    t = len(returns)
    if blocks % 2 or blocks < 2:
        raise ValueError("blocks must be even")
    if t < blocks * 2:
        raise ValueError("too few periods for that many blocks")
    if t % blocks:
        raise ValueError(
            f"{t} periods do not split into {blocks} equal blocks; trim the sample first"
        )
    n = len(returns[0])
    if n < 2:
        raise ValueError("need at least two configurations")
    size = t // blocks
    groups = [list(range(i * size, (i + 1) * size)) for i in range(blocks)]

    def sharpes(rows: list[int]) -> list[float]:
        return [sharpe([returns[r][j] for r in rows]) for j in range(n)]

    logits = []
    for train in itertools.combinations(range(blocks), blocks // 2):
        test = [g for g in range(blocks) if g not in train]
        is_ = sharpes([r for g in train for r in groups[g]])
        oos = sharpes([r for g in test for r in groups[g]])
        best = max(range(n), key=lambda j: (is_[j], -j))
        # Relative rank of the chosen configuration out of sample, in (0, 1).
        below = sum(1 for x in oos if x < oos[best])
        ties = sum(1 for x in oos if x == oos[best])
        omega = (below + (ties + 1) / 2) / (n + 1)
        logits.append(math.log(omega / (1 - omega)))
    return Pbo(sum(1 for x in logits if x <= 0) / len(logits), tuple(logits), len(logits))
