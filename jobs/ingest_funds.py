"""Load fund assets into the store, from the saved fund files and from EDGAR.

Usage: python jobs/ingest_funds.py [--root data/fund_files] [--db data/praxis.sqlite]

Every saved copy is read, oldest first, so a figure that changed between two copies keeps
both versions, each with the time it was seen. Run ``jobs/record_funds.py`` first. N-PORT
filings are the only history for Direxion's funds; for ProShares' they check the daily files.
"""

from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.config import sec_user_agent  # noqa: E402
from praxis.funds import direxion, leverage, nport, snapshots  # noqa: E402
from praxis.funds.edgar import http_fetch  # noqa: E402
from praxis.store.funds import FundStore  # noqa: E402
from praxis.store.schema import connect  # noqa: E402
from praxis.timeutil import utc_now  # noqa: E402


def wanted(t: leverage.Terms) -> bool:
    """Every Direxion fund, and the ProShares funds with short holdings lists. The bull
    funds on wider indexes list every stock, in filings of up to 19 MB, for a check only."""
    short_list = t.leverage < 0 or t.index in ("Nasdaq-100", "Dow Jones Industrial Average")
    return t.issuer == direxion.SOURCE or short_list


def main() -> None:
    ap = argparse.ArgumentParser(description="Load fund assets into the store.")
    ap.add_argument("--root", type=Path, default=REPO / "data" / "fund_files")
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    args = ap.parse_args()
    conn = connect(args.db)
    store = FundStore(conn)

    problems: list[str] = []
    copies = snapshots.replay(args.root)
    if not copies.versions:
        raise SystemExit("no saved fund files: run jobs/record_funds.py first")
    added = store.replace_days(copies.versions)
    print(f"fund files: {copies.copies} fetches, {len(copies.versions)} versions, {added} new")
    problems += copies.problems

    fetch = http_fetch(sec_user_agent())
    funds = sorted({(t.ticker, t.series_id) for t in leverage.table() if wanted(t)})
    known = store.accessions()
    with ThreadPoolExecutor(8) as pool:
        parts = pool.map(lambda f: nport.fund_reports(fetch, f[0], f[1], known), funds)
        for (ticker, _), (reports, failed) in zip(funds, parts, strict=True):
            added = store.write_reports(reports, utc_now())
            print(f"{ticker}: {added} new filings", flush=True)
            problems += failed
    conn.close()
    for p in problems:
        print("PROBLEM", p)
    if problems:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
