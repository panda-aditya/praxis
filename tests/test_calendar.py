from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from praxis import calendar


def test_holidays_and_weekends_are_not_sessions() -> None:
    assert not calendar.is_session(date(2020, 12, 25))  # Christmas
    assert not calendar.is_session(date(2021, 1, 1))  # New Year's Day
    assert not calendar.is_session(date(2020, 12, 19))  # Saturday
    assert not calendar.is_session(date(2025, 1, 9))  # national day of mourning
    assert calendar.is_session(date(2020, 12, 21))


def test_next_and_previous_session() -> None:
    friday, monday = date(2020, 12, 18), date(2020, 12, 21)
    assert calendar.next_session(friday) == monday
    assert calendar.next_session(date(2020, 12, 19)) == monday  # from a weekend
    assert calendar.previous_session(monday) == friday
    assert calendar.previous_session(date(2020, 12, 20)) == friday
    assert calendar.next_session(date(2020, 12, 24)) == date(2020, 12, 28)


def test_on_or_after_and_before() -> None:
    assert calendar.session_on_or_after(date(2020, 12, 21)) == date(2020, 12, 21)
    assert calendar.session_on_or_after(date(2020, 12, 25)) == date(2020, 12, 28)
    assert calendar.session_on_or_before(date(2020, 12, 25)) == date(2020, 12, 24)


def test_sessions_in_a_year() -> None:
    assert len(calendar.sessions(date(2023, 1, 1), date(2023, 12, 31))) == 250
    assert calendar.sessions(date(2023, 1, 5), date(2023, 1, 4)) == []


def test_open_and_close_times_are_utc_and_follow_daylight_saving() -> None:
    winter, summer = date(2024, 1, 10), date(2024, 7, 10)
    assert calendar.session_open(winter) == datetime(2024, 1, 10, 14, 30, tzinfo=UTC)
    assert calendar.session_close(winter) == datetime(2024, 1, 10, 21, 0, tzinfo=UTC)
    assert calendar.session_close(summer) == datetime(2024, 7, 10, 20, 0, tzinfo=UTC)
    assert calendar.session_close(summer).tzinfo is UTC


def test_early_closes() -> None:
    black_friday = date(2025, 11, 28)
    assert calendar.is_early_close(black_friday)
    assert calendar.session_close(black_friday) == datetime(2025, 11, 28, 18, 0, tzinfo=UTC)
    assert not calendar.is_early_close(date(2025, 11, 26))


def test_bad_inputs_raise() -> None:
    with pytest.raises(ValueError, match="not an NYSE session"):
        calendar.session_close(date(2020, 12, 25))
    with pytest.raises(ValueError, match="outside the calendar"):
        calendar.is_session(date(2000, 1, 3))
    with pytest.raises(TypeError):
        calendar.is_session(datetime(2020, 12, 21, tzinfo=UTC))


NY = calendar.NEW_YORK


@pytest.mark.parametrize(
    ("released", "usable_close_on"),
    [
        (datetime(2024, 3, 5, 9, 0, tzinfo=NY), date(2024, 3, 5)),  # before the open
        (datetime(2024, 3, 5, 15, 59, 59, tzinfo=NY), date(2024, 3, 5)),  # just before close
        (datetime(2024, 3, 5, 16, 0, tzinfo=NY), date(2024, 3, 6)),  # exactly at the close
        (datetime(2024, 3, 5, 18, 3, tzinfo=NY), date(2024, 3, 6)),  # after the close
        (datetime(2024, 3, 8, 17, 0, tzinfo=NY), date(2024, 3, 11)),  # Friday evening
        (datetime(2024, 3, 9, 11, 0, tzinfo=NY), date(2024, 3, 11)),  # Saturday
        (datetime(2024, 12, 25, 10, 0, tzinfo=NY), date(2024, 12, 26)),  # holiday
        (datetime(2025, 11, 28, 12, 59, tzinfo=NY), date(2025, 11, 28)),  # early close, before
        (datetime(2025, 11, 28, 13, 0, tzinfo=NY), date(2025, 12, 1)),  # early close, at 13:00
        (datetime(2025, 11, 28, 14, 30, tzinfo=NY), date(2025, 12, 1)),  # after early close
    ],
)
def test_first_close_after(released: datetime, usable_close_on: date) -> None:
    assert calendar.first_close_after(released) == calendar.session_close(usable_close_on)


def test_first_close_after_refuses_naive_times() -> None:
    with pytest.raises(ValueError, match="naive"):
        calendar.first_close_after(datetime(2024, 3, 5, 12, 0))


def test_the_session_table_agrees_with_the_exchange_calendar() -> None:
    import exchange_calendars as xcals
    import pandas as pd

    cal = xcals.get_calendar("XNYS", start=calendar.CALENDAR_START.isoformat())
    days = [ts.date() for ts in cal.sessions]
    assert calendar.sessions(days[0], days[-1]) == days
    for d in days[::37]:
        ts = pd.Timestamp(d)
        assert calendar.session_close(d) == cal.session_close(ts).to_pydatetime()
        assert calendar.session_open(d) == cal.session_open(ts).to_pydatetime()
        assert calendar.is_early_close(d) == (ts in cal.early_closes)
    for d in [days[0] + timedelta(days=k) for k in range(1, 7300, 11)]:
        ts = pd.Timestamp(d)
        prev = cal.date_to_session(ts, "previous")
        nxt = cal.date_to_session(ts, "next")
        expect_prev = cal.previous_session(prev) if prev == ts else prev
        expect_next = cal.next_session(nxt) if nxt == ts else nxt
        assert calendar.previous_session(d) == expect_prev.date()
        assert calendar.next_session(d) == expect_next.date()
        assert calendar.is_session(d) == cal.is_session(ts)
