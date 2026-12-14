"""P12a's ridge procedure and the statistics its rules are judged on.

Ridge (registered once with this whole procedure):

- Features at each month-end decision: the incumbent composite and the four sleeve
  z-scores, exactly these five.
- Label: the executable 21-session return (``praxis.research.executable``), from the
  first open after a decision (entry) to the open 21 sessions later (the first open after
  the session 20 sessions after entry).
- Fitted at each January month-end decision on every earlier month-end decision whose label
  had ended by that decision's close and that has at least ``MIN_STOCKS`` labelled stocks,
  needing at least 36 such dates; it predicts that year's decisions, event decisions
  included. A year without a fit holds no positions.
- Inside each training window: a missing feature is imputed with its training mean;
  features are scaled by their training mean and standard deviation, then demeaned within
  each date, and the label is demeaned within each date. Each decision date carries equal
  weight (each stock ``1 / n`` of its date).
- The penalty is chosen from ``ALPHAS`` by five-fold cross-validation over contiguous
  blocks of decision dates, purged where a training label ends after a test date
  (``praxis.evaluation.walkforward.purged_kfold``), by the weighted mean squared error;
  a tie goes to the larger penalty.

Statistics: daily net returns from the equity curve, compared only on identical sessions
(the cost stress is a separate backtest with the stressed costs); annualised Sharpe by
calendar year and pooled; paired monthly returns resampled in contiguous three-month
circular blocks; incremental rank IC. Rules A-C are the pure functions at the end.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np

from praxis.backtest.engine import Result
from praxis.evaluation.stats import annualised_sharpe
from praxis.evaluation.walkforward import purged_kfold
from praxis.signals.factors import rank

ALPHAS = (0.1, 1.0, 10.0, 100.0, 1000.0)
MIN_LABELS = 36
MIN_STOCKS = 10
LABEL_SESSIONS = 21
INPUTS = 5  # the incumbent composite and four sleeves
FOLDS = 5
BLOCK = 3
DRAWS = 10_000
SEED = 20261215

Features = dict[str, dict[str, float]]  # ticker -> feature -> z


@dataclass(frozen=True)
class RidgeFit:
    fitted_on: date
    alpha: float
    names: tuple[str, ...]
    mean: np.ndarray
    scale: np.ndarray
    beta: np.ndarray
    dates: int

    def predict(self, features: Features) -> dict[str, float]:
        tickers = sorted(features)
        if not tickers:
            return {}
        x = np.array(
            [[features[t].get(n, math.nan) for n in self.names] for t in tickers], dtype=float
        )
        x = np.where(np.isnan(x), self.mean, x)
        x = (x - self.mean) / self.scale
        x = x - x.mean(axis=0)
        return dict(zip(tickers, (x @ self.beta).tolist(), strict=True))


def _design(
    dates: Sequence[date],
    features: Mapping[date, Features],
    labels: Mapping[date, Mapping[str, float]],
    names: Sequence[str],
) -> tuple[list[np.ndarray], list[np.ndarray]]:
    xs, ys = [], []
    for d in dates:
        tickers = sorted(set(features[d]) & set(labels.get(d, {})))
        xs.append(
            np.array([[features[d][t].get(n, math.nan) for n in names] for t in tickers], float)
        )
        ys.append(np.array([labels[d][t] for t in tickers], float))
    return xs, ys


def _prepare(
    xs: Sequence[np.ndarray], ys: Sequence[np.ndarray], mean: np.ndarray, scale: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    xa, ya, wa = [], [], []
    for x, y in zip(xs, ys, strict=True):
        if len(y) < 2:
            continue
        x = np.where(np.isnan(x), mean, x)
        x = (x - mean) / scale
        xa.append(x - x.mean(axis=0))
        ya.append(y - y.mean())
        wa.append(np.full(len(y), 1.0 / len(y)))
    if not xa:
        k = len(mean)
        return np.empty((0, k)), np.empty(0), np.empty(0)
    return np.vstack(xa), np.concatenate(ya), np.concatenate(wa)


def _moments(xs: Sequence[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    stacked = np.vstack([x for x in xs if len(x)])
    mean = np.nanmean(stacked, axis=0)
    mean = np.where(np.isnan(mean), 0.0, mean)
    filled = np.where(np.isnan(stacked), mean, stacked)
    scale = filled.std(axis=0)
    return mean, np.where(scale > 0, scale, 1.0)


def _solve(x: np.ndarray, y: np.ndarray, w: np.ndarray, alpha: float) -> np.ndarray:
    xw = x * w[:, None]
    a = x.T @ xw + alpha * np.eye(x.shape[1]) * w.sum() / len(w)
    return np.asarray(np.linalg.solve(a, xw.T @ y))


def usable(
    d: date, features: Mapping[date, Features], labels: Mapping[date, Mapping[str, float]]
) -> bool:
    """A training date needs at least ``MIN_STOCKS`` stocks with both features and a label."""
    return len(set(features.get(d, {})) & set(labels.get(d, {}))) >= MIN_STOCKS


def fit_ridge(
    fit_date: date,
    dates: Sequence[date],
    label_end: Mapping[date, date],
    features: Mapping[date, Features],
    labels: Mapping[date, Mapping[str, float]],
    names: Sequence[str],
) -> RidgeFit | None:
    """The fit for ``fit_date``, from decisions whose labels ended by then; None with fewer
    than ``MIN_LABELS`` usable dates."""
    if fit_date.month != 1:
        raise ValueError("ridge is fitted only at January decisions")
    if len(names) != INPUTS or len(set(names)) != INPUTS:
        raise ValueError(f"ridge takes exactly {INPUTS} inputs")
    train = sorted(
        d
        for d in set(dates)
        if d < fit_date
        and d in label_end
        and label_end[d] <= fit_date
        and usable(d, features, labels)
    )
    if len(train) < MIN_LABELS:
        return None
    xs, ys = _design(train, features, labels, names)
    best: tuple[float, float] | None = None
    splits = purged_kfold(train, [label_end[d] for d in train], FOLDS)
    for alpha in ALPHAS:
        err = 0.0
        for sp in splits:
            tr = list(sp.train)
            mean, scale = _moments([xs[i] for i in tr])
            x, y, w = _prepare([xs[i] for i in tr], [ys[i] for i in tr], mean, scale)
            beta = _solve(x, y, w, alpha)
            xt, yt, wt = _prepare([xs[i] for i in sp.test], [ys[i] for i in sp.test], mean, scale)
            if len(yt):
                err += float(np.sum(wt * (yt - xt @ beta) ** 2))
        key = (round(err, 12), -alpha)
        if best is None or key < (round(best[0], 12), -best[1]):
            best = (err, alpha)
    assert best is not None
    mean, scale = _moments(xs)
    x, y, w = _prepare(xs, ys, mean, scale)
    return RidgeFit(
        fit_date, best[1], tuple(names), mean, scale, _solve(x, y, w, best[1]), len(train)
    )


# --- statistics -----------------------------------------------------------------------------


def daily_returns(result: Result) -> dict[date, float]:
    out: dict[date, float] = {}
    for a, b in itertools.pairwise(result.days):
        if a.equity > 0:
            out[b.session] = b.equity / a.equity - 1
    return out


def in_force(fits: Mapping[date, RidgeFit | None], session: date) -> RidgeFit | None:
    """The fit a decision at ``session`` uses: the latest one fitted at or before it (None
    before the first, or when that year's fit was not eligible). A decision earlier in
    January than that January's fit still uses the year before's."""
    on = [d for d in fits if d <= session]
    return fits[max(on)] if on else None


def label_periods(dates: Sequence[date], sessions: Sequence[date]) -> dict[date, tuple[date, date]]:
    """Each decision's (decision, exit decision) pair for a 21-session label: entry at the
    first open after the decision, exit at the first open after the session 20 sessions
    after entry. ``sessions`` must cover every exit."""
    index = {d: i for i, d in enumerate(sessions)}
    out: dict[date, tuple[date, date]] = {}
    for d in dates:
        i = index[d] + LABEL_SESSIONS
        if i + 1 < len(sessions):
            out[d] = (d, sessions[i])
    return out


def aligned(a: Mapping[date, float], b: Mapping[date, float]) -> None:
    """Compared series must cover exactly the same sessions."""
    if set(a) != set(b):
        missing = sorted(set(a) ^ set(b))[:5]
        raise ValueError(f"series cover different sessions, e.g. {missing}")


def window(returns: Mapping[date, float], start: date, end: date) -> dict[date, float]:
    return {d: r for d, r in returns.items() if start <= d <= end}


def sharpe(returns: Mapping[date, float]) -> float:
    xs = [returns[d] for d in sorted(returns)]
    return annualised_sharpe(xs) if len(xs) > 2 else 0.0


def yearly_sharpe(returns: Mapping[date, float], years: Sequence[int]) -> dict[int, float]:
    return {y: sharpe({d: r for d, r in returns.items() if d.year == y}) for y in years}


def monthly(returns: Mapping[date, float]) -> dict[tuple[int, int], float]:
    out: dict[tuple[int, int], float] = {}
    for d in sorted(returns):
        k = (d.year, d.month)
        out[k] = (1 + out.get(k, 0.0)) * (1 + returns[d]) - 1
    return out


def total(returns: Mapping[date, float]) -> float:
    return math.prod(1 + r for r in returns.values()) - 1


@dataclass(frozen=True)
class Paired:
    sharpe_diff: float  # annualised Sharpe of the challenger minus the incumbent's, monthly
    low: float  # 5th percentile of the bootstrap difference
    high: float  # 95th
    p_positive: float


def _monthly_sharpe(xs: np.ndarray) -> float:
    sd = xs.std(ddof=1)
    return float(xs.mean() / sd * math.sqrt(12)) if sd > 0 else 0.0


def paired_bootstrap(
    challenger: Mapping[tuple[int, int], float],
    incumbent: Mapping[tuple[int, int], float],
    draws: int = DRAWS,
    block: int = BLOCK,
    seed: int = SEED,
) -> Paired:
    if set(challenger) != set(incumbent):
        raise ValueError("paired series cover different months")
    months = sorted(challenger)
    a = np.array([challenger[m] for m in months])
    b = np.array([incumbent[m] for m in months])
    n = len(months)
    rng = np.random.default_rng(seed)
    blocks = math.ceil(n / block)
    diffs = np.empty(draws)
    for k in range(draws):
        starts = rng.integers(0, n, blocks)
        idx = ((starts[:, None] + np.arange(block)[None, :]) % n).ravel()[:n]
        diffs[k] = _monthly_sharpe(a[idx]) - _monthly_sharpe(b[idx])
    return Paired(
        _monthly_sharpe(a) - _monthly_sharpe(b),
        float(np.percentile(diffs, 5)),
        float(np.percentile(diffs, 95)),
        float((diffs > 0).mean()),
    )


def yearly_pnl(days: Sequence[Any], years: Sequence[int]) -> dict[int, float]:
    """Each year's change in a book's equity, in dollars: its last close of the year
    against its last close before the year (its starting equity for the first year)."""
    out: dict[int, float] = {}
    for y in years:
        before = [d.equity for d in days if d.session.year < y]
        during = [d.equity for d in days if d.session.year == y]
        if during:
            out[y] = during[-1] - (before[-1] if before else during[0])
    return out


def paired_pnl_years(
    challenger: Sequence[Any], incumbent: Sequence[Any], years: Sequence[int]
) -> dict[int, float]:
    """Each year's paired net P&L: the challenger's dollar equity change minus the
    incumbent's (both books start from the same capital)."""
    a, b = yearly_pnl(challenger, years), yearly_pnl(incumbent, years)
    return {y: a[y] - b[y] for y in years if y in a and y in b}


def paired_years(
    challenger: Mapping[date, float], incumbent: Mapping[date, float], years: Sequence[int]
) -> dict[int, float]:
    """Each year's challenger total return minus the incumbent's."""
    return {
        y: total({d: r for d, r in challenger.items() if d.year == y})
        - total({d: r for d, r in incumbent.items() if d.year == y})
        for y in years
    }


def _spearman(a: Sequence[float], b: Sequence[float]) -> float:
    ra = rank({str(i): v for i, v in enumerate(a)})
    rb = rank({str(i): v for i, v in enumerate(b)})
    x = np.array([ra[str(i)] for i in range(len(a))])
    y = np.array([rb[str(i)] for i in range(len(b))])
    sx, sy = x.std(), y.std()
    return float(((x - x.mean()) * (y - y.mean())).mean() / (sx * sy)) if sx > 0 and sy > 0 else 0.0


def incremental_ic(
    sleeve: Mapping[str, float], incumbent: Mapping[str, float], label: Mapping[str, float]
) -> float | None:
    """Rank IC of the sleeve's score residualised against the incumbent's.

    The residual is a least-squares fit with intercept across every stock both score at the
    decision, before any label is known; only then is it joined to the labels. None with
    fewer than ``MIN_STOCKS`` labelled stocks or no dispersion left."""
    both = sorted(set(sleeve) & set(incumbent))
    if len(both) < MIN_STOCKS:
        return None
    s = np.array([sleeve[t] for t in both])
    c = np.array([incumbent[t] for t in both])
    x = np.column_stack([np.ones(len(c)), c])
    coef, *_ = np.linalg.lstsq(x, s, rcond=None)
    resid = dict(zip(both, (s - x @ coef).tolist(), strict=True))
    tickers = [t for t in both if t in label]
    if len(tickers) < MIN_STOCKS:
        return None
    r = np.array([resid[t] for t in tickers])
    if r.std() <= 1e-12 * max(1.0, float(np.abs(s).max())):
        return None
    return _spearman(r.tolist(), [label[t] for t in tickers])


# --- the rules, fixed in the plan ---------------------------------------------------------


@dataclass(frozen=True)
class Versus:
    """A configuration against its comparator over the development years."""

    sharpe_diff: float  # pooled net Sharpe difference
    positive_years: int  # paired net return positive, of six
    stressed_paired_return: float  # paired net return with stressed costs


def rule_a(pooled_ic: float | None, yearly_ic: Mapping[int, float | None], blend: Versus) -> bool:
    """A sleeve passes the screen: incremental IC positive pooled and in four of six years,
    and its 75/25 blend at least +0.10 net Sharpe ahead of the incumbent."""
    return (
        pooled_ic is not None
        and pooled_ic > 0
        and sum(1 for v in yearly_ic.values() if v is not None and v > 0) >= 4
        and blend.sharpe_diff >= 0.10
    )


def rule_b(fitted_years: int, years: int, vs_fixed: Versus) -> bool:
    """Ridge is kept: fitted in every development year, at least +0.15 pooled net Sharpe over
    the fixed blend, paired net return positive in four of six years, and positive under
    the cost stress."""
    return (
        fitted_years == years
        and vs_fixed.sharpe_diff >= 0.15
        and vs_fixed.positive_years >= 4
        and vs_fixed.stressed_paired_return > 0
    )


def rule_c(vs_incumbent: Versus, deflated: float, incumbent_deflated: float) -> bool:
    """The challenger advances to the prospective test (rule D, which alone can switch
    anything): at least +0.15 pooled net Sharpe over the incumbent, paired return positive
    under the cost stress, and a higher deflated Sharpe on the final registry."""
    return (
        vs_incumbent.sharpe_diff >= 0.15
        and vs_incumbent.stressed_paired_return > 0
        and deflated > incumbent_deflated
    )
