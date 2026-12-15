from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from praxis import calendar
from praxis.universe import (
    UNIVERSE_START,
    CikMap,
    Constituent,
    Event,
    MembershipError,
    OutOfRangeError,
    Universe,
    apply_backward,
)


@pytest.fixture(scope="module")
def sp500() -> Universe:
    return Universe.load()


# --- the packaged S&P 500 data -------------------------------------------------------


def test_tesla_joins_on_its_effective_date(sp500: Universe) -> None:
    assert not sp500.is_member("TSLA", date(2020, 12, 18))
    assert sp500.is_member("TSLA", date(2020, 12, 21))


@pytest.mark.parametrize(
    ("ticker", "absent", "present"),
    [
        ("BRK.B", date(2010, 2, 12), date(2010, 2, 16)),  # replaced BNI
        ("NFLX", date(2010, 12, 17), date(2010, 12, 20)),
        ("UBER", date(2023, 12, 15), date(2023, 12, 18)),
        ("PLTR", date(2024, 9, 20), date(2024, 9, 23)),
    ],
)
def test_known_additions(sp500: Universe, ticker: str, absent: date, present: date) -> None:
    assert not sp500.is_member(ticker, absent)
    assert sp500.is_member(ticker, present)


def test_renames_keep_membership_and_change_the_label(sp500: Universe) -> None:
    before, after = date(2022, 6, 8), date(2022, 6, 9)
    assert sp500.is_member("FB", before)
    assert not sp500.is_member("META", before)
    assert sp500.is_member("META", after)
    assert not sp500.is_member("FB", after)
    assert sp500.latest_ticker("FB", date(2015, 1, 2)) == "META"
    assert len(sp500.members(before)) == len(sp500.members(after))


def test_share_class_split_keeps_class_a_identity(sp500: Universe) -> None:
    # Google class A traded as GOOG before 2014-04-03 and as GOOGL after.
    assert sp500.members(date(2014, 4, 2)) >= {"GOOG"}
    assert "GOOGL" not in sp500.members(date(2014, 4, 2))
    assert sp500.members(date(2014, 4, 3)) >= {"GOOG", "GOOGL"}
    assert sp500.latest_ticker("GOOG", date(2013, 1, 2)) == "GOOGL"
    assert sp500.latest_ticker("GOOG", date(2015, 1, 2)) == "GOOG"


def _event_dates(sp500: Universe) -> dict[str, set[date]]:
    """Dates on which each ticker is touched by any event."""
    touched: dict[str, set[date]] = {}
    for e in sp500.events:
        touched.setdefault(e.ticker, set()).add(e.date)
        if e.new_ticker:
            touched.setdefault(e.new_ticker, set()).add(e.date)
    return touched


def test_no_ticker_appears_before_its_addition(sp500: Universe) -> None:
    for e in sp500.events:
        if e.date <= UNIVERSE_START:
            continue
        day_before = e.date - timedelta(days=1)
        if e.action == "add":
            assert sp500.is_member(e.ticker, e.date), e
            # Unless the ticker was freed by a rename or removal the same day.
            freed_same_day = any(
                o.date == e.date and o.ticker == e.ticker and o.action != "add"
                for o in sp500.events
            )
            if not freed_same_day:
                assert not sp500.is_member(e.ticker, day_before), e
        elif e.action == "remove":
            assert sp500.is_member(e.ticker, day_before), e
            # Unless another stock takes the ticker the same day, by addition or rename.
            retaken = any(
                o.date == e.date
                and ((o.action == "add" and o.ticker == e.ticker) or o.new_ticker == e.ticker)
                for o in sp500.events
            )
            assert sp500.is_member(e.ticker, e.date) == retaken, e
        else:
            assert sp500.is_member(e.ticker, day_before), e
            assert sp500.is_member(e.new_ticker, e.date), e


def test_every_added_ticker_is_absent_at_the_start_unless_it_was_already_a_member(
    sp500: Universe,
) -> None:
    # The first event of each ticker decides whether it was a member before it.
    start = sp500.members(UNIVERSE_START)
    first: dict[str, Event] = {}
    for e in sp500.events:
        if e.date > UNIVERSE_START:
            first.setdefault(e.ticker, e)
    for ticker, e in first.items():
        if e.action == "add":
            assert ticker not in start, e


# Pairs where S&P includes two share classes of one company.
SHARE_CLASS_PAIRS = [
    ("GOOG", "GOOGL"),
    ("DISCA", "DISCK"),
    ("NWS", "NWSA"),
    ("FOX", "FOXA"),
    ("TFCF", "TFCFA"),
    ("UA", "UAA"),
    ("CMCSA", "CMCSK"),
]


def _companies(members: frozenset[str]) -> int:
    extras = sum(1 for a, b in SHARE_CLASS_PAIRS if a in members and b in members)
    return len(members) - extras


def test_count_is_500_plus_share_class_extras(sp500: Universe) -> None:
    # The company count (tickers minus extra share classes) is 500 except briefly: a
    # spin-off can be added before its parent's change (above 500), and an acquired
    # company can stop trading before its replacement joins (below 500).
    sessions = calendar.sessions(date(2010, 1, 4), sp500.anchor_date)
    counts = [_companies(sp500.members(d)) for d in sessions]
    assert all(498 <= n <= 502 for n in counts)
    assert sum(n == 500 for n in counts) / len(counts) > 0.97
    run = 0
    for d, n in zip(sessions, counts, strict=True):
        run = run + 1 if n != 500 else 0
        assert run < 10, f"company count off 500 for 10 sessions up to {d}"


def test_anchor_matches_the_last_date(sp500: Universe) -> None:
    assert sp500.members(sp500.anchor_date) == frozenset(c.ticker for c in sp500.anchor)
    assert len(sp500.anchor) == 503
    assert all(len(c.cik) == 10 and c.cik.isdigit() for c in sp500.anchor)


def test_dates_outside_the_data_raise(sp500: Universe) -> None:
    with pytest.raises(OutOfRangeError):
        sp500.members(date(2009, 12, 31))
    with pytest.raises(OutOfRangeError):
        sp500.members(sp500.anchor_date + timedelta(days=1))


# --- the rebuilding logic, on a hand-made log -----------------------------------------


def _toy(events: list[Event]) -> Universe:
    anchor = [Constituent(t, t, "0000000001") for t in ("AAA", "NEW", "CCC")]
    return Universe(anchor, date(2020, 12, 31), events)


def _ev(d: date, action: str, ticker: str, new: str = "") -> Event:
    return Event(d, action, ticker, new, "", "test", "")  # type: ignore[arg-type]


def test_toy_log_rebuilds_each_date() -> None:
    u = _toy(
        [
            _ev(date(2015, 6, 1), "remove", "BBB"),
            _ev(date(2015, 6, 1), "add", "CCC"),
            _ev(date(2018, 3, 1), "rename", "OLD", "NEW"),
        ]
    )
    assert u.members(date(2015, 5, 29)) == {"AAA", "BBB", "OLD"}
    assert u.members(date(2015, 6, 1)) == {"AAA", "CCC", "OLD"}
    assert u.members(date(2018, 3, 1)) == {"AAA", "CCC", "NEW"}
    assert u.latest_ticker("OLD", date(2016, 1, 4)) == "NEW"


def test_same_day_rename_then_add_reuses_the_ticker() -> None:
    # Like Google in 2014: class A moves to a new ticker and class C takes the old one.
    anchor = [Constituent(t, t, "0000000001") for t in ("X", "XA")]
    u = Universe(
        anchor,
        date(2020, 12, 31),
        [_ev(date(2014, 4, 3), "add", "X"), _ev(date(2014, 4, 3), "rename", "X", "XA")],
    )
    assert u.members(date(2014, 4, 2)) == {"X"}
    assert u.members(date(2014, 4, 3)) == {"X", "XA"}


@pytest.mark.parametrize(
    "bad",
    [
        _ev(date(2015, 1, 2), "add", "ZZZ"),  # added but not in the anchor, never removed
        _ev(date(2015, 1, 2), "remove", "AAA"),  # removed but still in the anchor
        _ev(date(2015, 1, 2), "rename", "AAA", "CCC"),  # rename onto a ticker in use
    ],
)
def test_inconsistent_logs_are_rejected(bad: Event) -> None:
    with pytest.raises(MembershipError):
        _toy([bad])


def test_events_after_the_anchor_are_rejected() -> None:
    with pytest.raises(MembershipError):
        _toy([_ev(date(2021, 1, 4), "add", "AAA")])


def test_lenient_backward_walk_skips_instead_of_raising() -> None:
    events = [_ev(date(2015, 1, 2), "add", "ZZZ")]
    assert apply_backward({"AAA"}, events, date(2014, 1, 2), strict=False) == {"AAA"}
    with pytest.raises(MembershipError):
        apply_backward({"AAA"}, events, date(2014, 1, 2), strict=True)


# --- spells and companies ---------------------------------------------------------------


def test_spells_cover_exactly_the_members() -> None:
    u = Universe.load()
    spells = u.spells()
    for day in [date(2010, 1, 4), date(2014, 4, 3), date(2016, 1, 19), date(2020, 4, 6),
                date(2023, 6, 7), u.anchor_date]:  # fmt: skip
        assert {s.ticker for s in spells if s.covers(day)} == set(u.members(day))


def test_same_day_removal_and_rename_give_separate_companies() -> None:
    # The old Chubb (CB) left on 2016-01-19, the day ACE took the CB ticker.
    chains = Universe.load().companies()
    cb = [[(s.ticker, s.start, s.end) for s in c] for c in chains if c[-1].ticker == "CB"]
    assert [("CB", date(2010, 1, 1), date(2016, 1, 19))] in cb
    assert [("ACE", date(2010, 7, 14), date(2016, 1, 19)), ("CB", date(2016, 1, 19), None)] in cb


def test_a_reused_ticker_is_three_companies() -> None:
    chains = Universe.load().companies()
    q = [c for c in chains if any(s.ticker == "Q" for s in c)]
    assert len(q) == 3


def test_cik_map_is_by_ticker_and_date() -> None:
    from praxis.universe import CikMap, CikSpan

    m = CikMap(
        [
            CikSpan("Q", date(2010, 1, 1), date(2011, 4, 1), "1"),
            CikSpan("Q", date(2017, 8, 29), date(2017, 11, 15), "2"),
            CikSpan("GOOGL", date(2014, 4, 3), date(2015, 10, 5), "3"),
            CikSpan("GOOGL", date(2015, 10, 5), None, "4"),
        ]
    )
    assert m.cik("Q", date(2010, 6, 1)) == "1"
    assert m.cik("Q", date(2017, 9, 1)) == "2"
    assert m.cik("Q", date(2014, 1, 1)) is None
    assert m.cik("GOOGL", date(2015, 10, 4)) == "3"
    assert m.cik("GOOGL", date(2015, 10, 5)) == "4"
    assert m.ciks() == {"1", "2", "3", "4"}
    assert m.ciks(date(2016, 1, 1), date(2025, 12, 31)) == {"2", "4"}
    assert m.ciks(date(2011, 4, 1), date(2015, 10, 4)) == {"3"}  # span ends are exclusive


def test_every_member_maps_to_one_sec_registrant() -> None:
    universe, ciks = Universe.load(), CikMap.load()
    no_sec = {"FRC", "SBNY"}  # banks that filed with the FDIC
    days = calendar.sessions(UNIVERSE_START, universe.anchor_date)
    for d in days[::23]:
        missing = {t for t in universe.members(d) if ciks.cik(t, d) is None}
        assert missing <= no_sec, (d, sorted(missing))


def test_ticker_history_stops_where_an_earlier_company_left_the_ticker() -> None:
    anchor = [Constituent("TT", "Trane", "1"), Constituent("IR", "Ingersoll Rand", "2")]
    events = [
        Event(date(2020, 3, 2), "rename", "IR", "TT", "", "t", ""),
        Event(date(2020, 3, 3), "add", "IR", "", "", "t", ""),
    ]
    u = Universe(anchor, date(2020, 12, 31), events)
    lo, hi = date(2019, 1, 2), date(2020, 6, 30)
    # The new Ingersoll Rand's history under IR starts the day the old one left it.
    assert u.ticker_history("IR", lo, hi, hi) == [("IR", date(2020, 3, 2), hi)]
    # Trane's runs back through IR.
    assert u.ticker_history("TT", lo, hi, hi) == [
        ("IR", lo, date(2020, 3, 1)),
        ("TT", date(2020, 3, 2), hi),
    ]
    # Before the change is known, IR is still the old company, with its full history.
    assert u.ticker_history("IR", lo, date(2020, 2, 28), date(2020, 2, 28)) == [
        ("IR", lo, date(2020, 2, 28))
    ]
    # Known in June, a February window: the new Ingersoll Rand had none, and Trane's
    # February history is under IR, though both windows end before the change.
    feb = date(2020, 2, 28)
    assert u.ticker_history("IR", lo, feb, hi) == []
    assert u.ticker_history("TT", lo, feb, hi) == [("IR", lo, feb)]
    # A ticker followed forward only through the changes known at the time.
    assert u.latest_ticker("IR", feb) == "TT"
    assert u.latest_ticker("IR", feb, until=feb) == "IR"
    assert u.latest_ticker("IR", feb, until=hi) == "TT"
    # A loader reads Trane's earlier ticker; the new Ingersoll Rand has none.
    assert u.history_tickers(["TT"], lo, hi, hi) == {"TT", "IR"}
    assert u.history_tickers(["IR"], lo, hi, hi) == {"IR"}


def test_an_unverified_change_stops_decisions_from_its_date(sp500: Universe) -> None:
    pending = sp500.anchor_date + timedelta(days=10)
    u = Universe(sp500.anchor, sp500.anchor_date, sp500.events, pending)
    later = u.carried_forward(pending + timedelta(days=5))
    assert later.unverified_from == pending
    later.check_verified(pending - timedelta(days=1))  # before it: allowed
    with pytest.raises(OutOfRangeError, match="not yet updated"):
        later.check_verified(pending)
    # A decision on a date the reviewed anchor covers is never refused.
    u.check_verified(sp500.anchor_date)


def test_the_first_unverified_date() -> None:
    import importlib.util
    import sys
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "jobs" / "confirm_membership.py"
    spec = importlib.util.spec_from_file_location("confirm_membership_job", path)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["confirm_membership_job"] = mod
    spec.loader.exec_module(mod)
    anchor, today = date(2026, 12, 7), date(2026, 12, 14)
    # Lists differ with no dated change: the day after the anchor.
    assert mod.first_unverified(anchor, today, True, []) == date(2026, 12, 8)
    # A dated change: its date, even one announced for later.
    assert mod.first_unverified(anchor, today, True, [date(2026, 12, 10)]) == date(2026, 12, 10)
    assert mod.first_unverified(anchor, today, False, [date(2026, 12, 22)]) == date(2026, 12, 22)
    # The lists already differ but the only dated change is ahead: the lists win.
    assert mod.first_unverified(anchor, today, True, [date(2026, 12, 22)]) == date(2026, 12, 8)


def test_a_covered_stop_date_is_replaced_by_a_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util
    import sys

    path = Path(__file__).resolve().parent.parent / "jobs" / "confirm_membership.py"
    spec = importlib.util.spec_from_file_location("confirm_membership_job2", path)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["confirm_membership_job2"] = mod
    spec.loader.exec_module(mod)
    file = tmp_path / "sp500_unverified.csv"
    monkeypatch.setattr(mod, "UNVERIFIED", file)
    mod.record_unverified(date(2026, 12, 8), date(2026, 12, 7), "x", date(2026, 12, 1))
    # Still open: a later date leaves the earlier one.
    mod.record_unverified(date(2026, 12, 20), date(2026, 12, 14), "y", date(2026, 12, 1))
    assert "2026-12-08" in file.read_text()
    # Covered by a reviewed anchor of 10 December: the new date replaces it.
    mod.record_unverified(date(2026, 12, 20), date(2026, 12, 14), "y", date(2026, 12, 10))
    assert file.read_text().splitlines()[1].startswith("2026-12-20")


def test_an_open_stop_is_found_and_a_covered_one_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util
    import sys

    path = Path(__file__).resolve().parent.parent / "jobs" / "confirm_membership.py"
    spec = importlib.util.spec_from_file_location("confirm_membership_job3", path)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["confirm_membership_job3"] = mod
    spec.loader.exec_module(mod)
    file = tmp_path / "sp500_unverified.csv"
    monkeypatch.setattr(mod, "UNVERIFIED", file)
    assert mod.open_stop(date(2026, 12, 1)) is None
    file.write_text("from_date,found_on,detail\n2026-12-08,2026-12-07,x\n")
    assert mod.open_stop(date(2026, 12, 1)) == date(2026, 12, 8)
    assert mod.open_stop(date(2026, 12, 8)) is None  # the reviewed anchor covers it
