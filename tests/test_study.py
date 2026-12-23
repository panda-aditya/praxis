"""The regression, the pass marks, and that a planted effect is found."""

from __future__ import annotations

import importlib
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from praxis import calendar, holdout
from praxis.config import REPO_ROOT
from praxis.evaluation.trials import Registry, RegistryError
from praxis.flow import signal
from praxis.market import DEVELOPMENT
from praxis.study import final, spec
from praxis.study.panel import Panel, design
from praxis.study.regression import Design, one_sided_p
from praxis.study.report import coverage, uncovered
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


# --- the holdout run ---------------------------------------------------------------------


def registry_with_results(path: Path, passed: float = 0.0) -> Registry:
    registry = Registry(path)
    for h in spec.HYPOTHESES:
        registry.record_run("r", final.development_config(h.name), {"passed": passed})
    return registry


def test_the_unlock_needs_every_development_result(tmp_path: Path) -> None:
    empty = Registry(tmp_path / "a.jsonl")
    with pytest.raises(RegistryError, match="no development result"):
        final.unlock(empty, "x")
    with pytest.raises(RegistryError, match="strategies must be settled"):
        final.unlock(registry_with_results(tmp_path / "b.jsonl", passed=1.0), "x")


def test_the_holdout_opens_once_and_runs_once() -> None:
    registry = registry_with_results(holdout.REGISTRY)
    with pytest.raises(RegistryError, match="isn't unlocked"):
        final.ready(registry)
    assert not holdout.is_open()
    final.unlock(registry, "x")
    assert holdout.is_open()
    with pytest.raises(RegistryError, match="unlocked once"):
        final.unlock(registry, "x")
    final.ready(registry)


def test_changed_code_needs_an_amendment_and_only_before_a_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = registry_with_results(holdout.REGISTRY)
    with pytest.raises(RegistryError, match="isn't unlocked"):
        final.amend(registry, "x", "a reason")
    final.unlock(registry, "x")
    monkeypatch.setattr(final, "frozen_code", lambda: "changed")
    with pytest.raises(RegistryError, match="changed after the unlock"):
        final.ready(registry)
    # a second unlock is refused whatever its configuration
    with pytest.raises(RegistryError, match="unlocked once"):
        final.unlock(registry, "x")
    with pytest.raises(RegistryError, match="needs a reason"):
        final.amend(registry, "x", " ")
    final.amend(registry, "x", "a split the vendor lists twice")
    final.ready(registry)
    registry.record_run("holdout H1", final.run_config("H1"), {"c": 1.0})
    monkeypatch.setattr(final, "frozen_code", lambda: "changed again")
    with pytest.raises(RegistryError, match="nothing about the run can change"):
        final.amend(registry, "x", "another")


def test_the_code_fingerprint_sees_any_change_but_not_line_endings(tmp_path: Path) -> None:
    for folder in ("praxis", "jobs"):
        (tmp_path / folder).mkdir()
    file = tmp_path / "praxis" / "a.py"
    file.write_bytes(b"x = 1\n")
    before = final.frozen_code(tmp_path)
    file.write_bytes(b"x = 1\r\n")
    assert final.frozen_code(tmp_path) == before
    file.write_bytes(b"x = 2\n")
    assert final.frozen_code(tmp_path) != before


def development_report(c: float = 0.5) -> dict[str, Any]:
    real = {"c": c, "se": 1.0, "effect_bp": 2.0, "effect_se_bp": 4.0, "p": 0.3}
    return {
        "specification": spec.fingerprint(),
        "hypotheses": {h.name: {"real": dict(real)} for h in spec.HYPOTHESES},
    }


def registered_development(path: Path) -> Registry:
    registry = Registry(path)
    metrics = {"passed": 0.0, "c": 0.5, "se": 1.0, "effect_bp": 2.0, "p_one_sided": 0.3}
    for h in spec.HYPOTHESES:
        registry.record_run("r", final.development_config(h.name), metrics)
    return registry


def test_the_development_report_must_be_the_registered_one(tmp_path: Path) -> None:
    registry = registered_development(tmp_path / "r.jsonl")
    assert final.development_estimates(registry, development_report())["H1"]["c"] == 0.5
    with pytest.raises(RegistryError, match="isn't the registered result"):
        final.development_estimates(registry, development_report(c=-0.5))


def test_a_crash_while_registering_loses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "jobs"))
    job = importlib.import_module("holdout")
    monkeypatch.setattr(job, "OUT", tmp_path / "holdout.json")
    monkeypatch.setattr(job, "text", lambda report: "text")
    registry = registered_development(holdout.REGISTRY)
    final.unlock(registry, "x")
    fits: list[int] = []

    def evaluated(*_: object) -> dict[str, Any]:
        fits.append(1)
        found = development_report(c=0.25)["hypotheses"]
        for h in found.values():
            h["development"] = {"c": 0.5}
        return {"specification": spec.fingerprint(), "frozen_code": final.frozen_code(),
                "code": "x", "hypotheses": found}  # fmt: skip

    monkeypatch.setattr(job, "evaluated", evaluated)
    real = Registry.record_run
    calls: list[str] = []

    def crashing(self: Registry, name: str, *args: Any, **more: Any) -> Any:
        calls.append(name)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(self, name, *args, **more)

    monkeypatch.setattr(Registry, "record_run", crashing)
    with pytest.raises(KeyboardInterrupt):
        job.run(tmp_path, tmp_path)
    assert len(final.results(Registry(holdout.REGISTRY))) == 1
    monkeypatch.setattr(Registry, "record_run", real)
    job.run(tmp_path, tmp_path)
    job.run(tmp_path, tmp_path)
    assert fits == [1]
    assert [t.metrics["c"] for t in final.results(Registry(holdout.REGISTRY))] == [0.25] * 3
    # without the saved numbers there is no second evaluation
    (tmp_path / "holdout.json").unlink()
    with pytest.raises(SystemExit, match="has been run"):
        job.run(tmp_path, tmp_path)


def test_coverage_names_what_is_missing() -> None:
    days = calendar.sessions(date(2022, 1, 3), date(2023, 12, 29))
    expected = days[signal.VOLUME_SESSIONS + signal.HISTORY :]
    n = len(expected)
    zero, outcome = np.zeros(n), np.zeros(n)
    outcome[3] = outcome[-1] = np.nan
    panel = Panel(("SPY",), np.zeros(n, dtype=np.int64),
                  np.array([d.toordinal() for d in expected]),
                  np.array([d.year for d in expected]),
                  zero, zero, zero, zero, zero, outcome, outcome)  # fmt: skip
    span = (days[0], days[0], days[-1])
    full = coverage({"primary": panel}, *span)
    gap = [expected[3].isoformat()]
    assert full["primary SPY"] == {
        "sessions": n, "missing": {"next_open": gap, "next_close": gap}
    }  # fmt: skip
    assert not uncovered(full, 0.01)
    cut = coverage({"primary": panel.keep(np.arange(n) >= 20)}, *span)
    assert cut["primary SPY"]["missing"]["row"] == [d.isoformat() for d in expected[:20]]
    assert "20 of" in uncovered(cut, 0.01)[0]


def test_the_holdout_follows_the_development_period_without_a_gap() -> None:
    assert calendar.next_session(DEVELOPMENT[1]) == final.PERIOD[0]
    warm = calendar.sessions(final.HISTORY_FROM, DEVELOPMENT[1])
    assert len(warm) >= signal.VOLUME_SESSIONS + 1 + signal.HISTORY


def test_the_reference_year_in_the_holdout_is_its_first() -> None:
    p = made_up()
    names = design(replace(p, year=p.year + 7)).names
    assert "d_2024" not in names
    assert "d_2025" in names
