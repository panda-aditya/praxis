"""Backtest the factor portfolio and write ``reports/portfolio.md``.

Usage: python jobs/portfolio_backtest.py [--start 2017-01-01] [--end 2025-12-31]
                                         [--schedule monthly] [--db data/praxis.sqlite]
                                         [--weighting equal|trailing_ic] [--out PATH]
                                         [--json PATH]

The same figures are written as data next to the report (``--json``, by default
``reports/portfolio.json``), for the site.

Needs prices (jobs/ingest_prices.py) and fundamentals (jobs/ingest_fundamentals.py). The
run is recorded in the trial registry before its deflated Sharpe is computed, so the
count of configurations tried always includes it.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.backtest.data import load_fundamentals, load_market  # noqa: E402
from praxis.backtest.engine import Config, run  # noqa: E402
from praxis.evaluation.trials import Registry  # noqa: E402
from praxis.evaluation.version import code_version  # noqa: E402
from praxis.portfolio.report import (  # noqa: E402
    attribution,
    performance,
    render,
    summary,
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
    ap.add_argument("--schedule", choices=["daily", "weekly", "monthly"], default="monthly")
    ap.add_argument("--out", type=Path, default=REPO / "reports" / "portfolio.md")
    ap.add_argument("--json", type=Path, default=None, help="default: --out with .json")
    ap.add_argument("--weighting", choices=["equal", "trailing_ic"], default="equal")
    ap.add_argument(
        "--split",
        type=date.fromisoformat,
        default=date(2023, 1, 1),
        help="the report also shows performance before and from this date",
    )
    ap.add_argument(
        "--correcting",
        help="the reason for running an already-registered configuration again; it is "
        "then recorded as a correction of its trial",
    )
    args = ap.parse_args()

    t0 = time.perf_counter()
    conn = connect(args.db)
    universe = Universe.load()
    market = load_market(PriceStore(conn), universe, args.start, args.end)
    if not market.symbols():
        raise SystemExit("no prices in the store: run jobs/ingest_prices.py first")
    fundamentals = load_fundamentals(FactStore(conn), CikMap.load())
    loaded = time.perf_counter()

    strategy = FactorPortfolio(weighting=args.weighting)
    config = Config(args.start, args.end, schedule=args.schedule)
    result = run(strategy, market, universe, config, fundamentals)
    ran = time.perf_counter()

    version = code_version(REPO)
    registry = Registry(REPO / "registry" / "trials.jsonl")
    trial_config = {
        **strategy.config(),
        "start": str(args.start),
        "end": str(args.end),
        "schedule": args.schedule,
        "capital": config.capital,
        "costs": vars(config.costs),
        "band_bps": config.band_bps,
    }
    first = performance(result)
    registry.record_run(
        strategy.name, trial_config, first.metrics(), version, correcting=args.correcting
    )
    perf = performance(result, registry.distinct_configs(), registry.sharpe_variance())
    attr, periods = attribution(strategy.decisions, market, universe)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    wins = windows(result, [(args.start, args.split - timedelta(days=1)), (args.split, args.end)])
    args.out.write_text(
        render(strategy.name, perf, attr, periods, strategy.decisions, wins), encoding="utf-8"
    )
    data = summary(strategy.name, perf, attr, periods, strategy.decisions, wins, result)
    data["trial_config"] = trial_config
    data["code_version"] = version
    (args.json or args.out.with_suffix(".json")).write_text(
        json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        f"wrote {args.out}: Sharpe {perf.sharpe:.2f}, deflated {perf.deflated_sharpe:.3f}, "
        f"{perf.trials} trials; load {loaded - t0:.0f}s, backtest {ran - loaded:.0f}s, "
        f"total {time.perf_counter() - t0:.0f}s"
    )


if __name__ == "__main__":
    main()
