"""Download the development period's prices: minute bars, auctions, daily bars and actions.

Usage: python jobs/ingest_market.py [--db data/praxis.sqlite] [--root data/minutes]

Everything stops at 29 December 2023; the holdout lock refuses anything later. A year of
minute bars already on disk isn't downloaded again, so an interrupted run can be repeated.
"""

from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from praxis import market
from praxis.config import alpaca_keys
from praxis.ingest.alpaca_bars import AlpacaData, http_fetch
from praxis.market import closing
from praxis.market.actions import corrected, fixes
from praxis.market.minutes import MinuteStore, parse
from praxis.store.prices import PriceStore
from praxis.store.schema import connect
from praxis.timeutil import utc_now


def main() -> None:
    ap = argparse.ArgumentParser(description="Download the development period's prices.")
    ap.add_argument("--db", type=Path, default=Path("data/praxis.sqlite"))
    ap.add_argument("--root", type=Path, default=Path("data/minutes"))
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()
    first, last = market.DEVELOPMENT
    fetch = http_fetch(alpaca_keys())

    conn = connect(args.db)
    prices, closes = PriceStore(conn), closing.ClosingStore(conn)
    data = AlpacaData(fetch)
    symbols = [*market.MINUTE_SYMBOLS, *market.DIREXION]
    now = utc_now()
    bars = [b for rows in data.daily_bars(symbols, first, last).values() for b in rows]
    print(f"{prices.write_bars(bars, now)} daily bars, {prices.last_revised} revised")
    actions = corrected(data.corporate_actions(symbols, first, last), fixes(), symbols)
    print(f"{prices.reconcile_actions(symbols, first, last, actions, now)} splits and dividends")
    opens = data.opening_auctions(market.MINUTE_SYMBOLS, first, last)
    print(f"{prices.write_auctions([a for r in opens.values() for a in r], now)} opening auctions")
    got = closing.fetch(data, market.MINUTE_SYMBOLS, first, last)
    print(f"{len(got)} closing auctions, {closes.write(got, now)} new")
    if data.skipped:
        print(f"{len(data.skipped)} vendor rows skipped, such as {data.skipped[0]}")

    store = MinuteStore(args.root)
    years = range(first.year, last.year + 1)
    todo = [(s, y) for s in market.MINUTE_SYMBOLS for y in years if not store.path(s, y).exists()]

    def one(job: tuple[str, int]) -> str:
        symbol, year = job
        span = (max(first, date(year, 1, 1)), min(last, date(year, 12, 31)))
        minutes = parse(AlpacaData(fetch).minute_rows(symbol, *span))
        store.write(symbol, year, minutes)
        return f"{symbol} {year}: {len(minutes)} minutes"

    with ThreadPoolExecutor(args.workers) as pool:
        for line in pool.map(one, todo):
            print(line, flush=True)


if __name__ == "__main__":
    main()
