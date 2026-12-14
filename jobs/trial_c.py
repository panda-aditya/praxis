"""Run the pre-declared trial C (trailing-IC factor weights) against A (equal weights).

Usage: python jobs/trial_c.py --correcting "why A is being run again"
                              [--start 2017-01-01] [--end 2025-12-31] [--split 2023-01-01]
                              [--db data/praxis.sqlite]

Both strategies run on one load of the store, so they see the same data and fill rules.
Both runs are recorded before either is judged, and both deflated Sharpes are computed
against that one registry, which counts both. The decision rule, declared before C was
built: switch the live strategy to C only if C's Sharpe from ``--split`` beats A's AND
C's deflated Sharpe beats A's. Writes ``reports/portfolio.md`` (A) and
``reports/portfolio-ic.md`` (C).
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.backtest.data import load_fundamentals, load_market  # noqa: E402
from praxis.backtest.engine import Config, Result, run  # noqa: E402
from praxis.evaluation.trials import Registry  # noqa: E402
from praxis.evaluation.version import code_version  # noqa: E402
from praxis.portfolio.report import (  # noqa: E402
    Window,
    attribution,
    performance,
    render,
    windows,
)
from praxis.portfolio.strategy import FactorPortfolio  # noqa: E402
from praxis.store.facts import FactStore  # noqa: E402
from praxis.store.prices import PriceStore  # noqa: E402
from praxis.store.schema import connect  # noqa: E402
from praxis.universe import CikMap, Universe  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2017, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat, default=date(2025, 12, 31))
    ap.add_argument("--split", type=date.fromisoformat, default=date(2023, 1, 1))
    ap.add_argument("--correcting", help="why A, already registered, is being run again")
    args = ap.parse_args()

    t0 = time.perf_counter()
    conn = connect(args.db)
    universe = Universe.load()
    market = load_market(PriceStore(conn), universe, args.start, args.end)
    if not market.symbols():
        raise SystemExit("no prices in the store: run jobs/ingest_prices.py first")
    fundamentals = load_fundamentals(FactStore(conn), CikMap.load())
    config = Config(args.start, args.end, schedule="monthly")
    bounds = [(args.start, args.split - timedelta(days=1)), (args.split, args.end)]

    registry = Registry(REPO / "registry" / "trials.jsonl")
    strategies = {"A": FactorPortfolio(), "C": FactorPortfolio(weighting="trailing_ic")}
    configs = {
        k: {
            **s.config(),
            "start": str(args.start),
            "end": str(args.end),
            "schedule": "monthly",
            "capital": config.capital,
            "costs": vars(config.costs),
            "band_bps": config.band_bps,
        }
        for k, s in strategies.items()
    }
    # Refuse before running anything: C is run once; A again only with a reason.
    if registry.latest_for(configs["C"]) is not None:
        raise SystemExit("trial C is already registered: it is run once")
    if registry.latest_for(configs["A"]) is not None and not args.correcting:
        raise SystemExit("A is already registered: pass --correcting with the reason")

    results: dict[str, Result] = {}
    split_windows: dict[str, list[Window]] = {}
    for k, strategy in strategies.items():
        results[k] = run(strategy, market, universe, config, fundamentals)
        split_windows[k] = windows(results[k], bounds)
        print(f"ran {k} in {time.perf_counter() - t0:.0f}s", flush=True)

    version = code_version(REPO)
    for k, strategy in strategies.items():
        metrics = performance(results[k]).metrics()
        for w, label in zip(split_windows[k], ("before_split", "from_split"), strict=True):
            metrics[f"sharpe_{label}"] = w.sharpe
        correcting = args.correcting if k == "A" and registry.latest_for(configs[k]) else None
        registry.record_run(strategy.name, configs[k], metrics, version, correcting=correcting)

    # Both judged against the same registry, which now holds both runs.
    trials, variance = registry.distinct_configs(), registry.sharpe_variance()
    perf = {k: performance(results[k], trials, variance) for k in strategies}
    outs = {"A": REPO / "reports" / "portfolio.md", "C": REPO / "reports" / "portfolio-ic.md"}
    for k, strategy in strategies.items():
        attr, periods = attribution(strategy.decisions, market, universe)
        outs[k].parent.mkdir(parents=True, exist_ok=True)
        outs[k].write_text(
            render(strategy.name, perf[k], attr, periods, strategy.decisions, split_windows[k]),
            encoding="utf-8",
        )

    late = {k: split_windows[k][-1].sharpe for k in strategies}
    for k in strategies:
        print(
            f"{k}: Sharpe {perf[k].sharpe:.6f}, from {args.split} {late[k]:.6f}, "
            f"deflated {perf[k].deflated_sharpe:.6f} ({perf[k].trials} configurations)"
        )
    switch = late["C"] > late["A"] and perf["C"].deflated_sharpe > perf["A"].deflated_sharpe
    print("decision: " + ("switch live to C" if switch else "A stays live"))
    print(f"total {time.perf_counter() - t0:.0f}s")


if __name__ == "__main__":
    main()
