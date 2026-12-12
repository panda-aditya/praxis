"""Write the factor research report (``reports/factors.md``) from the local store.

Usage: python jobs/factor_report.py [--db data/praxis.sqlite] [--start 2016-01-01] [--end DATE]

Needs prices (jobs/ingest_prices.py) and fundamentals (jobs/ingest_fundamentals.py).
Every factor evaluated is recorded in the trial registry (``registry/trials.jsonl``).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.backtest.data import load_fundamentals, load_market  # noqa: E402
from praxis.evaluation.trials import Registry  # noqa: E402
from praxis.research.ic import summarise  # noqa: E402
from praxis.research.report import research  # noqa: E402
from praxis.store.facts import FactStore  # noqa: E402
from praxis.store.prices import PriceStore  # noqa: E402
from praxis.store.schema import connect  # noqa: E402
from praxis.universe import CikMap, Universe  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2016, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat, default=date(2025, 12, 31))
    ap.add_argument("--out", type=Path, default=REPO / "reports" / "factors.md")
    args = ap.parse_args()

    t0 = time.perf_counter()
    conn = connect(args.db)
    universe = Universe.load()
    market = load_market(PriceStore(conn), universe, args.start, args.end)
    if not market.symbols():
        raise SystemExit("no prices in the store: run jobs/ingest_prices.py first")
    fundamentals = load_fundamentals(FactStore(conn), CikMap.load())
    result = research(universe, market, fundamentals, args.start, args.end)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(result.render(), encoding="utf-8")
    version = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, check=False
    ).stdout.strip()
    registry = Registry(REPO / "registry" / "trials.jsonl")
    for name, panel in result.scores.items():
        s = summarise(panel, result.forward[1])
        if s is None:
            continue
        registry.record(
            f"factor:{name}",
            {"kind": "factor_ic", "factor": name, "start": str(args.start), "end": str(args.end),
             "transform": "winsorise 1%, rank, FF12-demean, z", "horizon_months": 1},
            {"mean_ic": s.mean_ic, "mean_rank_ic": s.mean_rank_ic, "rank_ic_t": s.rank_ic_t,
             "spread": s.spread, "periods": s.periods},
            code_version=version,
        )  # fmt: skip
    print(f"wrote {args.out} in {time.perf_counter() - t0:.0f}s")


if __name__ == "__main__":
    main()
