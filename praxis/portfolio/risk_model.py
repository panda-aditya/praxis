"""A shrinkage covariance risk model and market betas.

The sample covariance of a few hundred stocks over a year of daily returns is too noisy to
optimise against: the optimiser leans on its smallest, least reliable eigenvalues. It is
shrunk towards a scaled identity with the Ledoit and Wolf (2004) weight, which is chosen
from the data and needs no tuning:

    Sigma = delta * mu * I + (1 - delta) * S

where ``S`` is the sample covariance, ``mu`` its average variance and ``delta`` in [0, 1].

The model is kept in factored form, ``S = X'X / T`` with ``X`` the demeaned returns, so
``w' Sigma w = delta * mu * |w|^2 + (1 - delta) / T * |X w|^2`` without ever forming the
N x N matrix.
"""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from typing import TypeVar

import numpy as np
from numpy.typing import NDArray

Matrix = NDArray[np.float64]
Vector = NDArray[np.float64]
K = TypeVar("K", bound=Hashable)

# Blume adjustment: betas drift towards one, so the estimate is shrunk two thirds of the way.
BETA_SHRINK = 2 / 3


@dataclass(frozen=True)
class RiskModel:
    tickers: tuple[str, ...]
    demeaned: Matrix  # T x N demeaned daily returns
    mu: float  # average sample variance (the identity target's scale)
    delta: float  # shrinkage weight on the target

    @property
    def periods(self) -> int:
        return int(self.demeaned.shape[0])

    def covariance(self) -> Matrix:
        t, n = self.demeaned.shape
        sample = self.demeaned.T @ self.demeaned / t
        out: Matrix = self.delta * self.mu * np.eye(n) + (1 - self.delta) * sample
        return out

    def variance(self, weights: Vector) -> float:
        xw = self.demeaned @ weights
        return float(
            self.delta * self.mu * weights @ weights + (1 - self.delta) * (xw @ xw) / self.periods
        )


def ledoit_wolf(tickers: Sequence[str], returns: Matrix) -> RiskModel:
    """Shrink the sample covariance of ``returns`` (T x N, one column per ticker)."""
    t, n = returns.shape
    if t < 2 or n < 1:
        raise ValueError("need at least two periods and one asset")
    if len(tickers) != n:
        raise ValueError("one ticker per column")
    x = returns - returns.mean(axis=0)
    s = x.T @ x / t
    mu = float(np.trace(s) / n)
    d2 = float(np.sum((s - mu * np.eye(n)) ** 2))
    if d2 == 0:
        return RiskModel(tuple(tickers), x, mu, 1.0)
    # sum over t of |x_t x_t' - S|_F^2 = |x_t|^4 - 2 x_t' S x_t + |S|_F^2
    norms = np.sum(x * x, axis=1)
    quad = np.einsum("ti,ij,tj->t", x, s, x)
    b2_bar = float(np.sum(norms**2 - 2 * quad + np.sum(s * s))) / t**2
    delta = min(b2_bar, d2) / d2
    return RiskModel(tuple(tickers), x, mu, delta)


def betas(returns: Matrix, market: Vector) -> Vector:
    """Each column's beta to ``market``, shrunk towards one."""
    m = market - market.mean()
    var = float(m @ m)
    if var == 0:
        return np.ones(returns.shape[1])
    raw = (returns - returns.mean(axis=0)).T @ m / var
    out: Vector = BETA_SHRINK * raw + (1 - BETA_SHRINK)
    return out


def return_matrix[K: Hashable](
    closes: Mapping[str, Mapping[K, float]], sessions: Sequence[K], min_obs: int
) -> tuple[list[str], Matrix]:
    """Daily simple returns on ``sessions`` for each ticker with at least ``min_obs``
    returns; a missing return (no close on either day) counts as zero."""
    kept: list[str] = []
    cols: list[Vector] = []
    for t in sorted(closes):
        c = closes[t]
        col = np.zeros(len(sessions) - 1)
        seen = 0
        for i in range(1, len(sessions)):
            a, b = c.get(sessions[i - 1]), c.get(sessions[i])
            if a and b:
                col[i - 1] = b / a - 1
                seen += 1
        if seen >= min_obs:
            kept.append(t)
            cols.append(col)
    if not cols:
        return [], np.zeros((len(sessions) - 1, 0))
    return kept, np.column_stack(cols)
