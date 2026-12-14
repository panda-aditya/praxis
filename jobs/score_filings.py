"""Fetch the MD&A and Risk Factors of every S&P 500 member's 10-Ks and 10-Qs, score the
MD&A with FinBERT, and report coverage.

Usage:
  python jobs/score_filings.py [--db data/text.sqlite] [--start 2016-01-01] [--end 2025-12-31]
  python jobs/score_filings.py --fetch-only            # download and extract, no scoring
  python jobs/score_filings.py --score-only --limit 50 # score 50 stored filings
  python jobs/score_filings.py --report-only

Both stages skip what the store already has, so an interrupted run restarts where it
stopped. Scoring needs the optional text dependencies (uv sync --group text) and downloads
the pinned FinBERT weights from Hugging Face on first use. Set SEC_USER_AGENT to
"<name> <contact email>" (environment or .env) for a full run.

Fetching starts a year before the research period so that the first filings in it have a
previous filing to compare with.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.config import sec_user_agent  # noqa: E402
from praxis.ingest.sec_facts import SecData, SecError, http_fetch  # noqa: E402
from praxis.text.pipeline import fetch_company, score_pending  # noqa: E402
from praxis.text.store import TextStore  # noqa: E402
from praxis.universe import CikMap  # noqa: E402


def report(store: TextStore) -> None:
    rows = store.conn.execute(
        """SELECT t.form, COUNT(*), SUM(t.mdna IS NOT NULL), SUM(t.risk_factors IS NOT NULL),
                  SUM(s.accn IS NOT NULL)
           FROM filing_text t
           LEFT JOIN (SELECT DISTINCT accn FROM section_scores WHERE section = 'mdna') s
             ON s.accn = t.accn
           GROUP BY t.form ORDER BY t.form"""
    ).fetchall()
    print(f"{len(store.ciks())} companies")
    for form, n, mdna, risk, scored in rows:
        print(
            f"  {form}: {n} filings, MD&A {mdna} ({mdna / n:.0%}), "
            f"Risk Factors {risk} ({risk / n:.0%}), MD&A scored {scored}"
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=REPO / "data" / "text.sqlite")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2016, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat, default=date(2025, 12, 31))
    ap.add_argument("--ciks", nargs="*", help="only these CIKs")
    ap.add_argument("--fetch-only", action="store_true")
    ap.add_argument("--score-only", action="store_true")
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--limit", type=int, help="score at most this many filings")
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--threads", type=int)
    ap.add_argument(
        "--device",
        default="cuda",
        help="cuda (the default; scoring every filing on a CPU takes days) or cpu",
    )
    args = ap.parse_args()

    args.db.parent.mkdir(parents=True, exist_ok=True)
    store = TextStore.open(args.db)
    if args.report_only:
        report(store)
        return

    if not args.score_only:
        ciks = args.ciks or sorted(CikMap.load().ciks(args.start, args.end))
        source = SecData(http_fetch(sec_user_agent()))
        t0 = time.perf_counter()
        for i, cik in enumerate(ciks, 1):
            try:
                c = fetch_company(source, store, cik, args.start, args.end)
            except SecError as e:
                print(f"{cik}: {e}", flush=True)
                continue
            if c["fetched"] or i % 50 == 0:
                print(
                    f"[{i}/{len(ciks)}] {cik}: {c['fetched']} fetched, {c['cached']} cached, "
                    f"{time.perf_counter() - t0:.0f}s",
                    flush=True,
                )

    if not args.fetch_only:
        import torch

        from praxis.text.finbert import FinBert

        if args.device.startswith("cuda") and not torch.cuda.is_available():
            raise SystemExit(
                "no CUDA GPU: install the GPU build of torch (uv sync --group text, on "
                "Windows) or pass --device cpu"
            )
        scorer = FinBert(device=args.device, batch_size=args.batch, threads=args.threads)
        t0 = time.perf_counter()

        def progress(i: int, n: int) -> None:
            if i % 25 == 0 or i == n:
                per = (time.perf_counter() - t0) / i
                print(f"scored {i}/{n}, {per:.1f}s a filing, {per * (n - i) / 3600:.1f}h left")

        score_pending(store, scorer, limit=args.limit, progress=progress)

    report(store)


if __name__ == "__main__":
    main()
