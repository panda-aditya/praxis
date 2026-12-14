"""Measure the live strategy without changing it, and write ``reports/diagnostics.md``.

Runs the registered baseline configuration once and reports where its signal goes:
which returns the scores forecast, how scores become target weights and fills, what the
book is exposed to, how well the risk model forecasts its volatility, and its beta to the
S&P 500. It records no trial: it measures the incumbent and selects nothing.

Usage: python jobs/diagnostics.py [--db data/praxis.sqlite] [--start 2017-01-01]
                                  [--end 2025-12-31] [--out reports/diagnostics.md]

Needs prices, opening auctions and fundamentals in the store, and Alpaca keys to fetch
SPY once (cached in ``data/benchmarks/SPY.json``).
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import statistics
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis import calendar  # noqa: E402
from praxis.backtest.data import MemoryPrices, load_fundamentals, load_market  # noqa: E402
from praxis.backtest.engine import Config, Result, run  # noqa: E402
from praxis.backtest.pit import Fundamentals, PointInTime  # noqa: E402
from praxis.config import alpaca_keys  # noqa: E402
from praxis.ingest.alpaca_bars import AlpacaData, http_fetch  # noqa: E402
from praxis.portfolio.attribution import exposures  # noqa: E402
from praxis.portfolio.risk_model import ledoit_wolf, return_matrix  # noqa: E402
from praxis.portfolio.strategy import LOOKBACK, MIN_OBS, Decision, FactorPortfolio  # noqa: E402
from praxis.research.executable import Labels, Panel, ahead, composite, labels  # noqa: E402
from praxis.research.ic import rank_ic  # noqa: E402
from praxis.signals.factors import FACTORS, market_value, zscore  # noqa: E402
from praxis.store.facts import FactStore  # noqa: E402
from praxis.store.prices import PriceStore  # noqa: E402
from praxis.store.schema import connect  # noqa: E402
from praxis.universe import CikMap, Universe  # noqa: E402

SPY_CACHE = REPO / "data" / "benchmarks" / "SPY.json"
PROFITABILITY = "gross_profitability"


# --- small statistics -------------------------------------------------------------------


def ic_stats(scores: Mapping[date, Mapping[str, float]], label: Panel) -> tuple[float, float, int]:
    """Mean monthly rank IC, its t-statistic and the number of months."""
    ics = [
        r for d in sorted(scores) if d in label and (r := rank_ic(scores[d], label[d])) is not None
    ]
    if len(ics) < 2:
        return math.nan, math.nan, len(ics)
    sd = statistics.stdev(ics)
    t = statistics.fmean(ics) / (sd / math.sqrt(len(ics))) if sd else 0.0
    return statistics.fmean(ics), t, len(ics)


def beta_corr(y: Sequence[float], x: Sequence[float]) -> tuple[float, float]:
    if len(y) < 3:
        return math.nan, math.nan
    ya, xa = np.asarray(y), np.asarray(x)
    var = float(np.var(xa, ddof=1))
    cov = float(np.cov(ya, xa, ddof=1)[0, 1])
    sy = float(np.std(ya, ddof=1))
    return (cov / var if var else math.nan), (
        cov / (sy * math.sqrt(var)) if sy and var else math.nan
    )


def pct(x: float, digits: int = 2) -> str:
    return "n/a" if math.isnan(x) else f"{x * 100:+.{digits}f}%"


def num(x: float, digits: int = 3) -> str:
    return "n/a" if math.isnan(x) else f"{x:+.{digits}f}"


# --- data -------------------------------------------------------------------------------


def spy_closes(start: date, end: date) -> dict[date, float]:
    """SPY raw daily closes, fetched once and cached outside the repo's tracked files."""
    if SPY_CACHE.exists():
        cached = json.loads(SPY_CACHE.read_text(encoding="utf-8"))
        closes = {date.fromisoformat(k): float(v) for k, v in cached.items()}
        if closes and min(closes) <= start and max(closes) >= calendar.session_on_or_before(end):
            return closes
    data = AlpacaData(http_fetch(alpaca_keys()))
    bars = data.daily_bars(["SPY"], start, end)["SPY"]
    closes = {b.session: b.close for b in bars}
    SPY_CACHE.parent.mkdir(parents=True, exist_ok=True)
    SPY_CACHE.write_text(
        json.dumps({d.isoformat(): c for d, c in sorted(closes.items())}, indent=0) + "\n",
        encoding="utf-8",
    )
    return closes


# --- sections ---------------------------------------------------------------------------


def section_ics(decisions: Sequence[Decision], lab: Labels) -> list[str]:
    dates = [d.session for d in decisions]
    panels: dict[str, dict[date, dict[str, float]]] = {
        f: {d.session: dict(d.scores[f]) for d in decisions if f in d.scores} for f in FACTORS
    }
    panels["composite"] = {d.session: composite(d.scores) for d in decisions}
    cols = [
        ("close to close, 1m", lab.close_to_close),
        ("executable, 1m", lab.executable),
        ("executable, month 2", ahead(lab.executable, dates, 2)),
        ("executable, month 3", ahead(lab.executable, dates, 3)),
        ("executable, month 4", ahead(lab.executable, dates, 4)),
    ]
    out = [
        "## 1. What the scores forecast",
        "",
        "Mean monthly rank IC (t-statistic) of each factor's score at the month-end decision.",
        "*Close to close* starts at the decision close, as the factor report does. "
        "*Executable* starts at the next session's opening auction, the first price the "
        "strategy can trade, and ends at the opening auction after the next decision. "
        "*Month k* is the executable return of the k-th month after the decision, for the "
        "same score: how long the forecast lasts.",
        "",
        "| score | " + " | ".join(c for c, _ in cols) + " |",
        "|---|" + "---|" * len(cols),
    ]
    for name, panel in panels.items():
        cells = []
        for _, label in cols:
            m, t, _n = ic_stats(panel, label)
            cells.append(f"{num(m, 4)} ({num(t, 2)})")
        out.append(f"| {name} | " + " | ".join(cells) + " |")
    _, _, n = ic_stats(panels["composite"], lab.executable)
    out += [
        "",
        f"{n} months. {lab.dropped} stock-months were left out of the executable labels "
        "because a split or payout went ex at their entry or exit open.",
        "",
    ]
    return out


def section_transfer(decisions: Sequence[Decision], result: Result) -> list[str]:
    corr, top_long, bottom_short = [], [], []
    for d in decisions:
        if not d.weights:
            continue
        comp = composite(d.scores)
        kept = [t for t in d.sectors if t in comp]
        if len(kept) < 5:
            continue
        w = {t: d.weights.get(t, 0.0) for t in kept}
        r = rank_ic({t: comp[t] for t in kept}, w)
        if r is not None:
            corr.append(r)
        ordered = sorted(kept, key=lambda t: (comp[t], t))
        q = len(ordered) // 5
        bottom, top = set(ordered[:q]), set(ordered[-q:])
        long_g = sum(v for v in w.values() if v > 0)
        short_g = -sum(v for v in w.values() if v < 0)
        if long_g > 0:
            top_long.append(sum(v for t, v in w.items() if v > 0 and t in top) / long_g)
        if short_g > 0:
            bottom_short.append(-sum(v for t, v in w.items() if v < 0 and t in bottom) / short_g)
    fills = Counter(f.session.year for f in result.fills)
    unfilled: dict[int, Counter[str]] = defaultdict(Counter)
    for u in result.unfilled:
        unfilled[u.session.year][u.reason] += 1
    gross = [(d.long_value - d.short_value) / d.equity for d in result.days if d.equity > 0]
    net = [(d.long_value + d.short_value) / d.equity for d in result.days if d.equity > 0]
    out = [
        "## 2. From scores to holdings",
        "",
        f"- Rank correlation of the composite score with the target weight, over the names "
        f"the risk model kept (zero weights included): mean {num(statistics.fmean(corr))} "
        f"over {len(corr)} rebalances.",
        f"- Share of long gross in the top composite quintile: "
        f"{pct(statistics.fmean(top_long), 1)}; share of short gross in the bottom quintile: "
        f"{pct(statistics.fmean(bottom_short), 1)}.",
        f"- Realised gross exposure: mean {pct(statistics.fmean(gross), 1)} of equity; "
        f"net exposure: mean {pct(statistics.fmean(net), 2)}, mean absolute "
        f"{pct(statistics.fmean(abs(x) for x in net), 2)}.",
        "",
        "Orders filled and not filled, by year:",
        "",
        "| year | filled | no bar | open beyond limit | fill rate |",
        "|---|---|---|---|---|",
    ]
    for y in sorted(set(fills) | set(unfilled)):
        nb, ob = unfilled[y]["no bar"], unfilled[y]["open beyond limit"]
        total = fills[y] + nb + ob
        rate = fills[y] / total if total else math.nan
        out.append(f"| {y} | {fills[y]} | {nb} | {ob} | {pct(rate, 1)} |")
    other = sorted({r for c in unfilled.values() for r in c} - {"no bar", "open beyond limit"})
    if other:
        out.append(f"\nOther unfilled reasons: {', '.join(other)}.")
    out.append("")
    return out


def section_exposures(
    decisions: Sequence[Decision],
    universe: Universe,
    market: MemoryPrices,
    fundamentals: Fundamentals,
) -> list[str]:
    rows: dict[int, list[dict[str, float]]] = defaultdict(list)
    last: dict[str, float] = {}
    for d in decisions:
        if not d.weights:
            continue
        e = exposures(d.weights, d.scores, d.sectors, d.betas)
        pit = PointInTime(d.session, universe, market, fundamentals)
        caps: dict[str, float] = {}
        for t in d.sectors:
            snap = pit.fundamentals_of(t)
            mv = market_value(pit, t, snap) if snap is not None else None
            if mv and mv > 0:
                caps[t] = math.log(mv)
        size_z = zscore(caps)
        row = dict(e.factors)
        row["size (log market cap)"] = sum(
            w * size_z[t] for t, w in d.weights.items() if t in size_z
        )
        row["beta (model)"] = e.beta
        row["net"] = e.net
        row["gross"] = e.gross
        row["weight with no market cap"] = sum(
            abs(w) for t, w in d.weights.items() if t not in size_z
        )
        rows[d.session.year].append(row)
        last = row
    names = list(last)
    out = [
        "## 3. What the book is exposed to",
        "",
        "Exposure to a score is the sum of weight times z-score across the target book, so "
        "+0.10 means the book leans 0.1 standard deviations of that score per unit of "
        "equity. Volatility exposure is the low_volatility row (positive means low "
        "volatility is held long). Yearly means of the month-end target books, and the "
        "last one.",
        "",
        "| exposure | " + " | ".join(str(y) for y in sorted(rows)) + " | last |",
        "|---|" + "---|" * (len(rows) + 1),
    ]
    for n in names:
        cells = [num(statistics.fmean(r[n] for r in rows[y]), 2) for y in sorted(rows)]
        out.append(f"| {n} | " + " | ".join(cells) + f" | {num(last[n], 2)} |")
    out.append("")
    return out


def section_pnl(decisions: Sequence[Decision], lab: Labels) -> list[str]:
    by_year: dict[int, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    by_sector: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    by_cover: dict[str, float] = defaultdict(float)
    total_ex = total_cc = 0.0
    for d in decisions:
        if not d.weights or d.session not in lab.executable:
            continue
        ex, cc = lab.executable[d.session], lab.close_to_close[d.session]
        prof = d.scores.get(PROFITABILITY, {})
        for t, w in d.weights.items():
            if t in cc:
                total_cc += w * cc[t]
            if t not in ex:
                continue
            p = w * ex[t]
            total_ex += p
            side = "long" if w > 0 else "short"
            by_year[d.session.year][side] += p
            by_sector[d.sectors.get(t) or "unknown"][side] += p
            by_cover["with gross profitability" if t in prof else "without"] += p
    out = [
        "## 4. Where the target book earned and lost (hypothetical)",
        "",
        "Each month-end target book held from the next opening auction to the one after "
        "the next decision, at the executable labels, with no costs, fills or carried "
        "positions: a measure of what the forecasts were worth, not the backtest. Monthly "
        "contributions are summed, in percent of equity.",
        "",
        f"- Sum over all months: executable {pct(total_ex)}, close to close {pct(total_cc)}. "
        "The difference is the overnight move from each decision close to the next "
        "opening auction.",
        "",
        "| year | long side | short side | total |",
        "|---|---|---|---|",
    ]
    for y in sorted(by_year):
        lo, sh = by_year[y]["long"], by_year[y]["short"]
        out.append(f"| {y} | {pct(lo)} | {pct(sh)} | {pct(lo + sh)} |")
    out += ["", "| sector | long side | short side | total |", "|---|---|---|---|"]
    for s in sorted(by_sector, key=lambda s: -(by_sector[s]["long"] + by_sector[s]["short"])):
        lo, sh = by_sector[s]["long"], by_sector[s]["short"]
        out.append(f"| {s} | {pct(lo)} | {pct(sh)} | {pct(lo + sh)} |")
    out += [
        "",
        "| names | total |",
        "|---|---|",
        *(f"| {k} | {pct(v)} |" for k, v in sorted(by_cover.items())),
        "",
    ]
    return out


def section_risk(
    decisions: Sequence[Decision],
    result: Result,
    universe: Universe,
    market: MemoryPrices,
    fundamentals: Fundamentals,
) -> list[str]:
    equity = {d.session: d.equity for d in result.days}
    days = sorted(equity)
    rows: dict[int, list[tuple[float, float, float]]] = defaultdict(list)
    sessions_of = {d.session for d in decisions}
    ordered = sorted(sessions_of)
    for d in decisions:
        if not d.weights:
            continue
        i = ordered.index(d.session)
        until = ordered[i + 1] if i + 1 < len(ordered) else days[-1]
        window = [s for s in days if d.session <= s <= until]
        rets = [equity[b] / equity[a] - 1 for a, b in itertools.pairwise(window)]
        if len(rets) < 10:
            continue
        realised = statistics.stdev(rets) * math.sqrt(252)
        pit = PointInTime(d.session, universe, market, fundamentals)
        sessions = calendar.sessions(calendar.sessions_before(d.session, LOOKBACK), d.session)
        closes = {
            t: {b.session: b.close for b in pit.bars(t, sessions[0], d.session, "total")}
            for t in d.sectors
        }
        kept, returns = return_matrix(closes, sessions, MIN_OBS)
        cov = ledoit_wolf(kept, returns).covariance()
        w = np.array([d.weights.get(t, 0.0) for t in kept])
        forecast = math.sqrt(max(float(w @ cov @ w), 0.0) * 252)
        missing = slots = 0.0
        for t, wt in d.weights.items():
            c = closes.get(t, {})
            for a, b in itertools.pairwise(sessions):
                slots += abs(wt)
                if a not in c or b not in c:
                    missing += abs(wt)
        rows[d.session.year].append((forecast, realised, missing / slots if slots else 0.0))
    out = [
        "## 5. Does the risk model forecast the book's volatility?",
        "",
        "At each rebalance, the risk model's annualised volatility for the target book "
        "(Ledoit-Wolf on the last 252 sessions, as the strategy uses), against the "
        "realised annualised volatility of daily equity until the next rebalance. Missing "
        "returns are counted as zero by the risk model; the last column is their "
        "weight-weighted share for the names held.",
        "",
        "| year | forecast | realised | realised / forecast | missing returns |",
        "|---|---|---|---|---|",
    ]
    all_f, all_r = [], []
    for y in sorted(rows):
        f = statistics.fmean(x[0] for x in rows[y])
        r = statistics.fmean(x[1] for x in rows[y])
        m = statistics.fmean(x[2] for x in rows[y])
        all_f += [x[0] for x in rows[y]]
        all_r += [x[1] for x in rows[y]]
        out.append(f"| {y} | {pct(f, 1)} | {pct(r, 1)} | {r / f:.2f} | {pct(m, 2)} |")
    _, fit = beta_corr(all_r, all_f)
    out += [
        "",
        f"Across {len(all_f)} rebalances: mean forecast {pct(statistics.fmean(all_f), 1)}, "
        f"mean realised {pct(statistics.fmean(all_r), 1)}, correlation of forecast with "
        f"realised {num(fit, 2)}.",
        "",
    ]
    return out


def section_beta(result: Result, spy: Mapping[date, float]) -> list[str]:
    days = [d for d in result.days if d.equity > 0]
    by_year: dict[int, tuple[list[float], list[float]]] = defaultdict(lambda: ([], []))
    ys, xs = [], []
    for a, b in itertools.pairwise(days):
        if a.session not in spy or b.session not in spy:
            continue
        y = b.equity / a.equity - 1
        x = spy[b.session] / spy[a.session] - 1
        ys.append(y)
        xs.append(x)
        by_year[b.session.year][0].append(y)
        by_year[b.session.year][1].append(x)
    beta, corr = beta_corr(ys, xs)
    out = [
        "## 6. Beta to the S&P 500 (SPY)",
        "",
        "Daily strategy returns regressed on SPY's daily price returns.",
        "",
        f"- Whole period: beta {num(beta, 3)}, correlation {num(corr, 2)}, {len(ys)} days.",
        "",
        "| year | beta | correlation |",
        "|---|---|---|",
    ]
    for y in sorted(by_year):
        yb, yc = beta_corr(*by_year[y])
        out.append(f"| {y} | {num(yb, 3)} | {num(yc, 2)} |")
    out.append("")
    return out


def section_years(result: Result) -> list[str]:
    ends: dict[int, float] = {}
    for d in result.days:
        ends[d.session.year] = d.equity
    out = [
        "## 0. The backtest by year",
        "",
        "The actual backtest equity, with costs, by calendar year.",
        "",
        "| year | return |",
        "|---|---|",
    ]
    prev = result.config.capital
    for y in sorted(ends):
        out.append(f"| {y} | {pct(ends[y] / prev - 1)} |")
        prev = ends[y]
    out += [f"\nFinal equity {result.final_equity:,.0f} on {result.config.capital:,.0f}.", ""]
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2017, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat, default=date(2025, 12, 31))
    ap.add_argument("--out", type=Path, default=REPO / "reports" / "diagnostics.md")
    args = ap.parse_args()

    t0 = time.perf_counter()
    conn = connect(args.db)
    universe = Universe.load()
    market = load_market(PriceStore(conn), universe, args.start, args.end)
    if not market.symbols():
        raise SystemExit("no prices in the store: run jobs/ingest_prices.py first")
    fundamentals = load_fundamentals(FactStore(conn), CikMap.load())
    spy = spy_closes(args.start, args.end)
    print(f"loaded in {time.perf_counter() - t0:.0f}s", flush=True)

    strategy = FactorPortfolio()
    result = run(strategy, market, universe, Config(args.start, args.end, schedule="monthly"),
                 fundamentals)  # fmt: skip
    decisions = strategy.decisions
    print(f"backtest done at {time.perf_counter() - t0:.0f}s", flush=True)
    dates = [d.session for d in decisions]
    tickers = {d.session: {t for z in d.scores.values() for t in z} for d in decisions}
    lab = labels(market, universe, dates, tickers)
    print(f"labels done at {time.perf_counter() - t0:.0f}s", flush=True)

    lines = [
        "# Diagnostics of the live strategy",
        "",
        f"The registered baseline (equal-weight composite of {len(FACTORS)} factors, monthly, "
        f"dollar-, beta- and sector-neutral), {args.start} to {args.end}, {len(decisions)} "
        "decisions. This report measures the incumbent; it records no trial and selects "
        "nothing.",
        "",
        *section_years(result),
        *section_ics(decisions, lab),
        *section_transfer(decisions, result),
        *section_exposures(decisions, universe, market, fundamentals),
        *section_pnl(decisions, lab),
        *section_risk(decisions, result, universe, market, fundamentals),
        *section_beta(result, spy),
    ]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    print(f"wrote {args.out} in {time.perf_counter() - t0:.0f}s")


if __name__ == "__main__":
    main()
