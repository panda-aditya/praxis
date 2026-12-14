"""Download each session's opening-auction price, which backtest fills use.

Usage: python jobs/ingest_auctions.py [--db data/praxis.sqlite] [--symbols A B ...]
                                      [--start 2016-01-01] [--end YYYY-MM-DD] [--skip]

Covers every symbol with stored bars unless ``--symbols`` is given; ``--skip`` resumes
each symbol from the day after its latest stored auction price. Reports how many
member-sessions with a bar in ``--start..--end`` have an auction price; the backtest uses
the bar's open for the rest.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis import calendar, config  # noqa: E402
from praxis.ingest.alpaca_bars import AlpacaData, http_fetch  # noqa: E402
from praxis.store.prices import PriceStore  # noqa: E402
from praxis.store.schema import connect  # noqa: E402
from praxis.timeutil import utc_now  # noqa: E402
from praxis.universe import Universe  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    ap.add_argument("--symbols", nargs="*")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2016, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat)
    ap.add_argument("--skip", action="store_true")
    ap.add_argument("--batch", type=int, default=50)
    args = ap.parse_args()

    args.end = args.end or calendar.previous_session(utc_now().date())
    config.load_dotenv(REPO / ".env")
    conn = connect(args.db)
    store = PriceStore(conn)
    symbols = args.symbols or [r[0] for r in conn.execute("SELECT DISTINCT symbol FROM bars")]
    begin = {s: args.start for s in symbols}
    if args.skip:
        for sym, last in conn.execute("SELECT symbol, MAX(session) FROM opening_auctions "
                                      "GROUP BY symbol"):  # fmt: skip
            if sym in begin:
                begin[sym] = max(args.start, date.fromisoformat(last) + timedelta(days=1))
    # Symbols in order of where they resume, so each request's start suits its batch.
    symbols = sorted((s for s in symbols if begin[s] <= args.end), key=lambda s: (begin[s], s))
    source = AlpacaData(http_fetch(config.alpaca_keys()))
    print(f"auctions for {len(symbols)} symbols, up to {args.end}", flush=True)
    written = 0
    for i in range(0, len(symbols), args.batch):
        chunk = symbols[i : i + args.batch]
        got = source.opening_auctions(chunk, min(begin[s] for s in chunk), args.end)
        written += store.write_auctions([a for s in chunk for a in got.get(s, [])], utc_now())
        print(f"  {min(i + args.batch, len(symbols))}/{len(symbols)} symbols, {written:,} days",
              flush=True)  # fmt: skip

    universe = Universe.load()
    have = total = 0
    for sp in universe.spells():
        lo = max(sp.start, args.start).isoformat()
        hi = min(sp.end or date.max, args.end + timedelta(days=1)).isoformat()
        row = conn.execute(
            "SELECT COUNT(*), COUNT(a.price) FROM bars b LEFT JOIN opening_auctions a "
            "ON a.symbol = b.symbol AND a.session = b.session "
            "WHERE b.symbol = ? AND b.session >= ? AND b.session < ?",
            (sp.ticker, lo, hi),
        ).fetchone()
        total += row[0]
        have += row[1]
    share = have / total if total else 0.0
    print(f"wrote {written:,} auction days; {have:,} of {total:,} member-sessions with a bar "
          f"have an auction price ({share:.2%})")  # fmt: skip


if __name__ == "__main__":
    main()
