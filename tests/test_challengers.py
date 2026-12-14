from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from praxis import calendar
from praxis.research.challengers import (
    MIN_LABELS,
    Features,
    Versus,
    aligned,
    fit_ridge,
    in_force,
    incremental_ic,
    label_periods,
    monthly,
    paired_bootstrap,
    paired_pnl_years,
    rule_a,
    rule_b,
    rule_c,
    yearly_pnl,
)

NAMES = ["good", "n1", "n2", "n3", "n4"]


def _panel(
    n_dates: int, seed: int
) -> tuple[list[date], dict[date, Features], dict[date, dict[str, float]]]:
    rng = np.random.default_rng(seed)
    dates = [date(2017 + i // 12, i % 12 + 1, 28) for i in range(n_dates)]
    features: dict[date, Features] = {}
    labels: dict[date, dict[str, float]] = {}
    for d in dates:
        f: Features = {}
        lab: dict[str, float] = {}
        for i in range(60):
            row = {n: float(rng.normal()) for n in NAMES}
            f[f"t{i}"] = row
            lab[f"t{i}"] = 0.02 * row["good"] + rng.normal(0, 0.01) + 0.5  # a level, removed
        features[d], labels[d] = f, lab
    return dates, features, labels


def _ends(dates: list[date]) -> dict[date, date]:
    return {d: d + timedelta(days=32) for d in dates}


def test_ridge_learns_the_informative_feature_from_ended_labels_only() -> None:
    dates, features, labels = _panel(50, 1)
    end = _ends(dates)
    fit_date = date(2021, 1, 28)
    fit = fit_ridge(fit_date, dates, end, features, labels, NAMES)
    assert fit is not None
    # every earlier decision except December 2020, whose label ends after the fit date
    assert fit.dates == sum(1 for d in dates if end[d] <= fit_date)
    assert fit.dates == 47
    assert fit.beta[0] > 10 * float(np.abs(fit.beta[1:]).max())
    pred = fit.predict(features[dates[49]])
    order = sorted(pred)
    good = [features[dates[49]][t]["good"] for t in order]
    assert np.corrcoef([pred[t] for t in order], good)[0, 1] > 0.99


def test_ridge_needs_enough_completed_usable_labels() -> None:
    dates, features, labels = _panel(49, 2)
    end = _ends(dates)
    # January 2020: 36 earlier decisions, but December 2019's label has not ended
    assert MIN_LABELS == 36
    assert fit_ridge(date(2020, 1, 28), dates, end, features, labels, NAMES) is None
    assert fit_ridge(date(2021, 1, 28), dates, end, features, labels, NAMES) is not None
    # a date with too few labelled stocks does not count
    for d in dates[:13]:
        labels[d] = dict(list(labels[d].items())[:5])
    assert fit_ridge(date(2021, 1, 28), dates, end, features, labels, NAMES) is None


def test_ridge_is_fitted_in_january_on_exactly_five_inputs() -> None:
    dates, features, labels = _panel(49, 2)
    with pytest.raises(ValueError, match="January"):
        fit_ridge(date(2021, 2, 26), dates, _ends(dates), features, labels, NAMES)
    with pytest.raises(ValueError, match="exactly 5"):
        fit_ridge(date(2021, 1, 28), dates, _ends(dates), features, labels, NAMES[:2])


def test_ridge_is_deterministic_and_imputes_missing_features() -> None:
    dates, features, labels = _panel(50, 3)
    for f in features[dates[3]].values():
        f.pop("n1")
    end = _ends(dates)
    a = fit_ridge(date(2021, 1, 28), dates, end, features, labels, NAMES)
    b = fit_ridge(date(2021, 1, 28), dates, end, features, labels, NAMES)
    assert a is not None
    assert b is not None
    assert a.alpha == b.alpha
    assert np.array_equal(a.beta, b.beta)
    assert set(a.predict({"x": {"good": 1.0}})) == {"x"}


def test_labels_run_exactly_21_sessions_from_the_first_open() -> None:
    sessions = calendar.sessions(date(2024, 1, 2), date(2024, 4, 30))
    d = date(2024, 1, 31)
    (start, exit_decision) = label_periods([d], sessions)[d]
    entry = calendar.next_session(start)
    exit_open = calendar.next_session(exit_decision)
    assert sessions.index(exit_open) - sessions.index(entry) == 21
    # too near the end of the sessions given: no label
    assert label_periods([date(2024, 4, 26)], sessions) == {}


def test_series_must_cover_the_same_sessions() -> None:
    aligned({date(2024, 1, 2): 0.0}, {date(2024, 1, 2): 0.1})
    with pytest.raises(ValueError, match="different sessions"):
        aligned({date(2024, 1, 2): 0.0}, {date(2024, 1, 3): 0.1})
    with pytest.raises(ValueError, match="different months"):
        paired_bootstrap({(2024, 1): 0.0}, {(2024, 2): 0.0}, draws=10)


def test_monthly_compounds_days() -> None:
    m = monthly({date(2024, 1, 2): 0.1, date(2024, 1, 3): 0.1, date(2024, 2, 1): -0.5})
    assert m == {(2024, 1): pytest.approx(0.21), (2024, 2): -0.5}


def test_the_paired_bootstrap_is_seeded_and_centred() -> None:
    rng = np.random.default_rng(4)
    months = [(2020 + i // 12, i % 12 + 1) for i in range(72)]
    inc = {m: float(x) for m, x in zip(months, rng.normal(0, 0.02, 72), strict=True)}
    better = {m: v + 0.01 for m, v in inc.items()}
    p = paired_bootstrap(better, inc, draws=500)
    assert p == paired_bootstrap(better, inc, draws=500)
    assert p.sharpe_diff > 0
    assert p.low <= p.sharpe_diff <= p.high
    same = paired_bootstrap(inc, inc, draws=200)
    assert same.sharpe_diff == 0.0
    assert same.p_positive == 0.0


def test_incremental_ic_removes_what_the_incumbent_already_knows() -> None:
    rng = np.random.default_rng(5)
    tickers = [f"t{i}" for i in range(300)]
    inc = {t: float(rng.normal()) for t in tickers}
    new = {t: float(rng.normal()) for t in tickers}
    label = {t: inc[t] + 0.5 * new[t] for t in tickers}
    # the incumbent rescaled, plus noise unrelated to the label: nothing new
    echo = {t: 2 * inc[t] + 1 + 0.1 * float(rng.normal()) for t in tickers}
    found = incremental_ic(new, inc, label)
    assert found is not None
    assert found > 0.3
    none = incremental_ic(echo, inc, label)
    assert none is not None
    assert abs(none) < 0.15
    assert incremental_ic({"a": 1.0}, {"a": 1.0}, {"a": 1.0}) is None


def test_incremental_ic_on_an_exact_copy_is_undefined() -> None:
    inc = {f"t{i}": float(i) for i in range(30)}
    label = {t: v * 0.1 for t, v in inc.items()}
    assert incremental_ic(dict(inc), inc, label) is None


def test_incremental_ic_residualises_before_seeing_labels() -> None:
    rng = np.random.default_rng(6)
    tickers = [f"t{i}" for i in range(200)]
    inc = {t: float(rng.normal()) for t in tickers}
    new = {t: float(rng.normal()) + inc[t] for t in tickers}
    full = {t: float(rng.normal()) for t in tickers}
    some = {t: v for t, v in full.items() if t in tickers[:120]}
    # the residual is fitted on all 200 stocks; dropping labels only drops rows
    x = np.column_stack([np.ones(200), [inc[t] for t in tickers]])
    y = np.array([new[t] for t in tickers])
    coef, *_ = np.linalg.lstsq(x, y, rcond=None)
    resid = dict(zip(tickers, y - x @ coef, strict=True))
    rows = tickers[:120]
    rr = np.argsort(np.argsort([resid[t] for t in rows]))
    rl = np.argsort(np.argsort([full[t] for t in rows]))
    expected = float(np.corrcoef(rr, rl)[0, 1])
    assert incremental_ic(new, inc, some) == pytest.approx(expected)
    assert incremental_ic(new, inc, {t: full[t] for t in tickers[:5]}) is None


def test_the_rules_as_fixed_in_the_plan() -> None:
    good = Versus(sharpe_diff=0.2, positive_years=4, stressed_paired_return=0.01)
    years = {2020: 0.01, 2021: 0.02, 2022: -0.01, 2023: 0.01, 2024: 0.01, 2025: None}
    assert rule_a(0.01, years, Versus(0.10, 3, -1.0))
    assert not rule_a(0.01, years, Versus(0.099, 6, 1.0))
    assert not rule_a(-0.01, years, good)
    assert not rule_a(None, years, good)
    assert not rule_a(0.01, {**years, 2024: -0.01}, good)
    assert rule_b(6, 6, Versus(0.15, 4, 0.001))
    assert not rule_b(5, 6, good)
    assert not rule_b(6, 6, Versus(0.149, 6, 1.0))
    assert not rule_b(6, 6, Versus(0.2, 3, 1.0))
    assert not rule_b(6, 6, Versus(0.2, 6, 0.0))
    assert rule_c(Versus(0.15, 0, 0.001), 0.5, 0.4)
    assert not rule_c(Versus(0.15, 6, 0.001), 0.4, 0.4)
    assert not rule_c(Versus(0.14, 6, 1.0), 0.9, 0.4)
    assert not rule_c(Versus(0.2, 6, -0.01), 0.9, 0.4)


def test_a_january_event_before_the_fit_uses_the_year_before() -> None:
    dates, features, labels = _panel(48, 1)
    end = _ends(dates)
    jan20, jan21 = date(2020, 1, 28), date(2021, 1, 28)
    fits = {jan20: None, jan21: fit_ridge(jan21, dates, end, features, labels, NAMES)}
    assert in_force(fits, date(2021, 1, 15)) is None  # 2020's fit, not January 2021's
    assert in_force(fits, jan21) is fits[jan21]
    assert in_force(fits, date(2021, 6, 1)) is fits[jan21]
    assert in_force(fits, date(2019, 12, 31)) is None
    # labels that end after the mid-January decision cannot reach it
    later = {d: {t: v * -3 for t, v in row.items()} if d >= date(2020, 12, 1) else row
             for d, row in labels.items()}  # fmt: skip
    fits2 = {jan20: None, jan21: fit_ridge(jan21, dates, end, features, later, NAMES)}
    assert in_force(fits2, date(2021, 1, 15)) is in_force(fits, date(2021, 1, 15))


def test_years_are_compared_on_dollar_pnl() -> None:
    from types import SimpleNamespace as Day

    def book(equities: list[tuple[date, float]]) -> list[Day]:
        return [Day(session=d, equity=e) for d, e in equities]

    # The challenger is far richer by 2021, so a smaller percentage gain is still more
    # dollars: the year counts for it on P&L, not on return.
    a = book([(date(2020, 1, 2), 100.0), (date(2020, 12, 31), 200.0), (date(2021, 12, 31), 220.0)])
    b = book([(date(2020, 1, 2), 100.0), (date(2020, 12, 31), 100.0), (date(2021, 12, 31), 115.0)])
    assert yearly_pnl(a, [2020, 2021]) == {2020: 100.0, 2021: 20.0}
    assert paired_pnl_years(a, b, [2020, 2021]) == {2020: 100.0, 2021: 5.0}
