from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from praxis.research import shadow


def _p12a() -> ModuleType:
    path = Path(__file__).resolve().parent.parent / "jobs" / "p12a.py"
    spec = importlib.util.spec_from_file_location("p12a_job", path)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["p12a_job"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_the_challengers_are_exactly_as_p12a_registered_them() -> None:
    registered = _p12a().configurations()
    for name, blend in shadow.CANDIDATES.items():
        if name == shadow.BASELINE:
            continue
        assert registered[name] == blend


def test_the_test_period_is_twelve_months_after_the_start() -> None:
    assert shadow.START < shadow.JUDGED_FROM < shadow.JUDGED_TO
    assert (shadow.JUDGED_TO.year, shadow.JUDGED_TO.month) == (2027, 12)
    assert len(shadow.CANDIDATES) == 4


# --- the record and the judgment ---------------------------------------------------------

from datetime import UTC, date, datetime, timedelta  # noqa: E402
from typing import Any  # noqa: E402

import pytest  # noqa: E402

from praxis import calendar  # noqa: E402

NOW = datetime(2027, 1, 5, 6, 0, tzinfo=UTC)


def _day(equity: int, stressed: int | None = None) -> dict[str, Any]:
    return {"equity": equity, "stressed_equity": equity if stressed is None else stressed}


def _sessions(n: int, start: date = date(2026, 1, 5)) -> list[date]:
    return calendar.sessions(start, start + timedelta(days=2 * n + 10))[:n]


def test_new_sessions_are_appended_once_and_a_recomputed_change_is_flagged_not_rewritten(
    tmp_path: Path,
) -> None:
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    days = _sessions(3)
    books = {d: {"incumbent": _day(10_000_000)} for d in days}
    added, found = shadow.record(j, books, {}, days[1], "abc", NOW)
    assert (added, found) == (2, 0)
    assert shadow.record(j, books, {}, days[1], "abc", NOW) == (0, 0)
    changed = dict(books) | {days[0]: {"incumbent": _day(10_000_100)}}
    assert shadow.record(j, changed, {}, days[2], "abc", NOW) == (1, 1)
    rows = j.rows()
    first = next(r for r in rows if r["kind"] == "session")
    assert first["data"]["books"]["incumbent"]["equity"] == 10_000_000
    diff = next(r for r in rows if r["kind"] == "difference")
    assert diff["data"]["recomputed"]["equity"] == 10_000_100
    # flagged once, however often it recurs
    assert shadow.record(j, changed, {}, days[2], "abc", NOW) == (0, 0)
    assert len(shadow.unresolved(j.rows())) == 1


def test_a_changed_decision_is_flagged(tmp_path: Path) -> None:
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    d = _sessions(1)[0]
    books = {d: {"incumbent": _day(10_000_000)}}
    shadow.record(j, books, {"incumbent": {d: {"AAA": 0.01}}}, d, "abc", NOW)
    _, found = shadow.record(j, books, {"incumbent": {d: {"AAA": 0.02}}}, d, "abc", NOW)
    assert found == 1


def test_the_journal_refuses_an_edited_line(tmp_path: Path) -> None:
    path = tmp_path / "shadow.jsonl"
    j = shadow.ShadowJournal(path)
    d = _sessions(1)[0]
    shadow.record(j, {d: {"incumbent": _day(10_000_000)}}, {}, d, "abc", NOW)
    path.write_text(path.read_text().replace("10000000", "10000001"))
    with pytest.raises(shadow.ShadowError):
        j.rows()


@pytest.fixture
def window(monkeypatch: pytest.MonkeyPatch) -> None:
    """The judged year moved back a year, inside the calendar's range."""
    monkeypatch.setattr(shadow, "START", date(2025, 12, 16))
    monkeypatch.setattr(shadow, "JUDGED_FROM", date(2026, 1, 2))
    monkeypatch.setattr(shadow, "JUDGED_TO", date(2026, 12, 31))


def _judged_record(
    tmp_path: Path, challenger_gain: float, stressed_gain: float
) -> list[dict[str, Any]]:
    """Every session from the start to the end of 2027: the incumbent flat, each
    challenger rising evenly by ``challenger_gain`` over the year."""
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    days = calendar.sessions(shadow.START, shadow.JUDGED_TO)
    judged = [d for d in days if d >= shadow.JUDGED_FROM]
    books: dict[date, dict[str, dict[str, Any]]] = {}
    for d in days:
        k = sum(x <= d for x in judged) / len(judged)
        books[d] = {
            b: _day(10_000_000)
            if b == shadow.BASELINE
            else _day(round(10_000_000 * (1 + challenger_gain * k)),
                      round(10_000_000 * (1 + stressed_gain * k)))
            for b in shadow.CANDIDATES
        }  # fmt: skip
    shadow.record(j, books, {}, days[-1], "abc", NOW)
    return j.rows()


@pytest.mark.usefixtures("window")
def test_a_steadily_better_challenger_qualifies_and_is_proposed(tmp_path: Path) -> None:
    verdicts, proposed = shadow.judge(_judged_record(tmp_path, 0.02, 0.01))
    assert all(v.qualifies and v.months_ahead == 12 for v in verdicts)
    assert proposed is not None


@pytest.mark.usefixtures("window")
def test_a_challenger_that_loses_under_the_cost_stress_does_not_qualify(
    tmp_path: Path,
) -> None:
    verdicts, proposed = shadow.judge(_judged_record(tmp_path, 0.02, -0.01))
    assert not any(v.qualifies for v in verdicts)
    assert proposed is None


@pytest.mark.usefixtures("window")
def test_judging_refuses_an_unfinished_record(tmp_path: Path) -> None:
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    d = _sessions(1)[0]
    shadow.record(j, {d: {b: _day(10_000_000) for b in shadow.CANDIDATES}}, {}, d, "abc", NOW)
    with pytest.raises(shadow.ShadowError):
        shadow.judge(j.rows())


def test_a_decision_that_appears_or_vanishes_in_recorded_history_is_flagged(
    tmp_path: Path,
) -> None:
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    a, b = _sessions(2)
    books = {a: {"incumbent": _day(10_000_000)}, b: {"incumbent": _day(10_000_000)}}
    shadow.record(j, books, {"incumbent": {b: {"AAA": 0.01}}}, b, "abc", NOW)
    _, found = shadow.record(j, books, {"incumbent": {a: {"AAA": 0.01}}}, b, "abc", NOW)
    assert found == 2  # one appeared on a, the one on b vanished
    assert not any(r["kind"] == "decision" and r["data"]["session"] == a.isoformat()
                   for r in j.rows())  # fmt: skip


def test_a_new_value_after_a_resolved_difference_is_flagged_again(tmp_path: Path) -> None:
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    d = _sessions(1)[0]
    shadow.record(j, {d: {"incumbent": _day(10_000_000)}}, {}, d, "abc", NOW)
    shadow.record(j, {d: {"incumbent": _day(10_000_100)}}, {}, d, "abc", NOW)
    seq = shadow.unresolved(j.rows())[0]["seq"]
    j.append([("resolved", {"difference": seq, "reason": "late auction price"})], NOW)
    assert shadow.unresolved(j.rows()) == []
    assert shadow.record(j, {d: {"incumbent": _day(10_000_100)}}, {}, d, "abc", NOW) == (0, 0)
    assert shadow.record(j, {d: {"incumbent": _day(10_000_200)}}, {}, d, "abc", NOW) == (0, 1)


@pytest.mark.usefixtures("window")
def test_judging_refuses_a_record_missing_a_session(tmp_path: Path) -> None:
    rows = _judged_record(tmp_path, 0.02, 0.01)
    gap = [r for r in rows if r["kind"] == "session"][100]["seq"]
    with pytest.raises(shadow.ShadowError):
        shadow.judge([r for r in rows if r["seq"] != gap])


@pytest.mark.usefixtures("window")
def test_an_unresolved_difference_in_the_incumbent_disqualifies_every_challenger(
    tmp_path: Path,
) -> None:
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    _judged_record(tmp_path, 0.02, 0.01)
    diff = {"book": shadow.BASELINE, "session": "2026-03-02", "what": "session",
            "recorded": 1, "recomputed": 2}  # fmt: skip
    j.append([("difference", diff)], NOW)
    verdicts, proposed = shadow.judge(j.rows())
    assert proposed is None
    assert all(v.unresolved == 1 for v in verdicts)
    assert shadow.needs_judging(j.rows())


@pytest.mark.usefixtures("window")
def test_a_drawdown_exactly_two_points_deeper_is_allowed(tmp_path: Path) -> None:
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    days = calendar.sessions(shadow.START, shadow.JUDGED_TO)
    judged = [d for d in days if d >= shadow.JUDGED_FROM]
    books: dict[date, dict[str, dict[str, Any]]] = {}
    for d in days:
        i = judged.index(d) if d in judged else -1
        dip = 9_800_882 if i == 10 else 10_000_000 + 100 * max(i, 0)  # 98% of day 9
        books[d] = {b: _day(10_000_000) if b == shadow.BASELINE else _day(dip)
                    for b in shadow.CANDIDATES}  # fmt: skip
    shadow.record(j, books, {}, days[-1], "abc", NOW)
    verdicts, _ = shadow.judge(j.rows())
    assert all(abs(v.extra_drawdown - 0.02) < 1e-6 for v in verdicts)
    assert all(v.qualifies or v.months_ahead < shadow.MIN_MONTHS_AHEAD for v in verdicts)
    assert any(v.qualifies for v in verdicts)
