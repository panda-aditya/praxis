"""Write the factor research report (``reports/factors.md``) from the local store.

Usage: python jobs/factor_report.py [--db data/praxis.sqlite] [--start 2017-01-01] [--end DATE]
                                    [--correcting "why the factors are being measured again"]

Needs prices (jobs/ingest_prices.py) and fundamentals (jobs/ingest_fundamentals.py).
Every factor evaluated is recorded in the trial registry (``registry/trials.jsonl``).
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.backtest.data import load_fundamentals, load_market  # noqa: E402
from praxis.evaluation.trials import Registry  # noqa: E402
from praxis.evaluation.version import code_version  # noqa: E402
from praxis.research.ic import summarise  # noqa: E402
from praxis.research.report import research  # noqa: E402
from praxis.store.facts import FactStore  # noqa: E402
from praxis.store.prices import PriceStore  # noqa: E402
from praxis.store.schema import connect  # noqa: E402
from praxis.universe import CikMap, Universe  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2017, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat, default=date(2025, 12, 31))
    ap.add_argument("--out", type=Path, default=REPO / "reports" / "factors.md")
    ap.add_argument(
        "--correcting",
        help="the reason for measuring already-registered factors again; each is then "
        "recorded as a correction of its trial",
    )
    args = ap.parse_args()

    t0 = time.perf_counter()
    conn = connect(args.db)
    universe = Universe.load()
    market = load_market(PriceStore(conn), universe, args.start, args.end)
    if not market.symbols():
        raise SystemExit("no prices in the store: run jobs/ingest_prices.py first")
    fundamentals = load_fundamentals(FactStore(conn), CikMap.load())
    result = research(universe, market, fundamentals, args.start, args.end)
    version = code_version(REPO)
    registry = Registry(REPO / "registry" / "trials.jsonl")
    runs = []
    for name, panel in result.scores.items():
        s = summarise(panel, result.forward[1])
        if s is None:
            continue
        config = {"kind": "factor_ic", "factor": name, "start": str(args.start),
                  "end": str(args.end), "transform": "winsorise 1%, rank, FF12-demean, z",
                  "horizon_months": 1}  # fmt: skip
        metrics = {"mean_ic": s.mean_ic, "mean_rank_ic": s.mean_rank_ic,
                   "rank_ic_t": s.rank_ic_t, "spread": s.spread, "periods": s.periods,
                   "sharpe": s.spread_daily_sharpe}  # fmt: skip
        runs.append((f"factor:{name}", config, metrics))
    # Check every factor before recording any, so a refused rerun records nothing.
    repeated = [n for n, c, _ in runs if registry.latest_for(c) is not None]
    if repeated and not args.correcting:
        raise SystemExit(
            f"already registered: {', '.join(repeated)}; pass --correcting with the reason "
            "they are being measured again"
        )
    for name, config, metrics in runs:
        registry.record_run(name, config, metrics, version, correcting=args.correcting)
    # Published only once every trial is recorded: a refused rerun leaves the old report.
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(result.render(), encoding="utf-8")
    print(f"wrote {args.out} in {time.perf_counter() - t0:.0f}s")


if __name__ == "__main__":
    main()
