"""The signal test (G1) and the check that it could find an effect at all (step A)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

from praxis.study.panel import Panel, design
from praxis.study.regression import Floats, one_sided_p
from praxis.study.spec import (
    HYPOTHESES,
    PLACEBO_LEVEL,
    POWER_SEED,
    SIMULATIONS,
    YEARS,
    YEARS_NEEDED,
    Hypothesis,
)

BP = 1e4


@dataclass(frozen=True)
class Estimate:
    """``c`` for one sample and outcome. ``effect_bp`` restates it: what one standard
    deviation more flow intensity adds, in the day's direction, on an average day."""

    c: float
    se: float
    p: float  # one-sided, in the predicted direction
    effect_bp: float
    effect_se_bp: float
    rows: int
    days: int
    by_year: dict[int, float]

    def years_agreeing(self, sign: int) -> int:
        return sum(1 for y, c in self.by_year.items() if y in YEARS and sign * c > 0)


def usable(panel: Panel, outcome: str) -> tuple[Panel, Floats]:
    y: Floats = getattr(panel, outcome)
    mask = ~np.isnan(y)
    return panel.keep(mask), y[mask]


def estimate(panel: Panel, outcome: str, sign: int) -> Estimate:
    rows, y = usable(panel, outcome)
    fit = design(rows).fit(y)
    c, se = fit.coefficient("c")
    yearly = design(rows, c_by_year=True).fit(y)
    by_year = {int(n[2:]): float(b) for n, b in zip(yearly.names, yearly.beta, strict=True)
               if n.startswith("c_")}  # fmt: skip
    scale = float(np.mean(np.abs(rows.r_day))) * BP
    return Estimate(c, se, one_sided_p(c, se, sign), c * scale, se * scale, fit.rows,
                    fit.clusters, by_year)  # fmt: skip


@dataclass(frozen=True)
class Verdict:
    hypothesis: str
    significant: bool
    years_agreeing: int
    stable: bool
    placebos_clean: bool
    passed: bool


def judge(h: Hypothesis, real: Estimate, placebos: dict[str, Estimate]) -> Verdict:
    """G1 for one hypothesis. ``placebos`` were estimated with the hypothesis's own sign."""
    if set(placebos) != set(h.placebos):
        raise ValueError(f"{h.name} needs the placebos {h.placebos}, got {sorted(placebos)}")
    return _judge(
        h, real.c, real.p, real.years_agreeing(h.sign), [(e.c, e.p) for e in placebos.values()]
    )


def _judge(
    h: Hypothesis, c: float, p: float, agreeing: int, placebos: Sequence[tuple[float, float]]
) -> Verdict:
    significant = h.sign * c > 0 and p < h.level
    stable = agreeing >= YEARS_NEEDED
    clean = all(q >= PLACEBO_LEVEL and h.sign * c > h.sign * other for other, q in placebos)
    return Verdict(h.name, significant, agreeing, stable, clean, significant and stable and clean)


# --- step A ----------------------------------------------------------------------------


class _Flipped:
    """One sample's regression with each day's outcomes turned upside down at random."""

    def __init__(self, panel: Panel, outcome: str):
        self.rows, self.y = usable(panel, outcome)
        self.design = design(self.rows)

    def outcomes(self, flips: dict[int, float]) -> Floats:
        signs = np.array([flips[d] for d in self.rows.day.tolist()], dtype=np.float64)
        out: Floats = self.y * signs
        return out


def power(
    panels: dict[str, Panel], h: Hypothesis, effects_bp: Sequence[float],
    simulations: int = SIMULATIONS, seed: int = POWER_SEED,
) -> list[dict[str, float]]:  # fmt: skip
    """How often an effect of each size passes G1, placebos included.

    Every simulation turns each day's outcomes upside down with probability one half: all
    ETFs and all placebos together. That removes any real link between the signal and the
    direction of the outcome, and keeps what makes the test hard: volatile days stay
    volatile, and the ETFs still move together. The effect is then added to the primary
    sample at the size asked for. Every size sees the same simulations.
    """
    real = _Flipped(panels["primary"], h.outcome)
    placebos = [_Flipped(panels[n], h.outcome) for n in h.placebos]
    yearly = design(real.rows, c_by_year=True)
    places = [i for i, n in enumerate(yearly.names) if n.startswith("c_")]
    pressure = real.rows.z * real.rows.r_day
    per_bp = h.sign / BP / float(np.mean(np.abs(real.rows.r_day)))
    # A planted c moves the estimates by exactly c, for all years and for each one.
    days = sorted({d for s in (real, *placebos) for d in s.rows.day.tolist()})
    rng = np.random.default_rng([seed, [x.name for x in HYPOTHESES].index(h.name)])
    marks = np.zeros((len(effects_bp), 3))
    for _ in range(simulations):
        flips = dict(zip(days, rng.choice((-1.0, 1.0), size=len(days)).tolist(), strict=True))
        others = []
        for s in placebos:
            c, se = s.design.fit(s.outcomes(flips)).coefficient("c")
            others.append((c, one_sided_p(c, se, h.sign)))
        noise = real.outcomes(flips)
        by_year = yearly.coefficients(noise)[places]
        for i, effect in enumerate(effects_bp):
            planted = per_bp * effect
            c, se = real.design.fit(noise + planted * pressure).coefficient("c")
            agreeing = int(np.sum(h.sign * (by_year + planted) > 0))
            v = _judge(h, c, one_sided_p(c, se, h.sign), agreeing, others)
            marks[i] += (v.significant, v.significant and v.stable, v.passed)
    return [
        {"effect_bp": x, "significant": float(m[0]), "and_stable": float(m[1]), "g1": float(m[2])}
        for x, m in zip(effects_bp, marks / simulations, strict=True)
    ]


def describe(panel: Panel) -> dict[str, object]:
    """How much flow intensity varies, and how far the regressors overlap. No outcome."""
    out: dict[str, object] = {}
    for i, s in enumerate(panel.symbols):
        p = panel.keep(panel.symbol == i)
        if not len(p):
            continue
        out[s] = {
            "rows": len(p),
            "intensity_mean": float(np.mean(p.intensity)),
            "intensity_cv": float(np.std(p.intensity) / np.mean(p.intensity)),
            "z_sd": float(np.std(p.z)),
            "corr_r_and_pressure": float(np.corrcoef(p.r_day, p.pressure)[0, 1]),
            "corr_r_and_z_r": float(np.corrcoef(p.r_day, p.z * p.r_day)[0, 1]),
        }
    names, x = design(panel).names, design(panel).x
    i = names.index("c")
    others = np.delete(x, i, axis=1)
    fitted = others @ np.linalg.lstsq(others, x[:, i], rcond=None)[0]
    left = x[:, i] - fitted
    out["share_of_z_r_left_after_other_regressors"] = float(left @ left / (x[:, i] @ x[:, i]))
    return out


def as_json(e: Estimate) -> dict[str, Any]:
    return asdict(e) | {"by_year": {str(k): v for k, v in e.by_year.items()}}


def hypothesis(name: str) -> Hypothesis:
    return next(h for h in HYPOTHESES if h.name == name)
