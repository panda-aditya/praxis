"""Write the filing-text research report (``reports/text.md``) from the local stores.

Usage: python jobs/text_report.py [--db data/praxis.sqlite] [--text-db data/text.sqlite]
                                  [--start 2017-01-01] [--end 2025-12-31]
                                  [--correcting "why the text signals are being measured again"]

Needs prices, fundamentals (for sectors) and scored filings (jobs/score_filings.py). Each
signal is measured exactly as the factors are (``jobs/factor_report.py``): scored at each
month end from what was known at that close, winsorised, ranked, sector-demeaned, and
compared with the next months' total returns. Every signal is recorded in the trial
registry.

All features are loaded once. That is point in time because a filing's features use only
that filing and earlier ones of the same company, all available before it, and each month
end reads only filings whose ``available_at`` is at or before its close.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, date, datetime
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
from praxis.text.finbert import MODEL, REVISION  # noqa: E402
from praxis.text.signals import SIGNALS, TextHistory, text_factors  # noqa: E402
from praxis.text.store import TextStore  # noqa: E402
from praxis.universe import CikMap, Universe  # noqa: E402

EVERYTHING = datetime(2100, 1, 1, tzinfo=UTC)

NOTE = (
    "Signals come from each company's newest filing available at the month end that defines "
    "them: MD&A tone and its change within 200 days, Risk Factors change within 400 days. "
    "risk_factor_stability is minus the change, so a stable filing scores higher. Tone is "
    f"{MODEL} at {REVISION[:7]} (CC BY-NC-SA 4.0), averaged over the MD&A's sentences."
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    ap.add_argument("--text-db", type=Path, default=REPO / "data" / "text.sqlite")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2017, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat, default=date(2025, 12, 31))
    ap.add_argument("--out", type=Path, default=REPO / "reports" / "text.md")
    ap.add_argument(
        "--correcting",
        help="the reason for measuring already-registered signals again; each is then "
        "recorded as a correction of its trial",
    )
    args = ap.parse_args()

    t0 = time.perf_counter()
    store = TextStore.open(args.text_db)
    history = TextHistory({c: store.features(c, EVERYTHING, MODEL, REVISION) for c in store.ciks()})
    conn = connect(args.db)
    universe = Universe.load()
    market = load_market(PriceStore(conn), universe, args.start, args.end)
    if not market.symbols():
        raise SystemExit("no prices in the store: run jobs/ingest_prices.py first")
    fundamentals = load_fundamentals(FactStore(conn), CikMap.load())
    factors = text_factors(history, CikMap.load())
    result = research(universe, market, fundamentals, args.start, args.end, factors=factors)
    version = code_version(REPO)
    registry = Registry(REPO / "registry" / "trials.jsonl")
    runs = []
    for name, panel in result.scores.items():
        s = summarise(panel, result.forward[1])
        if s is None:
            continue
        sig = SIGNALS[name]
        config = {"kind": "text_ic", "signal": name, "feature": sig.feature, "sign": sig.sign,
                  "max_age_days": sig.max_age.days, "model": MODEL, "revision": REVISION,
                  "start": str(args.start), "end": str(args.end), "horizon_months": 1,
                  "transform": "winsorise 1%, rank, FF12-demean, z"}  # fmt: skip
        metrics = {"mean_ic": s.mean_ic, "mean_rank_ic": s.mean_rank_ic,
                   "rank_ic_t": s.rank_ic_t, "spread": s.spread, "periods": s.periods,
                   "sharpe": s.spread_daily_sharpe}  # fmt: skip
        runs.append((f"text:{name}", config, metrics))
    # Check every signal before recording any, so a refused rerun records nothing.
    repeated = [n for n, c, _ in runs if registry.latest_for(c) is not None]
    if repeated and not args.correcting:
        raise SystemExit(
            f"already registered: {', '.join(repeated)}; pass --correcting with the reason "
            "they are being measured again"
        )
    for name, config, metrics in runs:
        registry.record_run(name, config, metrics, version, correcting=args.correcting)
    text = result.render().replace("# Factor research", "# Filing-text research", 1)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text + "\n" + NOTE + "\n", encoding="utf-8")
    print(f"wrote {args.out} in {time.perf_counter() - t0:.0f}s")


if __name__ == "__main__":
    main()
