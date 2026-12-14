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

P12a's blends add sleeves (``praxis.signals.sleeves``) to the composite, by fixed weights
(``blend``) or by a combiner such as ridge (``combine``). A sleeve with ``changes_on`` is
event-driven: between month ends the strategy also decides at each close where it says
its scores change, re-combining its new scores with every other input and the risk model
held at their latest month-end values. Without such a sleeve nothing changes.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from praxis import calendar
from praxis.backtest.pit import PointInTime
from praxis.backtest.strategy import Book
from praxis.portfolio.optimise import Constraints, OptimisationError, Problem, optimise
from praxis.portfolio.risk_model import RiskModel, betas, ledoit_wolf, return_matrix
from praxis.research.ic import rank_ic
from praxis.signals.factors import FACTORS, cross_section, zscore

LOOKBACK = 252
MIN_OBS = 200

Sleeve = Callable[[PointInTime, Sequence[str]], dict[str, float]]
Combiner = Callable[[date, Mapping[str, Mapping[str, float]]], dict[str, float]]
INCUMBENT = "incumbent"


def blend_scores(
    incumbent: Mapping[str, float],
    sleeves: Mapping[str, Mapping[str, float]],
    weights: Mapping[str, float],
) -> dict[str, float]:
    """P12a's blends: ``weights`` maps ``"incumbent"`` and sleeve names to their shares.

    Every blend, a standalone sleeve included, scores the stocks the incumbent composite
    scores; where a sleeve has no score for a stock, the stock's incumbent score takes that
    sleeve's share. The result is re-standardised.
    """
    named = [k for k in weights if k != INCUMBENT]
    out: dict[str, float] = {}
    for t, base in incumbent.items():
        out[t] = weights.get(INCUMBENT, 0.0) * base + sum(
            weights[k] * sleeves[k].get(t, base) for k in named
        )
    return zscore(out)


@dataclass(frozen=True)
class Decision:
    session: date
    weights: dict[str, float]
    scores: dict[str, dict[str, float]]  # factor -> ticker -> z
    sectors: dict[str, str | None]
    betas: dict[str, float]
    note: str = ""
    factor_weights: dict[str, float] = field(default_factory=dict)  # empty: equal
    sleeve_scores: dict[str, dict[str, float]] = field(default_factory=dict)  # sleeve -> z


@dataclass(frozen=True)
class _MonthEnd:
    """What an event decision holds fixed: the last month end's inputs and risk model."""

    session: date
    tickers: list[str]
    incumbent: dict[str, float]
    sleeves: dict[str, dict[str, float]]
    kept: list[str]
    risk: RiskModel
    beta: np.ndarray
    vol: np.ndarray
    sectors: dict[str, str | None]
    scores: dict[str, dict[str, float]]
    fw: dict[str, float]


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
    blend: Mapping[str, float] = field(default_factory=dict)  # empty: the incumbent alone
    sleeves: Mapping[str, Sleeve] = field(default_factory=dict)
    sleeve_version: int = 0
    combine: Combiner | None = None  # replaces the fixed blend
    combine_name: str = ""
    combine_inputs: Sequence[str] = ()
    decisions: list[Decision] = field(default_factory=list)
    period_ics: list[PeriodIC] = field(default_factory=list)
    _month: _MonthEnd | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.weighting not in ("equal", "trailing_ic"):
            raise ValueError(f"unknown weighting {self.weighting!r}")
        if self.blend and self.combine:
            raise ValueError("give a blend or a combiner, not both")
        if self.combine and not self.combine_name:
            raise ValueError("a combiner needs a name for the registry")
        missing = [k for k in self.inputs if k not in self.sleeves]
        if missing:
            raise ValueError(f"no sleeve given for {', '.join(missing)}")
        if self.blend and abs(sum(self.blend.values()) - 1.0) > 1e-9:
            raise ValueError("blend weights must add up to 1")

    @property
    def inputs(self) -> list[str]:
        """The sleeves this configuration reads, in order."""
        names = self.combine_inputs if self.combine else self.blend
        return sorted(k for k in names if k != INCUMBENT)

    @property
    def event_inputs(self) -> list[str]:
        return [k for k in self.inputs if hasattr(self.sleeves[k], "changes_on")]

    def decides_on(self, session: date) -> bool:
        """Whether to decide at this close between scheduled rebalances: only once a month
        end has been decided, and only where an event-driven sleeve's scores change."""
        m = self._month
        return m is not None and any(
            self.sleeves[k].changes_on(session, (m.session, m.kept))  # type: ignore[attr-defined]
            for k in self.event_inputs
        )

    def _combined(
        self,
        session: date,
        composite: Mapping[str, float],
        sleeves: Mapping[str, Mapping[str, float]],
    ) -> dict[str, float]:
        if self.combine is not None:
            return zscore(self.combine(session, {INCUMBENT: composite, **sleeves}))
        return blend_scores(composite, sleeves, self.blend)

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
            # Likewise only for a blend, so the incumbent keeps its hash.
            **(
                {"blend": dict(sorted(self.blend.items())), "sleeve_version": self.sleeve_version}
                if self.blend
                else {}
            ),
            **(
                {
                    "combine": self.combine_name,
                    "inputs": [INCUMBENT, *self.inputs],
                    "sleeve_version": self.sleeve_version,
                }
                if self.combine
                else {}
            ),
            **({"event_decisions": self.event_inputs} if self.event_inputs else {}),
        }

    def target_weights(self, pit: PointInTime, book: Book) -> Mapping[str, float]:
        month_end = calendar.next_session(pit.session).month != pit.session.month
        if not month_end and self._month is not None and self.event_inputs:
            return self._event_decision(pit, book, self._month)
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
        sleeve_scores: dict[str, dict[str, float]] = {}
        incumbent = dict(composite)
        if self.inputs:
            sleeve_scores = {k: self.sleeves[k](pit, tickers) for k in self.inputs}
            composite = self._combined(pit.session, incumbent, sleeve_scores)
        # Recorded on every decision, so research can rebuild every blend's inputs.
        recorded = {**sleeve_scores, INCUMBENT: incumbent} if self.inputs else {}

        # Risk model on the last year of daily total returns.
        sessions = calendar.sessions(calendar.sessions_before(pit.session, LOOKBACK), pit.session)
        closes = {
            t: {b.session: b.close for b in pit.bars(t, sessions[0], pit.session, "total")}
            for t in composite
        }
        kept, returns = return_matrix(closes, sessions, MIN_OBS)
        if len(kept) < 10:
            self.decisions.append(
                Decision(pit.session, {}, scores, sectors, {}, "too few", fw, recorded)
            )
            self._month = None
            return {}
        market = returns.mean(axis=1)
        beta = betas(returns, market)
        risk = ledoit_wolf(kept, returns)
        vol = np.sqrt(np.maximum(np.diag(risk.covariance()), 1e-12)) * math.sqrt(self.horizon_days)
        zs = np.array([composite[t] for t in kept])
        alpha = self.ic * vol * zs / self.horizon_days  # per day, to match the daily risk
        if self.event_inputs:
            self._month = _MonthEnd(
                pit.session, tickers, incumbent,
                {k: v for k, v in sleeve_scores.items() if k not in self.event_inputs},
                kept, risk, beta, vol, {t: sectors.get(t) for t in kept}, scores, fw,
            )  # fmt: skip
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
            self.decisions.append(
                Decision(pit.session, held, scores, sectors, {}, str(e), fw, recorded)
            )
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
                sleeve_scores=recorded,
            )
        )
        return weights

    def _event_decision(self, pit: PointInTime, book: Book, m: _MonthEnd) -> Mapping[str, float]:
        """Between month ends: the event-driven sleeves' new scores, combined with every
        other input as it stood at the last month end, through the same optimiser and the
        month-end risk model, starting from the current book.

        Each month-end stock is followed to its ticker at this close (a rename since the
        month end carries it on), and a stock no longer in the index is left out, so its
        target is zero and it is sold."""
        members = pit.members()
        now = {t: pit.ticker_now(t, m.session) for t in m.tickers}
        index = [i for i, t in enumerate(m.kept) if now[t] in members]
        kept = [m.kept[i] for i in index]
        scored = sorted({now[t] for t in m.tickers if now[t] in members})
        fresh: dict[str, dict[str, float]] = {}
        for k in self.event_inputs:
            got = self.sleeves[k](pit, scored)
            fresh[k] = {t: got[now[t]] for t in m.tickers if now[t] in got}
        sleeves = {**m.sleeves, **fresh}
        # Stocks that have left the index take no part in the combination either.
        stay = {t for t in m.tickers if now[t] in members}
        composite = self._combined(
            pit.session,
            {t: v for t, v in m.incumbent.items() if t in stay},
            {k: {t: v for t, v in z.items() if t in stay} for k, z in sleeves.items()},
        )
        recorded = {**sleeves, INCUMBENT: dict(m.incumbent)}
        zs = np.array([composite.get(t, 0.0) for t in kept])
        alpha = self.ic * m.vol[index] * zs / self.horizon_days
        risk = RiskModel(
            tuple(now[t] for t in kept), m.risk.demeaned[:, index], m.risk.mu, m.risk.delta
        )
        beta = m.beta[index]
        sectors = {now[t]: m.sectors.get(t) for t in kept}
        problem = Problem(
            alpha=alpha,
            risk=risk,
            beta=beta,
            sectors=[m.sectors.get(t) for t in kept],
            current=np.array([book.weight(now[t]) for t in kept]),
            risk_aversion=self.risk_aversion,
            turnover_cost=self.turnover_cost / self.horizon_days,
        )
        try:
            w = optimise(problem, self.constraints)
        except OptimisationError as e:
            held = {t: book.weight(t) for t in book.shares if t in members}
            self.decisions.append(
                Decision(pit.session, held, m.scores, sectors, {}, f"event: {e}", m.fw, recorded)
            )
            return held
        weights = {now[t]: float(x) for t, x in zip(kept, w, strict=True) if x != 0.0}
        self.decisions.append(
            Decision(
                pit.session, weights, m.scores, sectors,
                {now[t]: float(b) for t, b in zip(kept, beta, strict=True)},
                "event", m.fw, recorded,
            )
        )  # fmt: skip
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
