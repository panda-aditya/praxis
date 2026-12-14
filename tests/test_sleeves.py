"""P12a's sleeves and blends."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

import pytest

from praxis import calendar
from praxis.backtest.data import MemoryPrices
from praxis.backtest.engine import Config, run
from praxis.backtest.pit import PointInTime
from praxis.evaluation.trials import config_hash
from praxis.ingest.sec_events import Release
from praxis.portfolio.optimise import Constraints
from praxis.portfolio.strategy import FactorPortfolio, blend_scores
from praxis.signals.sleeves import (
    SESSIONS,
    Drift,
    Event,
    History,
    issuer_quarter_events,
    month_ends_back,
    reported_quarter,
    sector_rank,
)
from praxis.store.facts import Filing
from praxis.store.prices import Bar
from praxis.universe import Constituent, Universe


def test_a_blend_gives_a_stock_without_a_sleeve_score_its_incumbent_score() -> None:
    incumbent = {"a": 1.0, "b": 0.0, "c": -1.0}
    sleeves = {"s": {"a": -1.0, "c": 1.0}}
    # raw blend: a 0.75 - 0.25 = 0.5, b 0 (no sleeve score: its own 0), c -0.5
    out = blend_scores(incumbent, sleeves, {"incumbent": 0.75, "s": 0.25})
    assert set(out) == {"a", "b", "c"}
    assert out["b"] == pytest.approx(0.0)
    assert out["a"] == pytest.approx(-out["c"])
    assert out["a"] > 0


def test_a_standalone_sleeve_scores_the_incumbents_stocks_with_the_same_fallback() -> None:
    out = blend_scores({"a": 1.0, "b": 0.0}, {"s": {"b": 2.0, "c": 1.0}}, {"s": 1.0})
    # c has no incumbent score: not held; a has no sleeve score: its incumbent 1.0
    assert set(out) == {"a", "b"}
    assert out["b"] > out["a"]


def test_the_incumbent_keeps_its_registered_hash() -> None:
    plain = FactorPortfolio()
    assert "blend" not in plain.config()
    trial = {
        **plain.config(),
        "start": "2017-01-01",
        "end": "2025-12-31",
        "schedule": "monthly",
        "capital": 100_000.0,
        "costs": {"half_spread_bps": 2.0, "slippage_bps": 3.0, "borrow_bps_per_year": 50.0},
        "band_bps": 500.0,
    }
    # the live configuration's trial in the registry (trial 9 and its corrections)
    assert config_hash(trial).startswith("30542973b140")
    blended = FactorPortfolio(
        blend={"incumbent": 0.75, "s": 0.25}, sleeves={"s": lambda p, t: {}}, sleeve_version=1
    )
    assert blended.config()["blend"] == {"incumbent": 0.75, "s": 0.25}
    assert config_hash(blended.config()) != config_hash(plain.config())


def test_blend_weights_are_checked() -> None:
    with pytest.raises(ValueError, match="no sleeve"):
        FactorPortfolio(blend={"incumbent": 0.5, "x": 0.5})
    with pytest.raises(ValueError, match="add up to 1"):
        FactorPortfolio(blend={"incumbent": 0.5, "x": 0.4}, sleeves={"x": lambda p, t: {}})


def test_sector_rank_ranks_within_each_sector_and_skips_unknown_sectors() -> None:
    raw = {"a": 1.0, "b": 2.0, "c": 100.0, "d": -100.0, "e": 5.0}
    sectors: dict[str, str | None] = {"a": "X", "b": "X", "c": "Y", "d": "Y", "e": None}
    assert sector_rank(raw, sectors) == {"a": -0.5, "b": 0.5, "c": 0.5, "d": -0.5}


def test_month_ends_back() -> None:
    assert month_ends_back(date(2024, 3, 28), 3) == [
        date(2024, 3, 28),
        date(2024, 2, 29),
        date(2024, 1, 31),
    ]


def _rel(accn: str, when: datetime, source: str = "edgar") -> Release:
    return Release(accn, "1", "8-K", when.date(), "2.02", when, source)  # type: ignore[arg-type]


def _periodic(accn: str, form: str, report: date, when: datetime) -> Filing:
    return Filing(accn, "1", form, when.date(), report, when, "edgar")


def _utc(y: int, m: int, d: int) -> datetime:
    return datetime(y, m, d, 21, tzinfo=UTC)


def test_each_fiscal_quarter_counts_its_first_results_release_once() -> None:
    filings = {
        "1": [
            _periodic("q3", "10-Q", date(2023, 9, 30), _utc(2023, 11, 1)),
            _periodic("k", "10-K", date(2023, 12, 31), _utc(2024, 2, 20)),
            # Q1's 10-Q comes a day before Q1's own results 8-K
            _periodic("q1", "10-Q", date(2024, 3, 31), _utc(2024, 4, 24)),
        ]
    }
    releases = [
        _rel("early", _utc(2023, 10, 20)),  # no periodic filing known yet: left out
        _rel("a", _utc(2024, 1, 25)),  # Q4 2023
        _rel("b", _utc(2024, 2, 10)),  # Q4 2023 again
        _rel("c", _utc(2024, 3, 28)),  # still Q4 2023 (Q1 has not ended): not a new quarter
        _rel("e", _utc(2024, 4, 25)),  # Q1 2024, after its own 10-Q
        _rel("f", _utc(2024, 7, 24)),  # Q2 2024: not suppressed by Q1's late 8-K
        _rel("g", _utc(2024, 10, 3)),  # 3 days after Q3 ends: ambiguous, left out
        _rel("u", _utc(2024, 10, 20), "filed_date"),  # Q3's first release has no time...
        _rel("h", _utc(2024, 10, 25)),  # ...so the whole quarter is left out
    ]
    events = issuer_quarter_events(releases, filings)
    assert [e.accn for e in events] == ["a", "e", "f"]
    # nothing known yet: left out
    assert issuer_quarter_events([_rel("x", _utc(2023, 10, 20))], {"1": []}) == []


def test_a_53_week_year_keeps_one_key_for_its_quarter() -> None:
    # Fiscal quarters end on Fridays; the year ends a week later than projected.
    filings = {
        "1": [
            _periodic("q3", "10-Q", date(2023, 9, 29), _utc(2023, 11, 1)),
            _periodic("k", "10-K", date(2024, 1, 5), _utc(2024, 2, 20)),
        ]
    }
    # "a" keys to the projected end (29 December), "b" to the reported one (5 January):
    # the same quarter, so only "a" counts.
    releases = [_rel("a", _utc(2024, 1, 20)), _rel("b", _utc(2024, 2, 25))]
    assert [e.accn for e in issuer_quarter_events(releases, filings)] == ["a"]


def test_an_untimed_release_the_same_day_leaves_the_quarter_out() -> None:
    filings = {"1": [_periodic("q", "10-Q", date(2023, 12, 31), _utc(2024, 2, 1))]}
    timed = _rel("t", datetime(2024, 4, 25, 12, tzinfo=UTC))
    untimed = _rel("u", datetime(2024, 4, 25, 23, tzinfo=UTC), "filed_date")
    assert issuer_quarter_events([timed, untimed], filings) == []
    later = _rel("v", datetime(2024, 4, 29, 23, tzinfo=UTC), "filed_date")
    assert [e.accn for e in issuer_quarter_events([timed, later], filings)] == ["t"]


def test_a_52_53_week_calendar_steps_by_13_weeks() -> None:
    known = [date(2023, 9, 29)]  # a Friday, not a month end
    assert reported_quarter(_utc(2024, 1, 20), known) == date(2023, 12, 29)
    assert reported_quarter(_utc(2024, 1, 4), known) is None  # 6 days after it


def test_drift_peers_leave_out_every_class_of_the_issuer() -> None:
    # Two classes of issuer A (sector X), two other issuers in X, one in Y.
    tickers = ["A1", "A2", "B", "C", "D"]
    cik = {"A1": "a", "A2": "a", "B": "b", "C": "c", "D": "d"}
    s0, s1 = date(2024, 3, 1), date(2024, 3, 4)
    moves = {"A1": 0.10, "A2": 0.06, "B": 0.01, "C": 0.03, "D": -0.5}
    bars = []
    for t in tickers:
        bars.append(Bar(t, s0, 10, 10, 10, 10, 1e6, None, None, "test", calendar.session_close(s0)))
        c = 10 * (1 + moves[t])
        bars.append(Bar(t, s1, c, c, c, c, 1e6, None, None, "test", calendar.session_close(s1)))
    market = MemoryPrices(bars)
    universe = Universe([Constituent(t, t, "") for t in tickers], date(2024, 12, 31), [])

    class Ciks:
        def cik(self, t: str, on: date) -> str | None:
            return cik.get(t)

    class Sector:
        def __init__(self, s: str):
            self.s = s

        def sector(self, at: datetime) -> str:
            return self.s

    sectors = {"a": Sector("X"), "b": Sector("X"), "c": Sector("X"), "d": Sector("Y")}
    history = History(universe, Ciks(), sectors)  # type: ignore[arg-type]
    drift = Drift([Event("a", "r", s1)], history, market)
    (sector, x) = drift.reactions(s1)["a"]
    # issuer A's return is the mean of its classes (8%); its peers are B and C only (2%)
    assert sector == "X"
    assert x == pytest.approx(0.08 - 0.02)
    # with no reference reactions it does not score, so it triggers no decision
    assert drift.score(Event("a", "r", s1)) is None
    assert not drift.changes_on(s1)


def test_only_scored_drift_events_trigger_decisions() -> None:
    days = calendar.sessions(date(2023, 1, 3), date(2024, 6, 28))
    tickers = ["A", "B", "C"]
    bars = [
        Bar(t, d, 10 + i, 10 + i, 10 + i, 10 + i + 0.01 * ((i * 7 + k) % 5), 1e6, None, None,
            "test", calendar.session_close(d))
        for k, t in enumerate(tickers)
        for i, d in enumerate(days)
    ]  # fmt: skip
    market = MemoryPrices(bars)
    universe = Universe([Constituent(t, t, "") for t in tickers], date(2024, 12, 31), [])

    class Ciks:
        def cik(self, t: str, on: date) -> str | None:
            return t.lower()

    class Sector:
        def sector(self, at: datetime) -> str:
            return "X"

    sectors: dict[str, Any] = {c: Sector() for c in "abc"}
    history = History(universe, Ciks(), sectors)  # type: ignore[arg-type]
    s = days[-60]
    # reference events for B, spaced so that none of their exits lands on a day checked
    ref = [Event("b", f"r{i}", days[-62 - 5 * (i + 1)]) for i in range(40)]
    ev = Event("a", "x", s)
    outsider = Event("z", "y", days[-30])  # not a member: no reaction, no score
    drift = Drift([*ref, ev, outsider], history, market)
    assert drift.score(ev) is not None
    assert drift.changes_on(s)
    assert drift.changes_on(SESSIONS.add(s, 21))  # type: ignore[arg-type]
    assert not drift.changes_on(SESSIONS.add(s, 1))  # type: ignore[arg-type]
    assert not drift.changes_on(days[-30])
    # only issuers among the decision's stocks count
    assert drift.changes_on(s, (s, ["A"]))
    assert not drift.changes_on(s, (s, ["B", "C"]))
    # a newer scored event supersedes the older one: the older one's exit changes nothing
    later = Event("a", "x2", SESSIONS.add(s, 5))  # type: ignore[arg-type]
    both = Drift([*ref, ev, later], history, market)
    assert both.score(later) is not None
    assert not both.changes_on(SESSIONS.add(s, 21))  # type: ignore[arg-type]
    assert both.changes_on(SESSIONS.add(s, 26))  # type: ignore[arg-type]


def _market(n: int, start: date, end: date, seed: int) -> tuple[Universe, MemoryPrices]:
    rng = random.Random(seed)
    tickers = [f"S{i:02d}" for i in range(n)]
    bars = []
    for i, t in enumerate(tickers):
        price, drift = 50.0, (i - n / 2) * 2e-5
        for d in calendar.sessions(start, end):
            price *= math.exp(rng.gauss(drift, 0.015))
            bars.append(
                Bar(t, d, price, price * 1.01, price * 0.99, price, 1e6, None, None, "test",
                    calendar.session_close(d))
            )  # fmt: skip
    universe = Universe([Constituent(t, t, "") for t in tickers], date(2024, 12, 31), [])
    return universe, MemoryPrices(bars)


def test_a_blend_runs_end_to_end_and_reads_only_the_decision_session() -> None:
    universe, market = _market(30, date(2022, 1, 3), date(2024, 6, 28), seed=9)
    seen: list[date] = []

    def sleeve(pit: PointInTime, tickers: Sequence[str]) -> dict[str, float]:
        seen.append(pit.session)
        return {t: float(i % 7) for i, t in enumerate(sorted(tickers))}

    cfg = Config(date(2023, 2, 1), date(2024, 6, 28), capital=1_000_000.0, schedule="monthly")
    cons = Constraints(max_position=0.1, max_gross=1.0)
    blended = FactorPortfolio(
        constraints=cons, blend={"incumbent": 0.75, "s": 0.25}, sleeves={"s": sleeve}
    )
    result = run(blended, market, universe, cfg)
    plain = run(FactorPortfolio(constraints=cons), market, universe, cfg)
    assert result.fills
    assert seen == [d.session for d in blended.decisions if d.sleeve_scores]
    assert all(calendar.next_session(s).month != s.month for s in seen)
    assert result.digest() != plain.digest()


class _EventSleeve:
    """A sleeve whose scores change on a few chosen sessions."""

    def __init__(self, days: set[date]):
        self.days = days
        self.seen: list[date] = []

    def changes_on(self, session: date, eligible: object = None) -> bool:
        return session in self.days

    def __call__(self, pit: PointInTime, tickers: Sequence[str]) -> dict[str, float]:
        self.seen.append(pit.session)
        n = sum(1 for d in self.days if d <= pit.session)
        return {t: float((i + n) % 5) for i, t in enumerate(sorted(tickers))}


def test_an_event_sleeve_decides_between_month_ends_with_month_end_inputs() -> None:
    universe, market = _market(30, date(2022, 1, 3), date(2024, 6, 28), seed=11)
    mid = {date(2023, 3, 15), date(2023, 4, 12)}
    sleeve = _EventSleeve(mid)
    other_calls: list[date] = []

    def other(pit: PointInTime, tickers: Sequence[str]) -> dict[str, float]:
        other_calls.append(pit.session)
        return {t: float(i % 3) for i, t in enumerate(sorted(tickers))}

    cfg = Config(date(2023, 2, 1), date(2024, 6, 28), capital=1_000_000.0, schedule="monthly")
    cons = Constraints(max_position=0.1, max_gross=1.0)
    p = FactorPortfolio(
        constraints=cons,
        blend={"incumbent": 0.5, "e": 0.25, "o": 0.25},
        sleeves={"e": sleeve, "o": other},
    )
    run(p, market, universe, cfg)
    events = [d for d in p.decisions if d.note == "event"]
    assert {d.session for d in events} == mid
    # the other sleeve is only ever read at month ends
    assert all(calendar.next_session(s).month != s.month for s in other_calls)
    assert set(mid) <= set(sleeve.seen)
    assert p.config()["event_decisions"] == ["e"]
    for d in events:
        assert set(d.sleeve_scores) == {"e", "o", "incumbent"}
