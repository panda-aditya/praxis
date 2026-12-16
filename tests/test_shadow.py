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
    tmp_path: Path, challenger_gain: float, stressed_gain: float, decide: bool = True
) -> list[dict[str, Any]]:
    """Every session from the start to the end of 2027: the incumbent flat, each
    challenger rising evenly by ``challenger_gain`` over the year; with ``decide``, every
    book's month-end decisions recorded in time."""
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
    if decide:
        j.append(
            [("pinned", {"fingerprint": "f1", "reason": None})],
            calendar.session_close(shadow.START),
        )
        _decide(j)
    return j.rows()


def _decide(j: shadow.ShadowJournal, late: dict[str, date] | None = None) -> None:
    first = calendar.previous_session(shadow.JUDGED_FROM)
    for d in _month_ends(first, shadow.JUDGED_TO):
        if d >= shadow.JUDGED_TO:
            continue
        for book in shadow.CANDIDATES:
            when = calendar.session_close(d) + timedelta(hours=1)
            if (late or {}).get(book) == d:
                when = calendar.session_open(calendar.next_session(d)) + timedelta(minutes=1)
            data = {"book": book, "session": d.isoformat(), "weights": {"AAA": 0.01}}
            j.append([("decision", data)], when)
            seq = j.rows()[-1]["seq"]
            j.append([("published", {"book": book, "session": d.isoformat(),
                                     "decision": seq})], when + timedelta(minutes=5))  # fmt: skip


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
    j.append(
        [("pinned", {"fingerprint": "f1", "reason": None})], calendar.session_close(shadow.START)
    )
    _decide(j)
    verdicts, _ = shadow.judge(j.rows())
    assert all(abs(v.extra_drawdown - 0.02) < 1e-6 for v in verdicts)
    assert all(v.qualifies or v.months_ahead < shadow.MIN_MONTHS_AHEAD for v in verdicts)
    assert any(v.qualifies for v in verdicts)


def _month_ends(start: date, end: date) -> list[date]:
    days = calendar.sessions(start, end)
    return [d for i, d in enumerate(days) if i + 1 == len(days) or days[i + 1].month != d.month]


def _with_decisions(
    tmp_path: Path, late: dict[str, date] | None = None, repin: bool = False
) -> list[dict[str, Any]]:
    """A qualifying record, pinned, with every book deciding at each month end in time
    (an hour after the close), except ``late``: book -> the decision written after the
    open it trades at."""
    rows = _judged_record(tmp_path, 0.02, 0.01, decide=False)
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    j.append(
        [("pinned", {"fingerprint": "f1", "reason": None})], calendar.session_close(shadow.START)
    )
    _decide(j, late)
    if repin:
        j.append([("pinned", {"fingerprint": "f2", "reason": "a fix"})], NOW)
    assert rows
    return j.rows()


@pytest.mark.usefixtures("window")
def test_decisions_recorded_in_time_keep_a_challenger_qualified(tmp_path: Path) -> None:
    verdicts, proposed = shadow.judge(_with_decisions(tmp_path))
    assert all(v.qualifies and v.late_decisions == 0 and not v.repinned for v in verdicts)
    assert proposed is not None


@pytest.mark.usefixtures("window")
def test_a_decision_recorded_after_its_open_disqualifies_its_book(tmp_path: Path) -> None:
    rows = _with_decisions(tmp_path, late={"fixed_blend": date(2026, 6, 30)})
    verdicts, _ = shadow.judge(rows)
    by = {v.book: v for v in verdicts}
    assert not by["fixed_blend"].qualifies
    assert by["fixed_blend"].late_decisions == 1
    assert by["risk_factor_stability_alone"].qualifies


@pytest.mark.usefixtures("window")
def test_a_late_incumbent_decision_disqualifies_every_challenger(tmp_path: Path) -> None:
    rows = _with_decisions(tmp_path, late={shadow.BASELINE: date(2026, 3, 31)})
    verdicts, proposed = shadow.judge(rows)
    assert proposed is None
    assert all(v.late_decisions == 1 for v in verdicts)


@pytest.mark.usefixtures("window")
def test_a_repin_after_the_first_decision_disqualifies_every_challenger(tmp_path: Path) -> None:
    verdicts, proposed = shadow.judge(_with_decisions(tmp_path, repin=True))
    assert proposed is None
    assert all(v.repinned for v in verdicts)


def test_a_decision_is_recorded_before_its_sessions_valuation(tmp_path: Path) -> None:
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    a, b = _sessions(2)
    books = {a: {"incumbent": _day(10_000_000)}, b: {"incumbent": _day(10_000_000)}}
    decisions = {"incumbent": {b: {"AAA": 0.01}}}
    # b's close is in: its decision is written now, its valuation once the next is in.
    assert shadow.record(j, books, decisions, a, "abc", NOW, decided_through=b) == (1, 0)
    assert [(r["kind"], r["data"]["session"]) for r in j.rows()] == [
        ("session", a.isoformat()),
        ("decision", b.isoformat()),
    ]
    assert shadow.record(j, books, decisions, b, "abc", NOW, decided_through=b) == (1, 0)
    assert shadow.unresolved(j.rows()) == []


def test_the_fingerprint_covers_the_pinned_code_and_ignores_line_endings(tmp_path: Path) -> None:
    for rel in shadow.PINNED_CODE:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"x = 1\n")
    first = shadow.fingerprint(tmp_path)
    (tmp_path / shadow.PINNED_CODE[0]).write_bytes(b"x = 1\r\n")
    assert shadow.fingerprint(tmp_path) == first
    (tmp_path / "praxis/signals/sleeves.py").write_bytes(b"x = 2\n")
    assert shadow.fingerprint(tmp_path) != first
    assert shadow.fingerprint(Path(__file__).resolve().parent.parent)  # every file exists


def test_pins_before_the_first_decision_do_not_count() -> None:
    early = calendar.session_close(shadow.START).isoformat()
    rows: list[dict[str, Any]] = [
        {"seq": 1, "kind": "pinned", "data": {}, "at": early},
        {"seq": 2, "kind": "pinned", "data": {}, "at": early},
        {"seq": 3, "kind": "decision", "data": {}, "at": early},
    ]
    assert not shadow.repinned(rows)
    assert shadow.repinned([*rows, {"seq": 4, "kind": "pinned", "data": {}, "at": early}])
    assert shadow.repinned(rows[2:])  # never pinned before deciding
    # A pin after the first scheduled decision's close breaks rule 7 even with no
    # decision recorded yet: a delayed run could otherwise change the code and recompute.
    after = shadow.first_decision_close().isoformat()
    assert shadow.repinned([{"seq": 1, "kind": "pinned", "data": {}, "at": after}])
    assert shadow.first_decision_close() == calendar.session_close(date(2026, 12, 31))


@pytest.mark.usefixtures("window")
def test_a_missing_month_end_decision_is_late_even_if_every_book_missed_it(
    tmp_path: Path,
) -> None:
    rows = _with_decisions(tmp_path)
    gone = [r for r in rows if r["kind"] == "decision" and r["data"]["session"] == "2026-04-30"]
    assert len(gone) == len(shadow.CANDIDATES)
    kept = [r for r in rows if r not in gone]
    assert all(n == 1 for n in shadow.late_decisions(kept).values())


@pytest.mark.usefixtures("window")
def test_a_challengers_own_mid_month_decision_binds_only_that_challenger(
    tmp_path: Path,
) -> None:
    rows = _with_decisions(tmp_path)
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    d = date(2026, 5, 13)
    on_time = calendar.session_close(d) + timedelta(hours=1)
    j.append([("decision", {"book": "fixed_blend", "session": d.isoformat(),
                            "weights": {"AAA": 0.02}})], on_time)  # fmt: skip
    seq = j.rows()[-1]["seq"]
    # Recorded in time but not yet seen on main: late until a timely acknowledgment.
    assert shadow.late_decisions(j.rows())["fixed_blend"] == 1
    j.append([("published", {"book": "fixed_blend", "session": d.isoformat(),
                             "decision": seq})], on_time + timedelta(minutes=2))  # fmt: skip
    assert shadow.late_decisions(j.rows()) == dict.fromkeys(shadow.CANDIDATES, 0)
    # The same acknowledgment one second after the deadline makes it late.
    seen_late = [dict(r) for r in j.rows()]
    after = shadow.deadline(d.isoformat()) + timedelta(seconds=1)
    seen_late[-1] = {**seen_late[-1], "at": after.isoformat()}
    late = shadow.late_decisions(seen_late)
    assert late["fixed_blend"] == 1
    assert late[shadow.BASELINE] == 0
    assert rows


def test_decisions_on_main_are_acknowledged_once(tmp_path: Path) -> None:
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    d = date(2026, 12, 31)
    j.append([("decision", {"book": "incumbent", "session": d.isoformat(), "weights": {}})],
             calendar.session_close(d))  # fmt: skip
    rows = j.rows()
    assert shadow.deadline(d.isoformat()) == (
        calendar.session_open(date(2027, 1, 4)) - shadow.PUBLISH_MARGIN
    )
    assert shadow.acknowledgements(rows, 0) == []  # not on main yet
    acks = shadow.acknowledgements(rows, 1)
    assert acks == [("published", {"book": "incumbent", "session": d.isoformat(),
                                   "decision": rows[0]["seq"]})]  # fmt: skip
    j.append(acks, calendar.session_close(d))
    assert shadow.acknowledgements(j.rows(), 2) == []  # once only


def test_a_repin_after_a_judgment_asks_for_a_new_one() -> None:
    rows: list[dict[str, Any]] = [
        {"seq": 1, "kind": "pinned", "data": {}},
        {"seq": 2, "kind": "judged", "data": {}},
    ]
    assert not shadow.needs_judging(rows)
    assert shadow.needs_judging([*rows, {"seq": 3, "kind": "pinned", "data": {}}])


def test_exact_weights_are_recorded() -> None:
    from praxis.portfolio.strategy import Decision

    fields = Decision.__dataclass_fields__
    kw: dict[str, Any] = {f: None for f in fields}
    kw.update(session=date(2026, 12, 31), weights={"AAA": 0.00999999, "BBB": 0.0})
    out = shadow.decision_weights([Decision(**kw)])
    assert out == {date(2026, 12, 31): {"AAA": 0.00999999}}


def test_the_pin_covers_every_module_the_job_loads(tmp_path: Path) -> None:
    import subprocess
    import sys

    root = Path(__file__).resolve().parent.parent
    journal = (tmp_path / "shadow.jsonl").as_posix()
    code = (
        "import sys, runpy, pathlib\n"
        f"sys.argv=['jobs/shadow.py','ack','--journal',{journal!r}]\n"
        "runpy.run_path('jobs/shadow.py', run_name='__main__')\n"
        "for job in ('jobs/ingest_prices.py','jobs/ingest_auctions.py',\n"
        "            'jobs/ingest_fundamentals.py'):\n"
        " sys.argv=[job,'--help']\n"
        " try:\n"
        "  runpy.run_path(job, run_name='__main__')\n"
        " except SystemExit:\n"
        "  pass\n"
        "sys.argv=['jobs/check_shadow.py']\n"
        "try:\n"
        " runpy.run_path('jobs/check_shadow.py', run_name='__main__')\n"
        "except SystemExit:\n"
        " pass\n"
        "r=pathlib.Path('.').resolve()\n"
        "for m in list(sys.modules.values()):\n"
        " f=getattr(m,'__file__',None)\n"
        " if f:\n"
        "  p=pathlib.Path(f).resolve()\n"
        "  if p.is_relative_to(r/'praxis') or p.is_relative_to(r/'jobs'):\n"
        "   print('PINCHECK', p.relative_to(r).as_posix())\n"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True,
                         text=True, check=True).stdout.splitlines()  # fmt: skip
    loaded = [line.split(" ", 1)[1] for line in out if line.startswith("PINCHECK ")]
    assert "jobs/check_registry.py" in loaded  # the ack step ran
    # The push runs both entry scripts; what they import is in ``loaded``.
    assert {"jobs/shadow.py", "jobs/check_shadow.py", "jobs/ingest_prices.py"} <= set(
        shadow.PINNED_CODE
    )
    assert sorted(set(loaded) - set(shadow.PINNED_CODE)) == []


@pytest.mark.usefixtures("window")
def test_a_decision_found_only_by_recomputation_stays_owed_after_resolution(
    tmp_path: Path,
) -> None:
    rows = _with_decisions(tmp_path)
    j = shadow.ShadowJournal(tmp_path / "shadow.jsonl")
    diff = {"book": "fixed_blend", "session": "2026-05-13", "what": "decision",
            "recorded": None, "recomputed": {"AAA": 0.02}}  # fmt: skip
    j.append([("difference", diff)], NOW)
    j.append([("resolved", {"difference": j.rows()[-1]["seq"], "reason": "x"})], NOW)
    late = shadow.late_decisions(j.rows())
    assert late["fixed_blend"] == 1
    assert late[shadow.BASELINE] == 0
    assert rows
