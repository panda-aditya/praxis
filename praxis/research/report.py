"""The factor research report: scores at each month end, forward returns, IC tables.

Scores come from ``PointInTime`` views, so they use only what was known at each month's
last close. Forward returns are measured afterwards from total-return closes, which is
the one place research looks ahead, by design.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from praxis import calendar
from praxis.backtest.data import FAR_FUTURE, MemoryPrices
from praxis.backtest.pit import Fundamentals, PointInTime
from praxis.research.ic import HEADER, Panel, decay, summarise
from praxis.signals.factors import FACTORS, Factor, cross_section
from praxis.universe import Universe


def month_ends(start: date, end: date) -> list[date]:
    days = calendar.sessions(start, end)
    return [
        d for d, n in zip(days, [*days[1:], None], strict=True) if n is None or n.month != d.month
    ]


def forward_returns(
    market: MemoryPrices, dates: Sequence[date], tickers_by_date: Mapping[date, Iterable[str]],
    horizon: int = 1,
) -> Panel:  # fmt: skip
    """Total return from each date's close to the close ``horizon`` dates later."""
    out: dict[date, dict[str, float]] = {}
    for i, d in enumerate(dates[: len(dates) - horizon]):
        nxt = dates[i + horizon]
        row: dict[str, float] = {}
        for t in tickers_by_date[d]:
            bars = market.bars(t, d, nxt, FAR_FUTURE, "total")
            if len(bars) >= 2 and bars[0].session == d and bars[0].close > 0:
                row[t] = bars[-1].close / bars[0].close - 1
        out[d] = row
    return out


@dataclass
class FactorResearch:
    dates: list[date]
    members: dict[date, frozenset[str]]
    scores: dict[str, dict[date, dict[str, float]]]  # factor -> date -> ticker -> score
    forward: dict[int, Panel]  # horizon -> panel

    def render(self) -> str:
        lines = [
            "# Factor research",
            "",
            f"Month ends {self.dates[0]} to {self.dates[-1]} ({len(self.dates)} dates). "
            "Scores are winsorised, ranked and sector-neutralised; returns are total "
            "returns to the next month end.",
            "",
            HEADER,
        ]
        for name, panel in self.scores.items():
            s = summarise(panel, self.forward[1])
            lines.append(s.row(name) if s else f"| {name} | 0 | - | - | - | - | - |")
        lines += ["", "## Decay (mean rank IC by horizon in months)", ""]
        horizons = sorted(self.forward)
        lines.append("| factor | " + " | ".join(f"{h}m" for h in horizons) + " |")
        lines.append("|---|" + "---|" * len(horizons))
        for name, panel in self.scores.items():
            d = decay(panel, self.forward)
            cells = [f"{d[h]:+.4f}" if d[h] is not None else "-" for h in horizons]
            lines.append(f"| {name} | " + " | ".join(cells) + " |")
        coverage = []
        for name, panel in self.scores.items():
            if panel:
                scored = sum(len(v) for v in panel.values())
                total = sum(len(self.members[d]) for d in panel)
                coverage.append(f"| {name} | {scored / total:.0%} |")
        lines += ["", "## Coverage (scored member-months)", "", "| factor | share |", "|---|---|"]
        return "\n".join(lines + coverage) + "\n"


def research(
    universe: Universe,
    market: MemoryPrices,
    fundamentals: Fundamentals | None,
    start: date,
    end: date,
    factors: Mapping[str, Factor] = FACTORS,
    horizons: Sequence[int] = (1, 3, 6, 12),
) -> FactorResearch:
    dates = month_ends(start, end)
    members = {d: universe.members(d) for d in dates}
    scores: dict[str, dict[date, dict[str, float]]] = {name: {} for name in factors}
    for d in dates:
        pit = PointInTime(d, universe, market, fundamentals)
        tickers = sorted(members[d])
        sectors = {t: pit.sector(t) for t in tickers} if fundamentals is not None else None
        for name, f in factors.items():
            if fundamentals is None and name not in ("momentum", "reversal", "low_volatility"):
                continue
            raw = f(pit, tickers)
            if raw:
                scores[name][d] = cross_section(raw, sectors)
    forward = {h: forward_returns(market, dates, members, h) for h in horizons}
    return FactorResearch(dates, members, scores, forward)
