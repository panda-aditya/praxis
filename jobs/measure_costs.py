"""Sample quotes just after 15:31 New York time and turn them into trading costs.

Usage: python jobs/measure_costs.py [--db data/praxis.sqlite] [--out reports/costs.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from praxis import market
from praxis.config import alpaca_keys
from praxis.ingest.alpaca_bars import AlpacaData, http_fetch
from praxis.market import costs
from praxis.store.schema import connect
from praxis.timeutil import utc_now


def main() -> None:
    ap = argparse.ArgumentParser(description="Measure spreads on sampled days.")
    ap.add_argument("--db", type=Path, default=Path("data/praxis.sqlite"))
    ap.add_argument("--out", type=Path, default=Path("reports/costs.json"))
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()
    conn = connect(args.db)
    data = AlpacaData(http_fetch(alpaca_keys()))
    have = set(conn.execute("SELECT symbol, session FROM spread_samples"))
    days = costs.sample_sessions(*market.DEVELOPMENT)
    todo = [(s, d) for d in days for s in market.TRADED if (s, d.isoformat()) not in have]

    def one(job: tuple[str, date]) -> costs.SpreadSample | None:
        symbol, day = job
        start = costs.entry_time(day)
        return costs.measure(symbol, day, data.quote_rows(symbol, start, start + costs.WINDOW))

    with ThreadPoolExecutor(args.workers) as pool:
        got = list(pool.map(one, todo))
    costs.write(conn, [s for s in got if s is not None], utc_now())
    empty = [f"{s} {d}" for (s, d), g in zip(todo, got, strict=True) if g is None]
    print(f"{len(todo)} samples asked for, {len(empty)} without a quote {empty[:5]}")

    table = costs.yearly_spreads(conn)
    report = {
        "rule": f"mean sampled spread for the ETF and year + {costs.EXTRA_BP:g} bp",
        "sampled": f"every {costs.EVERY}th session, first {costs.WINDOW.seconds} seconds "
        "from 29 minutes before the close",
        "round_trip_bp": {
            s: {str(y): round(costs.round_trip_bp(bp), 3) for y, (bp, _) in table[s].items()}
            for s in market.TRADED
        },
        "samples": {s: sum(n for _, n in table[s].values()) for s in market.TRADED},
    }
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(report["round_trip_bp"], indent=1))


if __name__ == "__main__":
    main()
