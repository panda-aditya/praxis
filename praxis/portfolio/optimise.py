"""Mean-variance portfolio construction with neutrality constraints and a turnover cost.

    maximise    alpha'w  -  risk_aversion * w' Sigma w  -  turnover_cost * |w - w0|_1
    subject to  sum(w) = 0                          (dollar neutral)
                beta'w = 0                          (beta neutral)
                sum of w within each sector = 0     (sector neutral)
                |w_i| <= max_position
                |w|_1 <= max_gross

``w`` are weights as fractions of equity, ``w0`` the current ones. ``w = 0`` satisfies
every constraint, so the problem is always feasible. The turnover cost is in the same
units as alpha (expected return per unit of weight traded), so a trade happens only when
it is expected to earn more than it costs.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import cvxpy as cp
import numpy as np

from praxis.portfolio.risk_model import RiskModel, Vector

UNKNOWN_SECTOR = "unknown"
ZERO = 1e-7  # weights smaller than this are rounded to zero


class OptimisationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Constraints:
    max_position: float = 0.02
    max_gross: float = 1.0
    dollar_neutral: bool = True
    beta_neutral: bool = True
    sector_neutral: bool = True


@dataclass(frozen=True)
class Problem:
    alpha: Vector
    risk: RiskModel
    beta: Vector
    sectors: Sequence[str | None]
    current: Vector
    risk_aversion: float = 5.0
    turnover_cost: float = 0.0005


def optimise(p: Problem, c: Constraints = Constraints()) -> Vector:
    n = len(p.alpha)
    if not (len(p.beta) == len(p.sectors) == len(p.current) == len(p.risk.tickers) == n):
        raise ValueError("inputs differ in length")
    if n == 0:
        return np.zeros(0)
    w = cp.Variable(n)
    x = p.risk.demeaned
    risk = p.risk.delta * p.risk.mu * cp.sum_squares(w) + (1 - p.risk.delta) / p.risk.periods * (
        cp.sum_squares(x @ w)
    )
    objective = cp.Maximize(
        p.alpha @ w - p.risk_aversion * risk - p.turnover_cost * cp.norm1(w - p.current)
    )
    cons = [cp.abs(w) <= c.max_position, cp.norm1(w) <= c.max_gross]
    if c.dollar_neutral:
        cons.append(cp.sum(w) == 0)
    if c.beta_neutral:
        cons.append(p.beta @ w == 0)
    if c.sector_neutral:
        groups = sorted({s or UNKNOWN_SECTOR for s in p.sectors})
        for g in groups:
            mask = np.array([(s or UNKNOWN_SECTOR) == g for s in p.sectors], dtype=float)
            cons.append(mask @ w == 0)
    prob = cp.Problem(objective, cons)
    try:
        prob.solve(solver=cp.CLARABEL)
    except cp.SolverError as e:
        raise OptimisationError(str(e)) from e
    if prob.status not in (cp.OPTIMAL, cp.OPTIMAL_INACCURATE) or w.value is None:
        raise OptimisationError(f"solver status {prob.status}")
    out = np.asarray(w.value, dtype=float)
    out[np.abs(out) < ZERO] = 0.0
    return out
