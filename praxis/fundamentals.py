"""Point-in-time company fundamentals from SEC XBRL facts.

For a decision time, only facts whose filing was available by then are considered, and
only then are Lumina's rules applied to pick values:

1. **Annual figures are keyed by the period they describe, not by the filing.** Only
   rows whose period spans about a year count as annual, grouped by period end date.
2. **The most recently filed version wins**, among the versions available at the
   decision time. A restatement replaces the original only once it is available.
3. **Tags are chosen per period from ordered candidates**, because filers switch tags
   over time and different filers use different tags for the same concept.
4. **Missing is missing, never zero.** A concept with no usable tag is ``None``.
5. **The balance sheet is read at a single date**, the latest one available, so stale
   values from tags a filer stopped using are not mixed in.

The tag lists and rules 1-5 are adapted from Lumina's ``backend/sec_parser.py``
(https://github.com/panda-aditya/lumina-engine, MIT licence, Copyright (c) 2026 Aditya
Panda). Lumina's package imports its modules by top-level name (``sec_parser``,
``store``), so it can't be installed as a dependency without clashing; the logic is copied
and adapted to work on facts already filtered by availability.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime

from praxis.store.facts import Fact
from praxis.timeutil import require_utc

ANNUAL_FORMS = frozenset({"10-K", "10-K/A", "10-KT", "10-KT/A"})
PERIODIC_FORMS = ANNUAL_FORMS | frozenset({"10-Q", "10-Q/A"})

# 52/53-week fiscal years span 364 or 371 days; this band admits those and rejects
# quarters, half-years and nine-month year-to-date figures.
_MIN_ANNUAL_DAYS, _MAX_ANNUAL_DAYS = 350, 380
# A fiscal year ending this soon after the previous one marks a change of fiscal year end;
# the later, current-basis period is kept.
_MIN_DAYS_BETWEEN_YEARS = 300

# --- Tag candidates (order = priority) ----------------------------------------------

REVENUE_PRIMARY = (
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "SalesRevenueNet",
    "RegulatedAndUnregulatedOperatingRevenue",
)
REVENUE_FALLBACK = (
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "SalesRevenueGoodsNet",
    "SalesRevenueServicesNet",
)
COST_OF_REVENUE = (
    "CostOfRevenue",
    "CostOfGoodsAndServicesSold",
    "CostOfGoodsSold",
    "CostOfServices",
)
GROSS_PROFIT = ("GrossProfit",)
OPERATING_INCOME = ("OperatingIncomeLoss",)
SGA = ("SellingGeneralAndAdministrativeExpense",)
SELLING_AND_MARKETING = ("SellingAndMarketingExpense",)
GENERAL_AND_ADMIN = ("GeneralAndAdministrativeExpense",)
RESEARCH_AND_DEVELOPMENT = (
    "ResearchAndDevelopmentExpense",
    "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost",
)
NET_INCOME = ("NetIncomeLoss", "ProfitLoss")
OPERATING_CASH_FLOW = (
    "NetCashProvidedByUsedInOperatingActivities",
    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
)
TOTAL_ASSETS = ("Assets",)
TOTAL_LIABILITIES = ("Liabilities",)
EQUITY = (
    "StockholdersEquity",
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
)
CASH = (
    "CashAndCashEquivalentsAtCarryingValue",
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    "Cash",
)
# Debt, tried as tiers: the first tier with any value at the balance-sheet date is used,
# so the same borrowing is never counted twice.
DEBT_TIERS: tuple[tuple[str, ...], ...] = (
    ("LongTermDebt",),
    ("LongTermDebtNoncurrent", "LongTermDebtCurrent"),
    ("LongTermDebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligationsCurrent"),
)
SHORT_TERM_DEBT = ("ShortTermBorrowings", "CommercialPaper")  # added on top of the tier
DILUTED_SHARES = ("WeightedAverageNumberOfDilutedSharesOutstanding",)
COVER_PAGE_SHARES = "EntityCommonStockSharesOutstanding"  # dei namespace
BALANCE_SHEET_ANCHOR = ("Assets",)

US_GAAP_TAGS: frozenset[str] = frozenset(
    tag
    for group in (
        REVENUE_PRIMARY,
        REVENUE_FALLBACK,
        COST_OF_REVENUE,
        GROSS_PROFIT,
        OPERATING_INCOME,
        SGA,
        SELLING_AND_MARKETING,
        GENERAL_AND_ADMIN,
        RESEARCH_AND_DEVELOPMENT,
        NET_INCOME,
        OPERATING_CASH_FLOW,
        TOTAL_ASSETS,
        TOTAL_LIABILITIES,
        EQUITY,
        CASH,
        *DEBT_TIERS,
        SHORT_TERM_DEBT,
        DILUTED_SHARES,
    )
    for tag in group
)
DEI_TAGS: frozenset[str] = frozenset({COVER_PAGE_SHARES})
WANTED_TAGS = {"us-gaap": US_GAAP_TAGS, "dei": DEI_TAGS}


@dataclass(frozen=True)
class Annual:
    """One fiscal year's figures, as known at the snapshot's decision time."""

    period_end: date
    revenue: float | None
    gross_profit: float | None
    operating_income: float | None
    net_income: float | None
    operating_cash_flow: float | None
    total_assets: float | None  # at the period end
    total_equity: float | None  # at the period end


@dataclass(frozen=True)
class Snapshot:
    """Everything known about one company's fundamentals at a decision time."""

    as_of: datetime
    annual: tuple[Annual, ...]  # oldest first
    balance_date: date | None
    total_assets: float | None
    total_liabilities: float | None
    total_equity: float | None
    total_debt: float | None
    cash: float | None
    shares_outstanding: float | None  # cover page count
    shares_outstanding_as_of: date | None
    diluted_shares: float | None  # weighted average, latest period
    diluted_shares_as_of: date | None
    latest_available_at: datetime | None  # the newest filing used

    @property
    def latest(self) -> Annual | None:
        return self.annual[-1] if self.annual else None

    def year(self, period_end: date) -> Annual | None:
        return next((a for a in self.annual if a.period_end == period_end), None)


# --- Picking values -----------------------------------------------------------------


def _newest(rows: Iterable[Fact]) -> Fact:
    """The most recently filed version; ties go to the later-available filing."""
    return max(rows, key=lambda f: (f.filed, f.available_at, f.accn))


class _Facts:
    """Facts already filtered to one decision time, indexed by tag."""

    def __init__(self, facts: Iterable[Fact]):
        self.by_tag: dict[tuple[str, str], list[Fact]] = defaultdict(list)
        for f in facts:
            self.by_tag[(f.namespace, f.tag)].append(f)

    def rows(self, tag: str, unit: str = "USD", namespace: str = "us-gaap") -> list[Fact]:
        return [f for f in self.by_tag.get((namespace, tag), []) if f.unit == unit]

    def annual(self, tag: str) -> dict[date, float]:
        """Annual-duration values of one tag from annual reports, by period end."""
        by_end: dict[date, list[Fact]] = defaultdict(list)
        for f in self.rows(tag):
            days = f.days
            if f.form in ANNUAL_FORMS and days and _MIN_ANNUAL_DAYS <= days <= _MAX_ANNUAL_DAYS:
                by_end[f.end].append(f)
        return {end: _newest(rows).val for end, rows in by_end.items()}

    def first_available(self, tags: Sequence[str]) -> dict[date, float]:
        out: dict[date, float] = {}
        for tag in tags:
            for end, v in self.annual(tag).items():
                out.setdefault(end, v)
        return out

    def instant(self, tag: str, on: date) -> float | None:
        hits = [
            f
            for f in self.rows(tag)
            if f.end == on and f.start is None and f.form in PERIODIC_FORMS
        ]
        return _newest(hits).val if hits else None

    def first_instant(self, tags: Sequence[str], on: date) -> float | None:
        for tag in tags:
            v = self.instant(tag, on)
            if v is not None:
                return v
        return None

    # --- concepts ---------------------------------------------------------------------

    def revenue(self) -> dict[date, float]:
        """Total revenue per period. Among the primary tags the largest value wins (filers
        reporting several use the broadest for total revenue); fallback tags fill only
        periods the primary tags don't cover."""
        candidates: dict[date, list[float]] = defaultdict(list)
        for tag in REVENUE_PRIMARY:
            for end, v in self.annual(tag).items():
                if v > 0:
                    candidates[end].append(v)
        out = {end: max(vs) for end, vs in candidates.items()}
        for tag in REVENUE_FALLBACK:
            for end, v in self.annual(tag).items():
                if v > 0:
                    out.setdefault(end, v)
        return out

    def operating_income(self, revenue: dict[date, float]) -> dict[date, float]:
        """Reported where available; otherwise revenue less cost of revenue, overhead and
        R&D, but only when cost of revenue and overhead are both reported."""
        out = dict(self.first_available(OPERATING_INCOME))
        cost = self.first_available(COST_OF_REVENUE)
        sga = self.first_available(SGA)
        s_and_m = self.first_available(SELLING_AND_MARKETING)
        g_and_a = self.first_available(GENERAL_AND_ADMIN)
        r_and_d = self.first_available(RESEARCH_AND_DEVELOPMENT)
        for end, rev in revenue.items():
            if end in out or end not in cost:
                continue
            if end in sga:
                overhead = sga[end]
            elif end in s_and_m and end in g_and_a:
                overhead = s_and_m[end] + g_and_a[end]
            else:
                continue
            out[end] = rev - cost[end] - overhead - r_and_d.get(end, 0.0)
        return out

    def gross_profit(self, revenue: dict[date, float]) -> dict[date, float]:
        out = dict(self.first_available(GROSS_PROFIT))
        cost = self.first_available(COST_OF_REVENUE)
        for end, rev in revenue.items():
            if end not in out and end in cost:
                out[end] = rev - cost[end]
        return out

    def balance_date(self) -> date | None:
        ends = [
            f.end
            for tag in BALANCE_SHEET_ANCHOR
            for f in self.rows(tag)
            if f.start is None and f.form in PERIODIC_FORMS
        ]
        return max(ends) if ends else None

    def total_debt(self, on: date) -> float | None:
        debt: float | None = None
        for tier in DEBT_TIERS:
            values = [v for v in (self.instant(t, on) for t in tier) if v is not None]
            if values:
                debt = sum(values)
                break
        short = [v for v in (self.instant(t, on) for t in SHORT_TERM_DEBT) if v is not None]
        if short:
            debt = (debt or 0.0) + sum(short)
        return debt

    def diluted_shares(self) -> tuple[float | None, date | None]:
        """Latest diluted weighted-average count, preferring the shortest (most current)
        period among those ending on the latest date."""
        rows = [
            f
            for tag in DILUTED_SHARES
            for f in self.rows(tag, unit="shares")
            if f.start is not None and f.form in PERIODIC_FORMS and f.val > 0
        ]
        if not rows:
            return None, None
        latest = max(f.end for f in rows)
        at_latest = [f for f in rows if f.end == latest]
        shortest = min(f.days or 0 for f in at_latest)
        best = _newest(f for f in at_latest if (f.days or 0) == shortest)
        return best.val, latest

    def cover_shares(self) -> tuple[float | None, date | None]:
        rows = [f for f in self.rows(COVER_PAGE_SHARES, unit="shares", namespace="dei") if f.val]
        if not rows:
            return None, None
        best = max(rows, key=lambda f: (f.end, f.filed, f.available_at, f.accn))
        return best.val, best.end


def snapshot(facts: Iterable[Fact], as_of: datetime) -> Snapshot:
    """Fundamentals known at ``as_of``. Facts available later are dropped *first*."""
    as_of = require_utc(as_of)
    visible = [f for f in facts if f.available_at <= as_of]
    fx = _Facts(visible)

    revenue = fx.revenue()
    operating_income = fx.operating_income(revenue)
    gross_profit = fx.gross_profit(revenue)
    net_income = fx.first_available(NET_INCOME)
    cfo = fx.first_available(OPERATING_CASH_FLOW)

    # A fiscal year is any period with revenue or net income (banks report no revenue
    # tag Praxis reads, but do report net income).
    ends: list[date] = []
    for end in sorted(set(revenue) | set(net_income)):
        if ends and (end - ends[-1]).days < _MIN_DAYS_BETWEEN_YEARS:
            ends[-1] = end
        else:
            ends.append(end)
    annual = tuple(
        Annual(
            period_end=end,
            revenue=revenue.get(end),
            gross_profit=gross_profit.get(end),
            operating_income=operating_income.get(end),
            net_income=net_income.get(end),
            operating_cash_flow=cfo.get(end),
            total_assets=fx.first_instant(TOTAL_ASSETS, end),
            total_equity=fx.first_instant(EQUITY, end),
        )
        for end in ends
    )

    on = fx.balance_date()
    shares, shares_as_of = fx.cover_shares()
    diluted, diluted_as_of = fx.diluted_shares()
    return Snapshot(
        as_of=as_of,
        annual=annual,
        balance_date=on,
        total_assets=fx.first_instant(TOTAL_ASSETS, on) if on else None,
        total_liabilities=fx.first_instant(TOTAL_LIABILITIES, on) if on else None,
        total_equity=fx.first_instant(EQUITY, on) if on else None,
        total_debt=fx.total_debt(on) if on else None,
        cash=fx.first_instant(CASH, on) if on else None,
        shares_outstanding=shares,
        shares_outstanding_as_of=shares_as_of,
        diluted_shares=diluted,
        diluted_shares_as_of=diluted_as_of,
        latest_available_at=max((f.available_at for f in visible), default=None),
    )


class CompanyFacts:
    """One company's facts in memory, for many snapshots over time.

    A snapshot only changes when another filing becomes available, so snapshots are
    cached by how many facts are visible.
    """

    def __init__(self, facts: Iterable[Fact]):
        self.facts = sorted(facts, key=lambda f: (f.available_at, f.accn, f.tag))
        self._times = [f.available_at for f in self.facts]
        self._cache: dict[int, Snapshot] = {}

    def snapshot(self, as_of: datetime) -> Snapshot:
        n = bisect_right(self._times, require_utc(as_of))
        cached = self._cache.get(n)
        if cached is None:
            cached = snapshot(self.facts[:n], as_of)
            self._cache[n] = cached
        # The figures depend only on the visible facts; the decision time is the caller's.
        as_of = require_utc(as_of)
        return cached if cached.as_of == as_of else replace(cached, as_of=as_of)
