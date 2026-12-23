"""Ordinary least squares with standard errors clustered by day."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

Floats = NDArray[np.float64]
Ints = NDArray[np.int64]


@dataclass(frozen=True)
class Fit:
    names: tuple[str, ...]
    beta: Floats
    se: Floats
    rows: int
    clusters: int

    def coefficient(self, name: str) -> tuple[float, float]:
        i = self.names.index(name)
        return float(self.beta[i]), float(self.se[i])


class Design:
    """A design matrix, prepared once so many outcomes can be fitted to it."""

    def __init__(self, x: Floats, names: Sequence[str], clusters: Ints):
        self.names = tuple(names)
        self.x = x
        n, k = x.shape
        if n <= k or np.linalg.matrix_rank(x) < k:
            raise ValueError(f"{k} regressors on {n} rows can't be told apart")
        order = np.argsort(clusters, kind="stable")
        self._order = order
        self._starts = np.flatnonzero(np.r_[True, np.diff(clusters[order]) != 0])
        self.groups = len(self._starts)
        self._bread = np.linalg.inv(x.T @ x)
        self._solve = self._bread @ x.T
        g = self.groups
        self._scale = g / (g - 1) * (n - 1) / (n - k)

    def coefficients(self, y: Floats) -> Floats:
        """Only the estimates, without their standard errors."""
        out: Floats = self._solve @ y
        return out

    def fit(self, y: Floats) -> Fit:
        beta = self._solve @ y
        scores = self.x * (y - self.x @ beta)[:, None]
        sums = np.add.reduceat(scores[self._order], self._starts, axis=0)
        cov = self._scale * self._bread @ (sums.T @ sums) @ self._bread
        return Fit(self.names, beta, np.sqrt(np.diag(cov)), len(y), self.groups)


def one_sided_p(estimate: float, se: float, sign: int) -> float:
    """The chance of an estimate at least this far in the predicted direction if the truth
    is zero."""
    return 0.5 * math.erfc(sign * estimate / se / math.sqrt(2))
