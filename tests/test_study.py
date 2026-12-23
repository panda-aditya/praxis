"""The regression, the pass marks, and that a planted effect is found."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from praxis.study import spec
from praxis.study.panel import Panel, design
from praxis.study.regression import Design, one_sided_p
from praxis.study.signal_test import Estimate, estimate, hypothesis, judge, power


def made_up(c: float = 0.0, seed: int = 0, days: int = 1750, noise: float = 0.002) -> Panel:
    """Four ETFs that share most of each day's move."""
    rng = np.random.default_rng(seed)
    n = 4 * days
    day = np.repeat(np.arange(days), 4)
    r = np.repeat(rng.normal(0, 0.01, days), 4) + rng.normal(0, 0.003, n)
    z = np.repeat(rng.normal(0, 1, days), 4) * 0.5 + rng.normal(0, 1, n)
    year = 2017 + day * 7 // days
    slope = 0.02 + 0.01 * (year - 2017)
    y = 1e-4 + slope * r + 5e-5 * z + c * z * r
    y = y + np.repeat(rng.normal(0, noise, days), 4) + rng.normal(0, noise / 4, n)
    return Panel(
        spec.PRIMARY, np.tile(np.arange(4), days), day, year, r, np.ones(n), z, z * r, y, -y, y
    )


def test_ols_and_clustered_errors_match_a_direct_calculation() -> None:
    rng = np.random.default_rng(3)
    x = np.column_stack([np.ones(12), rng.normal(size=12)])
    y = rng.normal(size=12)
    clusters = np.array([5, 1, 1, 2, 2, 5, 3, 3, 4, 4, 5, 1])
    got = Design(x, ["a", "b"], clusters).fit(y)
    beta = np.linalg.solve(x.T @ x, x.T @ y)
    u = y - x @ beta
    meat = np.zeros((2, 2))
    for g in np.unique(clusters):
        s = x[clusters == g].T @ u[clusters == g]
        meat += np.outer(s, s)
    inverse = np.linalg.inv(x.T @ x)
    cov = 5 / 4 * 11 / 10 * inverse @ meat @ inverse
    assert got.beta == pytest.approx(beta)
    assert got.se == pytest.approx(np.sqrt(np.diag(cov)))
    assert got.clusters == 5
    with pytest.raises(ValueError, match="told apart"):
        Design(np.ones((12, 2)), ["a", "b"], clusters)


def test_one_sided_p_values() -> None:
    assert one_sided_p(1.6448536, 1.0, +1) == pytest.approx(0.05, abs=1e-6)
    assert one_sided_p(1.6448536, 1.0, -1) == pytest.approx(0.95, abs=1e-6)


def test_the_design_has_a_reference_year_and_no_duplicate_columns() -> None:
    p = made_up()
    names = design(p).names
    assert "d_2017" not in names
    assert "d_2018" in names
    assert "d_2023" in names
    assert sum(n.startswith("c_") for n in design(p, c_by_year=True).names) == 7


def test_a_planted_c_is_recovered() -> None:
    got = estimate(made_up(c=0.05), "to_close", +1)
    assert abs(got.c - 0.05) < 3 * got.se
    assert got.p < 1e-6
    assert got.years_agreeing(+1) == 7
    assert got.rows == 7000
    assert got.days == 1750


def test_without_an_effect_the_test_fires_about_as_often_as_it_should() -> None:
    p = [estimate(made_up(seed=s, days=400), "to_close", +1).p for s in range(300)]
    assert 0.02 < np.mean(np.array(p) < 0.05) < 0.09


def test_power_rises_with_the_effect_and_is_low_without_one() -> None:
    h = hypothesis("H1")
    p = {"primary": made_up(days=700)} | {n: made_up(seed=9, days=700) for n in h.placebos}
    none, large = power(p, h, (0.0, 8.0), simulations=200)
    assert none["significant"] < 0.12
    assert none["g1"] <= none["and_stable"] <= none["significant"]
    # The placebos alone fail G1 in some simulations, however large the effect is.
    assert large["and_stable"] > 0.9
    assert 0.8 < large["g1"] < large["and_stable"]
    assert power(p, h, (0.0, 8.0), simulations=200) == [none, large]


def test_the_power_check_does_not_carry_the_real_effect() -> None:
    """A huge real effect must not show up in step A, which runs before the result is read."""
    h = hypothesis("H1")
    p = {"primary": made_up(c=0.3, days=700)} | {n: made_up(days=700) for n in h.placebos}
    assert power(p, h, (0.0,), simulations=200)[0]["significant"] < 0.12


def result(c: float, p: float, agree: int = 7) -> Estimate:
    sign = 1 if c > 0 else -1
    years = {y: sign * (1.0 if i < agree else -1.0) for i, y in enumerate(spec.YEARS)}
    return Estimate(c, 1.0, p, c, 1.0, 10, 5, years)


def test_g1_needs_every_part() -> None:
    h = hypothesis("H1")
    quiet = {k: result(0.1, 0.4) for k in h.placebos}
    assert judge(h, result(2.0, 0.01, 5), quiet).passed
    assert not judge(h, result(2.0, 0.06), quiet).passed
    assert not judge(h, result(2.0, 0.01, 4), quiet).passed
    assert not judge(h, result(-2.0, 0.01), quiet).passed
    assert not judge(h, result(2.0, 0.01), quiet | {"midcap": result(0.1, 0.049)}).passed
    assert not judge(h, result(2.0, 0.01), quiet | {"midcap": result(2.5, 0.4)}).passed
    with pytest.raises(ValueError, match="needs the placebos"):
        judge(h, result(2.0, 0.01), {})
    down = hypothesis("H2-open")
    quiet = {k: result(-0.1, 0.4) for k in down.placebos}
    assert judge(down, result(-2.0, 0.02), quiet).passed
    assert not judge(down, result(-2.0, 0.03), quiet).passed


def test_a_missing_outcome_drops_only_that_row() -> None:
    p = made_up(days=300)
    y = p.to_close.copy()
    y[5] = np.nan
    assert estimate(replace(p, to_close=y), "to_close", +1).rows == 1199


def test_the_specification_is_pinned() -> None:
    """Changing anything frozen changes this value, and that needs the author's approval."""
    assert spec.fingerprint() == "01b447e6ff970b88"
