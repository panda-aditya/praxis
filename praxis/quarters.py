"""Point-in-time fiscal-quarter figures from SEC XBRL facts, frozen once known.

P12a's quality and revision sleeves need quarterly flows. A quarter's value is the one
that became available first, and nothing filed later can change or remove it: not a
comparative column, a restatement, an amendment, another tag, or a further year-to-date
figure. So a decision at time ``t`` sees exactly what a reader of the filings saw at ``t``.

How a quarter's flow can be found (for one tag):

1. **Reported:** a fact covering about three months (80-100 days) from a periodic filing.
2. **Derived:** the difference of two year-to-date facts with the same start, one quarter
   apart in length (three months from six, six from nine, nine from the fiscal year).
   Cash flow statements are usually year-to-date only, so most cash-flow quarters arise
   this way. A derived quarter is available when the later of its two facts is.

Each fact is used at its first-reported value. Among every candidate for a quarter, from
every tag of a concept, the earliest available wins; ties go to a reported value, then to
the tag listed first, then to the earlier start. Adding facts that became available later
only adds later candidates, so the value known at any time never changes. Balance-sheet
values are instants, chosen the same way.

Revenue is the earliest available positive figure from any revenue tag (ties: primary tags
first, then the larger). Gross profit is the earliest of a reported figure and revenue
minus cost of revenue.
"""

from __future__ import annotations

import itertools
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from praxis.fundamentals import (
    COST_OF_REVENUE,
    GROSS_PROFIT,
    NET_INCOME,
    OPERATING_CASH_FLOW,
    PERIODIC_FORMS,
    REVENUE_FALLBACK,
    REVENUE_PRIMARY,
    TOTAL_ASSETS,
)
from praxis.store.facts import Fact, Filing

QUARTER_DAYS = (80, 100)
# Year-to-date lengths after 1, 2, 3 and 4 quarters.
YTD_DAYS = ((80, 100), (170, 190), (260, 290), (350, 380))
YEAR_APART = (350, 380)  # days between a quarter's end and the same quarter a year earlier
NINE_MONTHS = YTD_DAYS[2]
YEAR = YTD_DAYS[3]
REPORT_DATE_SLACK = 7  # days between a filing's report date and its period's end
ORIGINAL_FORMS = frozenset({"10-Q", "10-K"})


@dataclass(frozen=True, slots=True)
class Value:
    end: date  # the quarter's (or instant's) end date
    value: float
    available_at: datetime
    derived: bool = False


def _first(rows: Iterable[Fact]) -> Fact:
    """The version that became available first."""
    return min(rows, key=lambda f: (f.available_at, f.filed, f.accn))


def _in(days: int, band: tuple[int, int]) -> bool:
    return band[0] <= days <= band[1]


def _ytd_index(days: int) -> int | None:
    return next((i for i, b in enumerate(YTD_DAYS) if _in(days, b)), None)


Candidate = tuple[datetime, bool, int, date, float]  # (at, derived, priority, start, value)


def _candidates(facts: Iterable[Fact], priority: int) -> dict[date, list[Candidate]]:
    """Every way one tag gives each quarter, each with its availability."""
    by_period: dict[tuple[date, date], list[Fact]] = defaultdict(list)
    for f in facts:
        if f.start is not None and f.form in PERIODIC_FORMS and f.unit == "USD":
            by_period[(f.start, f.end)].append(f)
    first = {k: _first(v) for k, v in by_period.items()}
    out: dict[date, list[Candidate]] = defaultdict(list)
    ytd: dict[date, dict[int, list[Fact]]] = defaultdict(lambda: defaultdict(list))
    for (start, end), f in first.items():
        days = (end - start).days
        if _in(days, QUARTER_DAYS):
            out[end].append((f.available_at, False, priority, start, f.val))
        k = _ytd_index(days)
        if k is not None:
            ytd[start][k].append(f)
    for start, by_k in ytd.items():
        for k in range(1, len(YTD_DAYS)):
            for f0, f1 in itertools.product(by_k.get(k - 1, []), by_k.get(k, [])):
                if _in((f1.end - f0.end).days, QUARTER_DAYS):
                    at = max(f0.available_at, f1.available_at)
                    out[f1.end].append((at, True, priority, start, f1.val - f0.val))
    return out


def _earliest(cands: dict[date, list[Candidate]]) -> dict[date, Value]:
    out: dict[date, Value] = {}
    for end, vals in cands.items():
        best = min(vals, key=lambda c: c[:4])
        out[end] = Value(end, best[4], best[0], best[1])
    return out


def concept_flows(tags: dict[str, list[Fact]], names: Sequence[str]) -> dict[date, Value]:
    """A concept's quarterly flows from its tags in priority order."""
    merged: dict[date, list[Candidate]] = defaultdict(list)
    for i, n in enumerate(names):
        for end, c in _candidates(tags.get(n, []), i).items():
            merged[end].extend(c)
    return _earliest(merged)


def quarter_flows(facts: Iterable[Fact]) -> dict[date, Value]:
    """One tag's quarterly flows by quarter end."""
    return _earliest(_candidates(facts, 0))


def concept_instants(tags: dict[str, list[Fact]], names: Sequence[str]) -> dict[date, Value]:
    """A balance-sheet concept's values by date, the earliest available winning."""
    best: dict[date, tuple[datetime, int, float]] = {}
    for i, n in enumerate(names):
        by_end: dict[date, list[Fact]] = defaultdict(list)
        for f in tags.get(n, []):
            if f.start is None and f.form in PERIODIC_FORMS and f.unit == "USD":
                by_end[f.end].append(f)
        for end, rows in by_end.items():
            g = _first(rows)
            key = (g.available_at, i, g.val)
            if end not in best or key < best[end]:
                best[end] = key
    return {end: Value(end, v, at) for end, (at, _, v) in best.items()}


def _by_tag(facts: Iterable[Fact]) -> dict[str, list[Fact]]:
    out: dict[str, list[Fact]] = defaultdict(list)
    for f in facts:
        if f.namespace == "us-gaap":
            out[f.tag].append(f)
    return out


def _revenue(tags: dict[str, list[Fact]]) -> dict[date, Value]:
    best: dict[date, tuple[tuple[datetime, bool, int, float], Value]] = {}
    for group, names in enumerate((REVENUE_PRIMARY, REVENUE_FALLBACK)):
        for n in names:
            for end, vals in _candidates(tags.get(n, []), 0).items():
                for at, derived, _, _, v in vals:
                    if v <= 0:
                        continue
                    key = (at, derived, group, -v)
                    if end not in best or key < best[end][0]:
                        best[end] = (key, Value(end, v, at, derived))
    return {end: v for end, (_, v) in best.items()}


@dataclass(frozen=True)
class Quarters:
    """One company's quarterly history, each value with the time it became available."""

    revenue: dict[date, Value]
    gross_profit: dict[date, Value]
    net_income: dict[date, Value]
    operating_cash_flow: dict[date, Value]
    total_assets: dict[date, Value]

    @classmethod
    def from_facts(cls, facts: Iterable[Fact]) -> Quarters:
        tags = _by_tag(facts)
        revenue = _revenue(tags)
        gross = concept_flows(tags, GROSS_PROFIT)
        cost = concept_flows(tags, COST_OF_REVENUE)
        for end, rev in revenue.items():
            if end in cost:
                c = cost[end]
                at = max(rev.available_at, c.available_at)
                if end not in gross or at < gross[end].available_at:
                    gross[end] = Value(end, rev.value - c.value, at, derived=True)
        return cls(
            revenue=revenue,
            gross_profit=gross,
            net_income=concept_flows(tags, NET_INCOME),
            operating_cash_flow=concept_flows(tags, OPERATING_CASH_FLOW),
            total_assets=concept_instants(tags, TOTAL_ASSETS),
        )

    def known(self, series: dict[date, Value], at: datetime) -> dict[date, Value]:
        return {e: v for e, v in series.items() if v.available_at <= at}

    def last_four(self, series: dict[date, Value], at: datetime) -> list[Value] | None:
        """The four most recent quarters known at ``at``, if they are consecutive."""
        ends = sorted(self.known(series, at))[-4:]
        if len(ends) < 4:
            return None
        if any(not _in((b - a).days, QUARTER_DAYS) for a, b in itertools.pairwise(ends)):
            return None
        return [series[e] for e in ends]

    def ttm(self, series: dict[date, Value], at: datetime) -> tuple[float, date, date] | None:
        """Sum of the last four consecutive known quarters, the latest quarter's end, and
        the first quarter's end."""
        q = self.last_four(series, at)
        return (sum(v.value for v in q), q[-1].end, q[0].end) if q else None

    def average_assets(self, end: date, first: date, at: datetime) -> float | None:
        """Mean of total assets at ``end`` and four quarters earlier, both known at ``at``
        and positive. The earlier balance is the one ending the quarter before the TTM's
        first quarter (which ends at ``first``), so the two are four quarters apart."""
        known = self.known(self.total_assets, at)
        now = known.get(end)
        if now is None or now.value <= 0:
            return None
        ends = [
            e
            for e in known
            if _in((end - e).days, YEAR_APART) and _in((first - e).days, QUARTER_DAYS)
        ]
        if len(ends) != 1:
            return None
        before = known[ends[0]].value
        return (now.value + before) / 2 if before > 0 else None


# --- accounting revision (P12a sleeve 2) ------------------------------------------------


@dataclass(frozen=True, slots=True)
class Revision:
    """One original 10-Q or 10-K: the quarter's net income change on the same quarter a
    year earlier, both as reported in that filing, over total assets a year earlier.
    ``value`` is None when the filing does not give what that needs; the event still ends
    the previous filing's signal."""

    accn: str
    accepted_at: datetime
    available_at: datetime
    end: date | None
    value: float | None


def _near(d: date, target: date) -> bool:
    return abs((d - target).days) <= REPORT_DATE_SLACK


def _filing_quarters(
    filing: Filing,
    rows: Sequence[Fact],
    nine: dict[date, Fact],
    annual: dict[tuple[date, date], Fact],
) -> tuple[date, float, date, float] | None:
    """(quarter end, this quarter, the year-earlier quarter's end, that quarter) from one
    filing.

    The quarter is the one ending at the filing's report date. A 10-Q gives both
    three-month figures. A 10-K gives the fiscal year and the year before; each fourth
    quarter is that year minus the nine months with the same start, as first reported and
    available by the 10-K, ending one quarter before the year does. The nine months were
    reported on the year's original basis, so the year before is used only where the 10-K
    states it as first reported; a restated year (a different scope) scores nothing."""
    report = filing.report_date
    if report is None:
        return None
    periods = {(f.start, f.end): f.val for f in rows if f.start is not None}
    now: tuple[date, float] | None = None
    prior: tuple[date, float] | None = None
    for (start, end), v in sorted(periods.items()):
        days = (end - start).days
        current = _near(end, report)
        if filing.form == "10-Q":
            if not _in(days, QUARTER_DAYS):
                continue
            q = v
        else:
            n = nine.get(start)
            if not _in(days, YEAR) or n is None or not _in((end - n.end).days, QUARTER_DAYS):
                continue
            if not current:
                first = annual.get((start, end))
                if first is None or first.accn == filing.accn or not _same(first.val, v):
                    continue
            q = v - n.val
        if current:
            now = (end, q)
        elif _in((report - end).days, YEAR_APART):
            prior = (end, q)
    if now is None or prior is None:
        return None
    return now[0], now[1], prior[0], prior[1]


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))


def revisions(filings: Iterable[Filing], facts: Iterable[Fact], q: Quarters) -> list[Revision]:
    """Every original filing's revision event, in order of availability."""
    rows = [f for f in facts if f.namespace == "us-gaap" and f.unit == "USD"]
    by_accn: dict[str, list[Fact]] = defaultdict(list)
    for f in rows:
        by_accn[f.accn].append(f)
    nine_all: dict[str, dict[date, list[Fact]]] = {t: defaultdict(list) for t in NET_INCOME}
    year_all: dict[str, dict[tuple[date, date], list[Fact]]] = {
        t: defaultdict(list) for t in NET_INCOME
    }
    for f in rows:
        if f.tag not in nine_all or f.form not in PERIODIC_FORMS or f.start is None:
            continue
        days = (f.end - f.start).days
        if _in(days, NINE_MONTHS):
            nine_all[f.tag][f.start].append(f)
        elif _in(days, YEAR):
            year_all[f.tag][(f.start, f.end)].append(f)
    out: list[Revision] = []
    for filing in filings:
        if filing.form not in ORIGINAL_FORMS:
            continue
        at = filing.available_at
        own = by_accn.get(filing.accn, [])
        found = None
        for tag in NET_INCOME:
            tagged = [f for f in own if f.tag == tag]
            if not tagged:
                continue
            nine: dict[date, Fact] = {}
            for start, g in nine_all[tag].items():
                first = _first(g)
                if first.available_at <= at:
                    nine[start] = first
            annual: dict[tuple[date, date], Fact] = {}
            for key, g in year_all[tag].items():
                first = _first(g)
                if first.available_at <= at:
                    annual[key] = first
            found = _filing_quarters(filing, tagged, nine, annual)
            if found:
                break
        end: date | None = None
        value: float | None = None
        if found:
            end, now, prior_end, before = found
            # Total assets at the end of the year-earlier quarter itself: the filing's own
            # figure where it states one (a 10-K does; a 10-Q usually does not), otherwise
            # the balance as first reported, known by the filing. Never another date.
            stated = [
                f.val
                for f in own
                if f.tag in TOTAL_ASSETS and f.start is None and f.end == prior_end
            ]
            if stated:
                assets: float | None = stated[0]
            else:
                known = q.known(q.total_assets, at).get(prior_end)
                assets = known.value if known else None
            if assets is not None and assets > 0:
                value = (now - before) / assets
        out.append(Revision(filing.accn, filing.accepted_at, at, end, value))
    return sorted(out, key=lambda r: (r.available_at, r.accepted_at, r.accn))
