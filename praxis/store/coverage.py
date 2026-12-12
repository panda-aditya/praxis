"""How much of the point-in-time universe has price data.

The unit is the member-session: one stock on one session on which it was an index member.
Counting member-sessions, rather than members with no data at all, catches stocks whose
bars stop while they are still in the index, which is where survivorship bias hides.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from praxis import calendar
from praxis.fundamentals import CompanyFacts
from praxis.store.facts import FactStore
from praxis.store.prices import PriceStore
from praxis.universe import CikMap, Universe


@dataclass(frozen=True)
class StoppedEarly:
    ticker: str
    last_bar: date
    last_member_session: date
    missing_after_last_bar: int


@dataclass
class Coverage:
    start: date
    end: date
    member_sessions: int = 0
    missing: int = 0
    by_year: dict[int, list[int]] = field(default_factory=dict)  # year -> [member, missing]
    no_data: list[str] = field(default_factory=list)
    stopped_early: list[StoppedEarly] = field(default_factory=list)

    @property
    def missing_share(self) -> float:
        return self.missing / self.member_sessions if self.member_sessions else 0.0

    def render(self) -> str:
        lines = [
            f"price coverage {self.start}..{self.end}: {self.missing:,} of "
            f"{self.member_sessions:,} member-sessions missing ({self.missing_share:.2%})",
        ]
        for year, (n, m) in sorted(self.by_year.items()):
            lines.append(f"  {year}: {m:,}/{n:,} missing ({m / n:.2%})")
        lines.append(f"members with no bars at all: {len(self.no_data)}")
        if self.no_data:
            lines.append("  " + " ".join(sorted(self.no_data)))
        lines.append(f"members whose bars stop while still in the index: {len(self.stopped_early)}")
        for s in sorted(self.stopped_early, key=lambda s: (-s.missing_after_last_bar, s.ticker)):
            lines.append(
                f"  {s.ticker:7} last bar {s.last_bar}, member until {s.last_member_session}, "
                f"{s.missing_after_last_bar} sessions missing"
            )
        return "\n".join(lines)


def price_coverage(universe: Universe, store: PriceStore, start: date, end: date) -> Coverage:
    end = min(end, universe.anchor_date)
    cov = Coverage(start=start, end=end)
    have: dict[str, set[date]] = {}
    member_sessions: dict[str, list[date]] = defaultdict(list)
    for s in calendar.sessions(start, end):
        year = cov.by_year.setdefault(s.year, [0, 0])
        for t in universe.members(s):
            if t not in have:
                have[t] = store.sessions_with_bars(t)
            member_sessions[t].append(s)
            cov.member_sessions += 1
            year[0] += 1
            if s not in have[t]:
                cov.missing += 1
                year[1] += 1
    for t, sessions in member_sessions.items():
        bars = {s for s in sessions if s in have[t]}
        if not bars:
            cov.no_data.append(t)
            continue
        last_bar = max(bars)
        after = [s for s in sessions if s > last_bar]
        if after:
            cov.stopped_early.append(StoppedEarly(t, last_bar, sessions[-1], len(after)))
    return cov


@dataclass
class FundamentalsCoverage:
    """Member-months (members on each month's last session) with usable fundamentals."""

    by_year: dict[int, list[int]] = field(default_factory=dict)  # [members, cik, fresh annual]
    missing_cik: set[str] = field(default_factory=set)
    stale: set[str] = field(default_factory=set)

    def render(self) -> str:
        lines = ["fundamentals coverage (members on each month's last session):"]
        tot = [0, 0, 0]
        for year, (n, c, f) in sorted(self.by_year.items()):
            tot = [tot[0] + n, tot[1] + c, tot[2] + f]
            lines.append(
                f"  {year}: {n:,} member-months, CIK {c / n:.1%}, fresh annual {f / n:.1%}"
            )
        if tot[0]:
            lines.append(
                f"  all: {tot[0]:,} member-months, CIK {tot[1] / tot[0]:.1%}, "
                f"fresh annual {tot[2] / tot[0]:.1%}"
            )
        lines.append(f"tickers with no CIK: {len(self.missing_cik)}")
        if self.missing_cik:
            lines.append("  " + " ".join(sorted(self.missing_cik)))
        return "\n".join(lines)


def fundamentals_coverage(
    universe: Universe,
    ciks: CikMap,
    facts: FactStore,
    start: date,
    end: date,
    max_age_days: int = 450,
) -> FundamentalsCoverage:
    """A member counts as covered when, at that session's close, its latest available
    fiscal year ended no more than ``max_age_days`` earlier."""
    cov = FundamentalsCoverage()
    loaded: dict[str, CompanyFacts] = {}
    days = calendar.sessions(start, min(end, universe.anchor_date))
    month_ends = [d for d, nxt in zip(days, [*days[1:], None], strict=True)
                  if nxt is None or nxt.month != d.month]  # fmt: skip
    for d in month_ends:
        row = cov.by_year.setdefault(d.year, [0, 0, 0])
        at = calendar.session_close(d)
        for t in universe.members(d):
            row[0] += 1
            cik = ciks.cik(t, d)
            if cik is None:
                cov.missing_cik.add(t)
                continue
            row[1] += 1
            if cik not in loaded:
                loaded[cik] = CompanyFacts(facts.facts(cik))
            latest = loaded[cik].snapshot(at).latest
            if latest is not None and (d - latest.period_end).days <= max_age_days:
                row[2] += 1
            else:
                cov.stale.add(t)
    return cov
