from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from praxis import calendar
from praxis.quarters import Quarters, quarter_flows, revisions
from praxis.store.facts import Fact, Filing


def at(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, 21, tzinfo=UTC)


def fact(
    tag: str,
    start: date | None,
    end: date,
    val: float,
    filed: date,
    form: str = "10-Q",
    accn: str | None = None,
) -> Fact:
    return Fact(
        namespace="us-gaap",
        tag=tag,
        unit="USD",
        start=start,
        end=end,
        val=val,
        fy=None,
        fp=None,
        form=form,
        filed=filed,
        accn=accn or f"{tag}-{end}-{filed}",
        available_at=at(filed),
    )


Q = [date(2020, 3, 31), date(2020, 6, 30), date(2020, 9, 30), date(2020, 12, 31)]
FY_START = date(2020, 1, 1)


def test_a_reported_quarter_is_never_rewritten_by_a_later_comparative() -> None:
    first = fact("NetIncomeLoss", date(2020, 4, 1), Q[1], 100.0, date(2020, 8, 5))
    restated = fact("NetIncomeLoss", date(2020, 4, 1), Q[1], 80.0, date(2021, 8, 5))
    q = quarter_flows([restated, first])
    assert q[Q[1]].value == 100.0
    assert q[Q[1]].available_at == at(date(2020, 8, 5))


def test_cash_flow_quarters_come_from_year_to_date_differences() -> None:
    cfo = "NetCashProvidedByUsedInOperatingActivities"
    facts = [
        fact(cfo, FY_START, Q[0], 10.0, date(2020, 5, 1)),
        fact(cfo, FY_START, Q[1], 25.0, date(2020, 8, 1)),
        fact(cfo, FY_START, Q[2], 45.0, date(2020, 11, 1)),
        fact(cfo, FY_START, Q[3], 70.0, date(2021, 2, 20), form="10-K"),
    ]
    q = quarter_flows(facts)
    assert [q[e].value for e in Q] == [10.0, 15.0, 20.0, 25.0]
    assert [q[e].derived for e in Q] == [False, True, True, True]
    # Q4 needs the 10-K, so it is known only from the 10-K's availability
    assert q[Q[3]].available_at == at(date(2021, 2, 20))


def test_the_first_available_way_wins_and_a_tie_goes_to_the_reported_value() -> None:
    ni = "NetIncomeLoss"
    ytd = [
        fact(ni, FY_START, Q[0], 10.0, date(2020, 5, 1)),
        fact(ni, FY_START, Q[1], 25.0, date(2020, 8, 1)),
    ]
    same_day = fact(ni, date(2020, 4, 1), Q[1], 14.0, date(2020, 8, 1))
    assert quarter_flows([*ytd, same_day])[Q[1]].value == 14.0
    late = fact(ni, date(2020, 4, 1), Q[1], 14.0, date(2021, 8, 1))
    assert quarter_flows([*ytd, late])[Q[1]].value == 15.0


def test_quarters_are_point_in_time() -> None:
    cfo = "NetCashProvidedByUsedInOperatingActivities"
    facts = [
        fact(cfo, FY_START, Q[0], 10.0, date(2020, 5, 1)),
        fact(cfo, FY_START, Q[1], 25.0, date(2020, 8, 1)),
        fact(cfo, date(2020, 4, 1), Q[1], 15.5, date(2020, 9, 1)),
        fact(cfo, FY_START, Q[2], 45.0, date(2020, 11, 1)),
        fact(cfo, date(2020, 4, 1), Q[1], 99.0, date(2021, 8, 1)),
    ]
    full = Quarters.from_facts(facts)
    for d in (date(2020, 6, 1), date(2020, 8, 15), date(2020, 12, 1), date(2022, 1, 1)):
        t = at(d)
        seen = Quarters.from_facts([f for f in facts if f.available_at <= t])
        assert full.known(full.operating_cash_flow, t) == seen.known(seen.operating_cash_flow, t)


def test_ttm_needs_four_consecutive_quarters() -> None:
    ni = "NetIncomeLoss"
    starts = [FY_START, date(2020, 4, 1), date(2020, 7, 1), date(2020, 10, 1)]
    facts = [
        fact(ni, s, e, v, date(e.year + (e.month == 12), (e.month % 12) + 2, 1))
        for s, e, v in zip(starts, Q, (1.0, 2.0, 3.0, 4.0), strict=True)
    ]
    q = Quarters.from_facts(facts)
    assert q.ttm(q.net_income, at(date(2021, 3, 1))) == (10.0, Q[3], Q[0])
    assert q.ttm(q.net_income, at(date(2020, 12, 1))) is None
    gap = Quarters.from_facts([f for f in facts if f.end != Q[1]])
    assert gap.ttm(gap.net_income, at(date(2021, 3, 1))) is None


def test_gross_profit_falls_back_to_revenue_less_cost() -> None:
    s, e = date(2020, 4, 1), Q[1]
    q = Quarters.from_facts(
        [
            fact("Revenues", s, e, 100.0, date(2020, 8, 1)),
            fact("CostOfRevenue", s, e, 60.0, date(2020, 8, 1)),
        ]
    )
    assert q.gross_profit[e].value == 40.0
    assert q.gross_profit[e].derived


def test_average_assets() -> None:
    a0, a1 = date(2019, 6, 30), date(2020, 6, 30)
    q = Quarters.from_facts(
        [
            fact("Assets", None, a0, 1000.0, date(2019, 8, 1)),
            fact("Assets", None, a1, 1200.0, date(2020, 8, 1)),
        ]
    )
    first = date(2019, 9, 30)  # the TTM's first quarter ends the quarter after a0
    assert q.average_assets(a1, first, at(date(2020, 8, 1))) == 1100.0
    assert q.average_assets(a1, first, at(date(2020, 7, 31))) is None
    # a balance that is a year earlier but not the quarter before the first is not used
    assert q.average_assets(a1, date(2019, 12, 31), at(date(2020, 8, 1))) is None


def filing(accn: str, form: str, report: date, filed: date) -> Filing:
    return Filing(accn, "1", form, filed, report, at(filed) - timedelta(hours=1), "edgar")


def test_a_10q_revision_uses_both_quarters_as_that_filing_reports_them() -> None:
    a0, a1 = date(2019, 6, 30), date(2020, 6, 30)
    filed = date(2020, 8, 3)
    facts = [
        fact("Assets", None, a0, 1000.0, date(2019, 8, 1)),
        fact("NetIncomeLoss", date(2019, 4, 1), a0, 50.0, date(2019, 8, 1), accn="old"),
        # the new filing restates the year-ago quarter to 40 and reports 80 now
        fact("NetIncomeLoss", date(2019, 4, 1), a0, 40.0, filed, accn="new"),
        fact("NetIncomeLoss", date(2020, 4, 1), a1, 80.0, filed, accn="new"),
    ]
    filings = [filing("old", "10-Q", a0, date(2019, 8, 1)), filing("new", "10-Q", a1, filed)]
    r = {e.accn: e for e in revisions(filings, facts, Quarters.from_facts(facts))}
    assert r["new"].end == a1
    assert r["new"].available_at == calendar.first_close_after(at(filed) - timedelta(hours=1))
    assert r["new"].value == pytest.approx((80.0 - 40.0) / 1000.0)
    # the old filing gives no year-ago quarter: no value, but it is still an event
    assert r["old"].value is None


def test_a_filing_with_no_facts_still_ends_the_previous_signal() -> None:
    f = filing("bare", "10-Q", date(2020, 6, 30), date(2020, 8, 3))
    (only,) = revisions([f], [], Quarters.from_facts([]))
    assert only.value is None
    assert only.end is None


def test_a_10k_revision_derives_both_fourth_quarters() -> None:
    s0, s1 = date(2019, 1, 1), date(2020, 1, 1)
    k = date(2021, 2, 22)
    facts = [
        fact("NetIncomeLoss", s0, date(2019, 9, 30), 90.0, date(2019, 11, 1), accn="q3a"),
        fact("NetIncomeLoss", s1, date(2020, 9, 30), 120.0, date(2020, 11, 2), accn="q3b"),
        fact("NetIncomeLoss", s0, date(2019, 12, 31), 100.0, date(2020, 2, 20), "10-K", "k0"),
        fact("NetIncomeLoss", s0, date(2019, 12, 31), 100.0, k, "10-K", "k"),
        fact("NetIncomeLoss", s1, date(2020, 12, 31), 150.0, k, "10-K", "k"),
        fact("Assets", None, date(2019, 12, 31), 2000.0, k, "10-K", "k"),
    ]
    r = {e.accn: e for e in revisions([filing("k", "10-K", date(2020, 12, 31), k)], facts,
                                       Quarters.from_facts(facts))}  # fmt: skip
    # Q4 2020 = 150 - 120 = 30; Q4 2019 = 100 - 90 = 10; assets as the 10-K states them
    assert r["k"].end == date(2020, 12, 31)
    assert r["k"].value == pytest.approx((30.0 - 10.0) / 2000.0)
    # The same 10-K restating 2019 (first reported as 95) cannot use the original nine
    # months against it: no score, but still an event.
    restated = [f if f.accn != "k0" else replace(f, val=95.0) for f in facts]
    r = {e.accn: e for e in revisions([filing("k", "10-K", date(2020, 12, 31), k)], restated,
                                       Quarters.from_facts(restated))}  # fmt: skip
    assert r["k"].value is None


def test_a_10k_never_uses_a_nine_month_figure_reported_after_it() -> None:
    s0, s1 = date(2019, 1, 1), date(2020, 1, 1)
    k = date(2021, 2, 22)
    facts = [
        fact("NetIncomeLoss", s0, date(2019, 9, 30), 90.0, date(2019, 11, 1)),
        # this year's nine months first appear only after the 10-K
        fact("NetIncomeLoss", s1, date(2020, 9, 30), 120.0, date(2021, 5, 1), accn="late"),
        fact("NetIncomeLoss", s0, date(2019, 12, 31), 100.0, k, "10-K", "k"),
        fact("NetIncomeLoss", s1, date(2020, 12, 31), 150.0, k, "10-K", "k"),
        fact("Assets", None, date(2019, 12, 31), 2000.0, k, "10-K", "k"),
    ]
    (r,) = revisions([filing("k", "10-K", date(2020, 12, 31), k)], facts,
                     Quarters.from_facts(facts))  # fmt: skip
    assert r.value is None


def test_an_amendment_is_not_a_revision_event() -> None:
    f = filing("a", "10-Q/A", Q[1], date(2020, 9, 1))
    assert revisions([f], [], Quarters.from_facts([])) == []


def test_later_filings_never_change_what_was_known() -> None:
    ni, cfo = "NetIncomeLoss", "NetCashProvidedByUsedInOperatingActivities"
    early = [
        # a fallback tag first, then the preferred tag for the same quarter later
        fact("ProfitLoss", date(2020, 4, 1), Q[1], 7.0, date(2020, 8, 1)),
        fact(ni, date(2020, 4, 1), Q[1], 9.0, date(2020, 9, 1)),
        # a derived gross profit first, a reported one later
        fact("Revenues", date(2020, 4, 1), Q[1], 100.0, date(2020, 8, 1)),
        fact("CostOfRevenue", date(2020, 4, 1), Q[1], 60.0, date(2020, 8, 1)),
        fact("GrossProfit", date(2020, 4, 1), Q[1], 45.0, date(2020, 10, 1)),
        # year-to-date cash flow, then an extra year-to-date endpoint later
        fact(cfo, FY_START, Q[0], 10.0, date(2020, 5, 1)),
        fact(cfo, FY_START, Q[1], 25.0, date(2020, 8, 1)),
        fact(cfo, FY_START, date(2020, 7, 15), 30.0, date(2020, 11, 1)),
        # a larger primary revenue tag arriving later
        fact("RevenueFromContractWithCustomerExcludingAssessedTax", date(2020, 4, 1), Q[1],
             120.0, date(2020, 12, 1)),
    ]  # fmt: skip
    full = Quarters.from_facts(early)
    for d in (date(2020, 8, 2), date(2020, 9, 2), date(2020, 10, 2), date(2021, 1, 1)):
        t = at(d)
        seen = Quarters.from_facts([f for f in early if f.available_at <= t])
        for name in ("revenue", "gross_profit", "net_income", "operating_cash_flow"):
            assert full.known(getattr(full, name), t) == seen.known(getattr(seen, name), t), name
    assert full.net_income[Q[1]].value == 7.0
    assert full.gross_profit[Q[1]].value == 40.0
    assert full.revenue[Q[1]].value == 100.0
    assert full.operating_cash_flow[Q[1]].value == 15.0
