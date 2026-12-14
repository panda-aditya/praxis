"""The factor research report: scores at each month end, forward returns, IC tables.

Scores come from ``PointInTime`` views, so they use only what was known at each month's
last close. Forward returns are measured afterwards by holding each stock as the
backtester would, which is the one place research looks ahead, by design.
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
from praxis.store.prices import apply_actions_to_holding
from praxis.universe import Universe


def month_ends(start: date, end: date) -> list[date]:
    days = calendar.sessions(start, end)
    return [
        d for d, n in zip(days, [*days[1:], None], strict=True) if n is None or n.month != d.month
    ]


@dataclass(frozen=True)
class Holding:
    """One share held from ``start``'s close to ``end``'s close: what it became."""

    shares: float  # after splits and stock distributions
    cash: float  # dividends and cash distributions received, not reinvested
    price: float  # the last close at or before ``end``
    first_close: float
    ticker: str  # the ticker at ``end``

    @property
    def growth(self) -> float:
        return (self.shares * self.price + self.cash) / self.first_close - 1


def holding_return(
    market: MemoryPrices,
    universe: Universe,
    ticker: str,
    start: date,
    end: date,
    held: bool = False,
) -> tuple[float, str] | None:
    h = holding(market, universe, ticker, start, end, held)
    return (h.growth, h.ticker) if h else None


def holding(
    market: MemoryPrices,
    universe: Universe,
    ticker: str,
    start: date,
    end: date,
    held: bool = False,
) -> Holding | None:
    """Return from holding one share of ``ticker`` from ``start``'s close to ``end``'s
    close, and the ticker it trades under at ``end``.

    The same rules as the backtester: ticker changes carry the holding over, splits and
    dividends apply on their ex-dates, and a stock whose prices stop is held at its last
    close (the delisting policy), so it stays in the cohort instead of dropping out.
    ``None`` if there is no close on ``start``, unless the share is already ``held``, in
    which case it carries its last close from before ``start``.
    """
    first = market.bar(ticker, start)
    if first is None and held:
        first = market.last_bar_before(ticker, start)
    if first is None or first.close <= 0:
        return None
    shares, cash, price = 1.0, 0.0, first.close
    closes_at = calendar.session_close(end)
    if held:
        # A distribution that went ex before this period but was valued only during it
        # (Lennar's Millrose shares) is paid to a holder carried over, as the backtester
        # pays it at the first open after its value is known.
        since = calendar.session_close(start)
        for a in market.actions(ticker, FAR_FUTURE):
            if (a.kind == "cash_dividend" and a.cash is not None and a.ex_date <= start
                    and a.available_at > calendar.session_open(a.ex_date)
                    and since < a.available_at <= closes_at):  # fmt: skip
                cash += a.cash
    for d in calendar.sessions(calendar.next_session(start), end):
        renamed = dict(universe.renames_on(d))
        ticker = renamed.get(ticker, ticker)
        # As in the backtester: an action filed under the old ticker on the day of a
        # ticker change (a spin-off on the day of a new name) is the holding's.
        acts = [a for a in market.actions_on(d) if renamed.get(a.symbol, a.symbol) == ticker]
        # A distribution not yet valued at the ex-date's open counts only once its value
        # is known, and only if that is by this period's close.
        late = [a for a in acts if a.kind == "cash_dividend"
                and a.available_at > calendar.session_open(d)]  # fmt: skip
        acts = [a for a in acts if a not in late]
        if acts:
            before = shares
            shares, cash = apply_actions_to_holding(shares, cash, acts)
            price *= before / shares
        for a in late:
            if a.cash is not None and a.available_at <= closes_at:
                cash += shares * a.cash
        bar = market.bar(ticker, d)
        if bar is not None:
            price = bar.close
    return Holding(shares, cash, price, first.close, ticker)


def forward_returns(
    market: MemoryPrices,
    universe: Universe,
    dates: Sequence[date],
    tickers_by_date: Mapping[date, Iterable[str]],
    horizons: Sequence[int] = (1,),
) -> dict[int, Panel]:
    """Holding returns from each date's close to the close ``h`` dates later, for each
    horizon ``h``. Longer horizons chain the one-period returns of the same holding."""
    one: dict[tuple[int, str, bool], tuple[float, str] | None] = {}

    def step(i: int, t: str, held: bool) -> tuple[float, str] | None:
        if (i, t, held) not in one:
            one[(i, t, held)] = holding_return(market, universe, t, dates[i], dates[i + 1], held)
        return one[(i, t, held)]

    out: dict[int, Panel] = {}
    for h in horizons:
        panel: dict[date, dict[str, float]] = {}
        for i, d in enumerate(dates[: len(dates) - h]):
            row: dict[str, float] = {}
            for t in tickers_by_date[d]:
                growth, cur = 1.0, t
                for j in range(i, i + h):
                    r = step(j, cur, j > i)
                    if r is None:
                        break
                    growth *= 1 + r[0]
                    cur = r[1]
                else:
                    row[t] = growth - 1
            panel[d] = row
        out[h] = panel
    return out


GROSS_PROFIT_NOTE = (
    "gross_profitability is defined only for companies that report a cost of revenue or "
    "gross profit. Banks, insurers, utilities, telecoms, railroads, REITs and hospital "
    "operators mostly report operating costs by type instead, so the factor is missing "
    "for them by construction (about 72% coverage outside financials). The portfolio "
    "still scores those stocks: a stock needs 3 of the 8 factors."
)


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
        lines += coverage
        if "gross_profitability" in self.scores:
            lines += ["", GROSS_PROFIT_NOTE]
        return "\n".join(lines) + "\n"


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
    forward = forward_returns(market, universe, dates, members, horizons)
    return FactorResearch(dates, members, scores, forward)
