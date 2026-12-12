"""The factor portfolio: a composite of the factor scores, optimised into a neutral book.

At each rebalance:

1. Each factor is scored across the members and turned into sector-neutral z-scores.
2. The composite is the mean of a stock's available scores, re-standardised. A stock
   needs at least ``min_factors`` scores to be held.
3. Expected return per stock (Grinold's rule): ``alpha = ic * volatility * composite``.
4. A shrinkage covariance and betas come from the last year of daily total returns.
5. The optimiser turns alpha into weights under the constraints, starting from the book.

Every decision is kept in ``decisions`` so the run can be attributed afterwards.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from praxis import calendar
from praxis.backtest.pit import PointInTime
from praxis.backtest.strategy import Book
from praxis.portfolio.optimise import Constraints, OptimisationError, Problem, optimise
from praxis.portfolio.risk_model import betas, ledoit_wolf, return_matrix
from praxis.signals.factors import FACTORS, cross_section, zscore

LOOKBACK = 252
MIN_OBS = 200


@dataclass(frozen=True)
class Decision:
    session: date
    weights: dict[str, float]
    scores: dict[str, dict[str, float]]  # factor -> ticker -> z
    sectors: dict[str, str | None]
    betas: dict[str, float]
    note: str = ""


@dataclass
class FactorPortfolio:
    factors: Sequence[str] = tuple(FACTORS)
    ic: float = 0.02  # assumed information coefficient per rebalance period
    horizon_days: int = 21  # the period alpha is forecast over
    min_factors: int = 3
    risk_aversion: float = 5.0
    turnover_cost: float = 0.0010  # round-trip cost assumption per unit of weight traded
    constraints: Constraints = field(default_factory=Constraints)
    name: str = "factor-portfolio"
    decisions: list[Decision] = field(default_factory=list)

    def config(self) -> dict[str, object]:
        """Everything that defines this strategy, for the trial registry."""
        c = self.constraints
        return {
            "strategy": self.name,
            "factors": list(self.factors),
            "ic": self.ic,
            "horizon_days": self.horizon_days,
            "min_factors": self.min_factors,
            "risk_aversion": self.risk_aversion,
            "turnover_cost": self.turnover_cost,
            "max_position": c.max_position,
            "max_gross": c.max_gross,
            "dollar_neutral": c.dollar_neutral,
            "beta_neutral": c.beta_neutral,
            "sector_neutral": c.sector_neutral,
        }

    def target_weights(self, pit: PointInTime, book: Book) -> Mapping[str, float]:
        tickers = sorted(pit.members())
        has_fundamentals = pit.has_fundamentals
        sectors = {t: pit.sector(t) for t in tickers} if has_fundamentals else {}

        scores: dict[str, dict[str, float]] = {}
        for f in self.factors:
            if not has_fundamentals and f not in ("momentum", "reversal", "low_volatility"):
                continue
            raw = FACTORS[f](pit, tickers)
            if raw:
                scores[f] = cross_section(raw, sectors if has_fundamentals else None)
        counts: dict[str, list[float]] = {}
        for z in scores.values():
            for t, v in z.items():
                counts.setdefault(t, []).append(v)
        need = min(self.min_factors, len(scores))
        composite = zscore({t: sum(v) / len(v) for t, v in counts.items() if len(v) >= need})

        # Risk model on the last year of daily total returns.
        sessions = calendar.sessions(calendar.sessions_before(pit.session, LOOKBACK), pit.session)
        closes = {
            t: {b.session: b.close for b in pit.bars(t, sessions[0], pit.session, "total")}
            for t in composite
        }
        kept, returns = return_matrix(closes, sessions, MIN_OBS)
        if len(kept) < 10:
            self.decisions.append(Decision(pit.session, {}, scores, sectors, {}, "too few"))
            return {}
        market = returns.mean(axis=1)
        beta = betas(returns, market)
        risk = ledoit_wolf(kept, returns)
        vol = np.sqrt(np.maximum(np.diag(risk.covariance()), 1e-12)) * math.sqrt(self.horizon_days)
        zs = np.array([composite[t] for t in kept])
        alpha = self.ic * vol * zs / self.horizon_days  # per day, to match the daily risk
        current = np.array([book.weight(t) for t in kept])
        problem = Problem(
            alpha=alpha,
            risk=risk,
            beta=beta,
            sectors=[sectors.get(t) for t in kept],
            current=current,
            risk_aversion=self.risk_aversion,
            turnover_cost=self.turnover_cost / self.horizon_days,
        )
        try:
            w = optimise(problem, self.constraints)
        except OptimisationError as e:
            # Hold the current book rather than trade on a failed solve.
            held = {t: book.weight(t) for t in book.shares}
            self.decisions.append(Decision(pit.session, held, scores, sectors, {}, str(e)))
            return held
        weights = {t: float(x) for t, x in zip(kept, w, strict=True) if x != 0.0}
        self.decisions.append(
            Decision(
                pit.session,
                weights,
                scores,
                {t: sectors.get(t) for t in kept},
                {t: float(b) for t, b in zip(kept, beta, strict=True)},
            )
        )
        return weights
