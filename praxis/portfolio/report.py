"""The portfolio backtest report: net-of-cost performance, turnover, costs, deflated Sharpe
against every configuration tried, exposures and return attribution."""

from __future__ import annotations

import dataclasses
import itertools
import math
import statistics
from dataclasses import dataclass
from datetime import date

from praxis.backtest.data import MemoryPrices
from praxis.backtest.engine import Result
from praxis.evaluation.stats import (
    deflated_sharpe,
    expected_max_sharpe,
    kurtosis,
    sharpe,
    skewness,
)
from praxis.portfolio.attribution import Attribution, attribute, exposures
from praxis.portfolio.strategy import Decision
from praxis.research.report import holding_return
from praxis.universe import Universe

DAYS_PER_YEAR = 252


@dataclass(frozen=True)
class Performance:
    start: str
    end: str
    days: int
    total_return: float
    annual_return: float
    annual_vol: float
    sharpe: float  # annualised, net of costs
    daily_sharpe: float
    skew: float
    kurt: float
    max_drawdown: float
    annual_turnover: float  # traded notional / average equity, per year
    trading_costs: float
    borrow_costs: float
    trials: int
    expected_max_daily_sharpe: float
    deflated_sharpe: float  # P(true Sharpe > the best expected by luck across the trials)

    def metrics(self) -> dict[str, float]:
        return {
            "sharpe": self.daily_sharpe,
            "annual_sharpe": self.sharpe,
            "annual_return": self.annual_return,
            "annual_vol": self.annual_vol,
            "max_drawdown": self.max_drawdown,
            "annual_turnover": self.annual_turnover,
            "days": float(self.days),
        }


def performance(result: Result, trials: int = 1, sharpe_variance: float = 0.0) -> Performance:
    eq = [d.equity for d in result.days]
    if len(eq) < 3:
        raise ValueError("too short a run to measure")
    rets = [b / a - 1 for a, b in itertools.pairwise(eq)]
    sr = sharpe(rets)
    peak, mdd = eq[0], 0.0
    for e in eq:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    years = len(rets) / DAYS_PER_YEAR
    skew, kurt = skewness(rets), kurtosis(rets)
    trials = max(trials, 1)
    if trials > 1 and sharpe_variance <= 0.0:
        # With no spread of Sharpes across the trials, the deflation would assume luck
        # cannot raise the best one at all, and report an undeflated figure as deflated.
        raise ValueError(
            f"a deflated Sharpe over {trials} trials needs the variance of their Sharpes; "
            "got none (do the registered trials record a comparable daily 'sharpe'?)"
        )
    return Performance(
        start=result.days[0].session.isoformat(),
        end=result.days[-1].session.isoformat(),
        days=len(rets),
        total_return=eq[-1] / eq[0] - 1,
        annual_return=statistics.fmean(rets) * DAYS_PER_YEAR,
        annual_vol=statistics.stdev(rets) * math.sqrt(DAYS_PER_YEAR),
        sharpe=sr * math.sqrt(DAYS_PER_YEAR),
        daily_sharpe=sr,
        skew=skew,
        kurt=kurt,
        max_drawdown=mdd,
        annual_turnover=sum(d.traded_notional for d in result.days) / statistics.fmean(eq) / years,
        trading_costs=sum(d.trading_costs for d in result.days),
        borrow_costs=sum(d.borrow_costs for d in result.days),
        trials=trials,
        expected_max_daily_sharpe=expected_max_sharpe(trials, sharpe_variance),
        deflated_sharpe=deflated_sharpe(sr, len(rets), trials, sharpe_variance, skew, kurt),
    )


@dataclass(frozen=True)
class Window:
    start: str
    end: str
    days: int
    annual_return: float
    sharpe: float  # annualised, net


def windows(result: Result, bounds: list[tuple[date, date]]) -> list[Window]:
    """Net performance over sub-periods: the daily returns whose day falls in each."""
    out = []
    for lo, hi in bounds:
        rets = [
            b.equity / a.equity - 1
            for a, b in itertools.pairwise(result.days)
            if lo <= b.session <= hi
        ]
        if len(rets) < 3:
            continue
        out.append(
            Window(
                lo.isoformat(),
                hi.isoformat(),
                len(rets),
                statistics.fmean(rets) * DAYS_PER_YEAR,
                sharpe(rets) * math.sqrt(DAYS_PER_YEAR),
            )
        )
    return out


def attribution(
    decisions: list[Decision], market: MemoryPrices, universe: Universe
) -> tuple[Attribution, int]:
    """Sum of each holding period's attribution, at the weights decided at its start, and
    the number of periods."""
    total = Attribution()
    periods = 0
    for a, b in itertools.pairwise(decisions):
        if not a.weights:
            continue
        tickers = sorted({t for z in a.scores.values() for t in z} | set(a.weights))
        returns: dict[str, float] = {}
        for t in tickers:
            r = holding_return(market, universe, t, a.session, b.session)
            if r is not None:
                returns[t] = r[0]
        total.add(attribute(a.weights, returns, a.scores, a.sectors))
        periods += 1
    return total, periods


def render(
    name: str,
    perf: Performance,
    attr: Attribution,
    periods: int,
    decisions: list[Decision],
    by_window: list[Window] | None = None,
) -> str:
    p = perf
    lines = [
        f"# {name}: backtest {p.start} to {p.end}",
        "",
        "Net of trading costs and borrow. Paper simulation, not real money.",
        "",
        "| measure | value |",
        "|---|---|",
        f"| total return | {p.total_return:+.2%} |",
        f"| annual return | {p.annual_return:+.2%} |",
        f"| annual volatility | {p.annual_vol:.2%} |",
        f"| Sharpe (annualised, net) | {p.sharpe:.2f} |",
        f"| max drawdown | {p.max_drawdown:.2%} |",
        f"| annual turnover | {p.annual_turnover:.1f}x |",
        f"| trading costs | ${p.trading_costs:,.0f} |",
        f"| borrow costs | ${p.borrow_costs:,.0f} |",
        f"| configurations tried (trial registry) | {p.trials} |",
        f"| Sharpe the best of them would show by luck (daily) "
        f"| {p.expected_max_daily_sharpe:.4f} |",
        f"| deflated Sharpe | {p.deflated_sharpe:.3f} |",
        "",
    ]
    if by_window:
        lines += [
            "## By period",
            "",
            "| period | days | annual return | Sharpe |",
            "|---|---|---|---|",
        ]
        lines += [
            f"| {w.start} to {w.end} | {w.days} | {w.annual_return:+.2%} | {w.sharpe:.2f} |"
            for w in by_window
        ]
        lines += [""]
    lines += [
        f"## Return by source ({periods} holding periods, at start-of-period weights)",
        "",
        "Hypothetical: the target weights' close-to-close returns, before costs and without "
        "missed fills or the overnight move before the first fill, so it does not add up to "
        "the net return above.",
        "",
        "| source | return |",
        "|---|---|",
        f"| market | {attr.market:+.2%} |",
    ]
    lines += [f"| factor: {k} | {v:+.2%} |" for k, v in sorted(attr.factors.items())]
    lines += [f"| specific | {attr.specific:+.2%} |", f"| **total** | {attr.total:+.2%} |"]
    lines += ["", "## Return by sector", "", "| sector | return |", "|---|---|"]
    lines += [f"| {k} | {v:+.2%} |" for k, v in sorted(attr.sectors.items())]
    held = [d for d in decisions if d.weights]
    if held:
        last = held[-1]
        e = exposures(last.weights, last.scores, last.sectors, last.betas)
        lines += [
            "",
            f"## Exposures at the last rebalance ({last.session})",
            "",
            f"Gross {e.gross:.2f}, net {e.net:+.4f}, beta {e.beta:+.4f}.",
            "",
            "| factor | exposure |",
            "|---|---|",
        ]
        lines += [f"| {k} | {v:+.3f} |" for k, v in e.factors.items()]
        lines += ["", "| sector | net weight |", "|---|---|"]
        lines += [f"| {k} | {v:+.4f} |" for k, v in e.sectors.items()]
        if last.factor_weights:
            lines += ["", "| factor | composite weight (trailing IC) |", "|---|---|"]
            total = sum(last.factor_weights.values())
            lines += [f"| {k} | {v / total:.3f} |" for k, v in last.factor_weights.items()]
    return "\n".join(lines) + "\n"


def summary(
    name: str,
    perf: Performance,
    attr: Attribution,
    periods: int,
    decisions: list[Decision],
    wins: list[Window],
    result: Result,
) -> dict[str, object]:
    """The report's figures as data, for the site: the same numbers :func:`render` prints,
    plus the daily equity, long and short book, turnover and costs."""
    held = [d for d in decisions if d.weights]
    expo: dict[str, object] | None = None
    if held:
        last = held[-1]
        e = exposures(last.weights, last.scores, last.sectors, last.betas)
        expo = {
            "session": last.session.isoformat(),
            "gross": e.gross,
            "net": e.net,
            "beta": e.beta,
            "factors": e.factors,
            "sectors": e.sectors,
            "names": len(last.weights),
        }
    return {
        "strategy": name,
        "performance": dataclasses.asdict(perf),
        "windows": [dataclasses.asdict(w) for w in wins],
        "attribution": {
            "periods": periods,
            "total": attr.total,
            "market": attr.market,
            "factors": dict(sorted(attr.factors.items())),
            "specific": attr.specific,
            "sectors": dict(sorted(attr.sectors.items())),
        },
        "exposures": expo,
        "days": [
            {
                "session": d.session.isoformat(),
                "equity": round(d.equity, 2),
                "long": round(d.long_value, 2),
                "short": round(d.short_value, 2),
                "traded": round(d.traded_notional, 2),
                "costs": round(d.trading_costs + d.borrow_costs, 2),
            }
            for d in result.days
        ],
    }
