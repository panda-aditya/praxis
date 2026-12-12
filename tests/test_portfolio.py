"""Risk model, optimiser, attribution and the factor portfolio end to end."""

from __future__ import annotations

import math
import random
from datetime import date

import numpy as np
import pytest

from praxis import calendar
from praxis.backtest.data import MemoryPrices
from praxis.backtest.engine import Config, run
from praxis.portfolio.attribution import attribute, exposures
from praxis.portfolio.optimise import Constraints, Problem, optimise
from praxis.portfolio.report import attribution, performance, render
from praxis.portfolio.risk_model import betas, ledoit_wolf, return_matrix
from praxis.portfolio.strategy import FactorPortfolio
from praxis.store.prices import Bar
from praxis.universe import Constituent, Universe

TOL = 1e-6


# --- risk model -----------------------------------------------------------------------------


def _lw_by_definition(x: np.ndarray) -> float:
    """The Ledoit-Wolf weight, from their formulas with explicit outer products."""
    t, n = x.shape
    x = x - x.mean(axis=0)
    s = x.T @ x / t
    mu = np.trace(s) / n
    d2 = np.sum((s - mu * np.eye(n)) ** 2)
    b2 = sum(np.sum((np.outer(x[k], x[k]) - s) ** 2) for k in range(t)) / t**2
    return float(min(b2, d2) / d2)


@pytest.mark.parametrize(("t", "n", "seed"), [(30, 5, 1), (8, 20, 2), (300, 10, 3)])
def test_ledoit_wolf_matches_its_definition(t: int, n: int, seed: int) -> None:
    rng = np.random.default_rng(seed)
    x = rng.normal(0, 0.01, (t, n)) + rng.normal(0, 0.01, (t, 1))
    model = ledoit_wolf([f"t{i}" for i in range(n)], x)
    assert model.delta == pytest.approx(_lw_by_definition(x), rel=1e-9)
    assert 0 <= model.delta <= 1
    cov = model.covariance()
    assert np.all(np.linalg.eigvalsh(cov) > 0)
    w = rng.normal(0, 1, n)
    assert model.variance(w) == pytest.approx(float(w @ cov @ w), rel=1e-9)


def test_fewer_periods_mean_more_shrinkage() -> None:
    rng = np.random.default_rng(5)
    # A common factor, so the true covariance is not a multiple of the identity.
    long = rng.normal(0, 0.01, (1000, 20)) + rng.normal(0, 0.01, (1000, 1))
    assert ledoit_wolf(["x"] * 20, long[:15]).delta > ledoit_wolf(["x"] * 20, long).delta


def test_beta_is_shrunk_towards_one() -> None:
    rng = np.random.default_rng(6)
    m = rng.normal(0, 0.01, 500)
    r = np.column_stack([2 * m, 0.5 * m, np.zeros(500)])
    assert betas(r, m) == pytest.approx([2 / 3 * 2 + 1 / 3, 2 / 3 * 0.5 + 1 / 3, 1 / 3])


def test_return_matrix_needs_enough_observations() -> None:
    days = [1, 2, 3, 4]
    kept, r = return_matrix({"a": {1: 10, 2: 11, 3: 11, 4: 22}, "b": {1: 5, 4: 6}}, days, 2)
    assert kept == ["a"]
    assert r[:, 0] == pytest.approx([0.1, 0.0, 1.0])


# --- optimiser ------------------------------------------------------------------------------


def _problem(seed: int, n: int = 40, turnover_cost: float = 0.0005) -> Problem:
    rng = np.random.default_rng(seed)
    x = rng.normal(0, 0.01, (120, n)) + rng.normal(0, 0.01, (120, 1))
    current = rng.normal(0, 0.01, n)
    current -= current.mean()
    return Problem(
        alpha=rng.normal(0, 0.001, n),
        risk=ledoit_wolf([f"t{i}" for i in range(n)], x),
        beta=rng.uniform(0.5, 1.5, n),
        sectors=[str(rng.choice(["a", "b", "c", "d"])) if i % 7 else None for i in range(n)],
        current=current,
        turnover_cost=turnover_cost,
    )


@pytest.mark.parametrize("seed", range(12))
def test_every_constraint_holds_on_random_inputs(seed: int) -> None:
    p = _problem(seed)
    c = Constraints(max_position=0.05, max_gross=0.8)
    w = optimise(p, c)
    assert abs(w.sum()) < TOL
    assert abs(p.beta @ w) < TOL
    for g in {s or "unknown" for s in p.sectors}:
        assert abs(sum(x for x, s in zip(w, p.sectors, strict=True) if (s or "unknown") == g)) < TOL
    assert np.max(np.abs(w)) <= c.max_position + TOL
    assert np.abs(w).sum() <= c.max_gross + TOL

    # At least as good as holding nothing, which is always feasible.
    def value(v: np.ndarray) -> float:
        risk = p.risk_aversion * p.risk.variance(v)
        return float(p.alpha @ v - risk - p.turnover_cost * np.abs(v - p.current).sum())

    assert value(w) >= value(np.zeros(len(w))) - TOL


@pytest.mark.parametrize("seed", range(4))
def test_a_higher_turnover_cost_trades_less(seed: int) -> None:
    cheap = optimise(_problem(seed, turnover_cost=0.0))
    dear = optimise(_problem(seed, turnover_cost=0.002))
    current = _problem(seed).current
    assert np.abs(dear - current).sum() <= np.abs(cheap - current).sum() + TOL


def test_no_alpha_and_no_book_means_no_positions() -> None:
    p = _problem(0)
    p = Problem(np.zeros(40), p.risk, p.beta, p.sectors, np.zeros(40))
    assert np.abs(optimise(p)).max() == 0.0


# --- attribution ----------------------------------------------------------------------------


def test_attribution_adds_up_and_recovers_factor_returns() -> None:
    rng = random.Random(4)
    tickers = [f"t{i}" for i in range(50)]
    z = {"mom": {t: rng.gauss(0, 1) for t in tickers}, "val": {t: rng.gauss(0, 1) for t in tickers}}
    returns = {t: 0.01 + 0.02 * z["mom"][t] - 0.01 * z["val"][t] for t in tickers}
    weights = {t: (0.02 if i % 2 else -0.02) for i, t in enumerate(tickers[:20])}
    sectors = {t: ("x" if i % 3 else "y") for i, t in enumerate(tickers)}
    a = attribute(weights, returns, z, sectors)
    assert a.total == pytest.approx(a.market + sum(a.factors.values()) + a.specific)
    assert a.total == pytest.approx(sum(a.sectors.values()))
    assert a.specific == pytest.approx(0.0, abs=1e-12)
    e = exposures(weights, z, sectors, {})
    assert a.factors["mom"] == pytest.approx(0.02 * e.factors["mom"])
    assert a.factors["val"] == pytest.approx(-0.01 * e.factors["val"])
    assert e.net == pytest.approx(0.0)


# --- end to end -----------------------------------------------------------------------------


def _market(n: int, start: date, end: date, seed: int) -> tuple[Universe, MemoryPrices]:
    rng = random.Random(seed)
    tickers = [f"S{i:02d}" for i in range(n)]
    bars = []
    for i, t in enumerate(tickers):
        price, drift = 50.0, (i - n / 2) * 2e-5
        for d in calendar.sessions(start, end):
            price *= math.exp(rng.gauss(drift, 0.015))
            bars.append(
                Bar(
                    t,
                    d,
                    price,
                    price * 1.01,
                    price * 0.99,
                    price,
                    1e6,
                    None,
                    None,
                    "test",
                    calendar.session_close(d),
                )
            )
    universe = Universe([Constituent(t, t, "") for t in tickers], date(2024, 12, 31), [])
    return universe, MemoryPrices(bars)


def test_the_factor_portfolio_runs_end_to_end_and_is_reproducible() -> None:
    universe, market = _market(30, date(2022, 1, 3), date(2024, 6, 28), seed=9)
    cfg = Config(date(2023, 2, 1), date(2024, 6, 28), capital=1_000_000.0, schedule="monthly")
    strategy = FactorPortfolio(constraints=Constraints(max_position=0.1, max_gross=1.0))
    result = run(strategy, market, universe, cfg)
    again = run(FactorPortfolio(constraints=strategy.constraints), market, universe, cfg)
    assert result.digest() == again.digest()

    held = [d for d in strategy.decisions if d.weights]
    assert len(held) >= 12
    for d in held:
        w = d.weights
        assert abs(sum(w.values())) < TOL
        assert abs(sum(x * d.betas[t] for t, x in w.items())) < TOL
        assert max(abs(x) for x in w.values()) <= 0.1 + TOL
        assert sum(abs(x) for x in w.values()) <= 1.0 + TOL
    assert result.fills

    perf = performance(result, trials=3, sharpe_variance=0.0004)
    assert perf.trials == 3
    # Several trials with no spread of Sharpes would deflate nothing: refused, not reported.
    with pytest.raises(ValueError, match="variance of their Sharpes"):
        performance(result, trials=3, sharpe_variance=0.0)
    assert performance(result).trials == 1
    assert 0.0 <= perf.deflated_sharpe <= 1.0
    assert perf.annual_turnover > 0
    attr, periods = attribution(strategy.decisions, market, universe)
    assert periods == len(held) - (1 if strategy.decisions[-1].weights else 0)
    assert attr.total == pytest.approx(attr.market + sum(attr.factors.values()) + attr.specific)
    text = render(strategy.name, perf, attr, periods, strategy.decisions)
    assert "deflated Sharpe" in text
    assert "factor: momentum" in text
