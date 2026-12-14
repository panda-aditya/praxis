"""The factor portfolio: a composite of the factor scores, optimised into a neutral book.

At each rebalance:

1. Each factor is scored across the members and turned into sector-neutral z-scores.
2. The composite is the mean of a stock's available scores, re-standardised. A stock
   needs at least ``min_factors`` scores to be held. With ``weighting="trailing_ic"`` the
   mean is weighted by each factor's recent rank IC (see ``trailing_ic_weights``).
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
from praxis.research.ic import rank_ic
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
    factor_weights: dict[str, float] = field(default_factory=dict)  # empty: equal


@dataclass(frozen=True)
class PeriodIC:
    """Each factor's rank IC over one holding period: scores at ``start`` against total
    returns from the close at ``start`` to the close at ``end``."""

    start: date
    end: date
    ics: dict[str, float]


def trailing_ic_weights(
    history: Sequence[PeriodIC], factors: Sequence[str], window: int, min_count: int
) -> dict[str, float]:
    """Weights max(0, mean of the last ``window`` ICs) per factor, from periods in
    ``history`` (oldest first). Empty, meaning equal weights, if any factor has fewer than
    ``min_count`` ICs or every weight is 0."""
    out: dict[str, float] = {}
    for f in factors:
        values = [h.ics[f] for h in history if f in h.ics][-window:]
        if len(values) < min_count:
            return {}
        out[f] = max(0.0, sum(values) / len(values))
    return out if any(w > 0 for w in out.values()) else {}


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
    weighting: str = "equal"  # or "trailing_ic"
    ic_window: int = 36  # periods averaged, for "trailing_ic"
    ic_min: int = 12  # periods needed before IC weights are used
    decisions: list[Decision] = field(default_factory=list)
    period_ics: list[PeriodIC] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.weighting not in ("equal", "trailing_ic"):
            raise ValueError(f"unknown weighting {self.weighting!r}")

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
            # Only when not the default, so the equal-weight configuration keeps its hash.
            **(
                {"weighting": self.weighting, "ic_window": self.ic_window, "ic_min": self.ic_min}
                if self.weighting != "equal"
                else {}
            ),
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
        fw: dict[str, float] = {}
        if self.weighting == "trailing_ic":
            self._record_period_ics(pit)
            fw = trailing_ic_weights(self.period_ics, list(scores), self.ic_window, self.ic_min)
        counts: dict[str, list[tuple[float, float]]] = {}
        for f, z in scores.items():
            for t, v in z.items():
                counts.setdefault(t, []).append((fw.get(f, 0.0) if fw else 1.0, v))
        need = min(self.min_factors, len(scores))
        composite = zscore(
            {
                t: sum(w * v for w, v in wv) / sum(w for w, _ in wv)
                for t, wv in counts.items()
                if len(wv) >= need and sum(w for w, _ in wv) > 0
            }
        )

        # Risk model on the last year of daily total returns.
        sessions = calendar.sessions(calendar.sessions_before(pit.session, LOOKBACK), pit.session)
        closes = {
            t: {b.session: b.close for b in pit.bars(t, sessions[0], pit.session, "total")}
            for t in composite
        }
        kept, returns = return_matrix(closes, sessions, MIN_OBS)
        if len(kept) < 10:
            self.decisions.append(Decision(pit.session, {}, scores, sectors, {}, "too few", fw))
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
            self.decisions.append(Decision(pit.session, held, scores, sectors, {}, str(e), fw))
            return held
        weights = {t: float(x) for t, x in zip(kept, w, strict=True) if x != 0.0}
        self.decisions.append(
            Decision(
                pit.session,
                weights,
                scores,
                {t: sectors.get(t) for t in kept},
                {t: float(b) for t, b in zip(kept, beta, strict=True)},
                factor_weights=fw,
            )
        )
        return weights

    def _record_period_ics(self, pit: PointInTime) -> None:
        """Add the IC of the last holding period, which ends at this decision's close."""
        if not self.decisions:
            return
        last = self.decisions[-1]
        if self.period_ics and self.period_ics[-1].start == last.session:
            return
        tickers = sorted({t for z in last.scores.values() for t in z})
        returns: dict[str, float] = {}
        for t in tickers:
            # Follow the stock, not the ticker: a rename since the decision carries it on.
            now = pit.ticker_now(t, last.session)
            bars = pit.bars(now, last.session, pit.session, "total")
            if bars and bars[0].session == last.session and bars[0].close > 0:
                returns[t] = bars[-1].close / bars[0].close - 1  # held at its last close
        ics: dict[str, float] = {}
        for f, z in last.scores.items():
            value = rank_ic(z, returns)
            if value is not None:
                ics[f] = value
        self.period_ics.append(PeriodIC(last.session, pit.session, ics))
