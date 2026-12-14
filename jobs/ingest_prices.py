"""Download raw daily bars and corporate actions for every S&P 500 member, then report
coverage.

Usage:
  python jobs/ingest_prices.py [--db data/praxis.sqlite] [--start 2015-01-01] [--end DATE]
  python jobs/ingest_prices.py --report-only

Needs APCA_API_KEY_ID and APCA_API_SECRET_KEY (environment or .env). Paper-trading keys
work for market data. Re-running is safe: rows are keyed by symbol and session.

After the membership data's anchor date the membership is carried forward, as the live
job does (for at most 35 days; past that the membership data must be rebuilt), and a run
that finds no tickers fails. ``--min-history-start`` fetches from that date any ticker
whose stored history starts after it or is missing, so a partial first download is
completed by the next run instead of being left short.

Each point-in-time ticker is requested under its own name, as it traded on each date. If
the source has nothing for it, the job retries with the ticker the stock was later renamed
to, read as the security that held that ticker on the rename date (so through its earlier
tickers), and keeps only the sessions before that rename, stored under the point-in-time
ticker. Corporate actions are filed under the ticker at the time, so they always come
from the point-in-time ticker itself, with the audited corrections in
``praxis/data/action_corrections.csv`` applied. Spin-offs that could not be valued are listed.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis import calendar  # noqa: E402
from praxis.config import MissingSettingError, alpaca_keys  # noqa: E402
from praxis.ingest import corrections  # noqa: E402
from praxis.ingest.alpaca_bars import AlpacaData, http_fetch  # noqa: E402
from praxis.store.coverage import price_coverage  # noqa: E402
from praxis.store.prices import Bar, CorporateAction, PriceStore, bar_problem  # noqa: E402
from praxis.store.schema import connect  # noqa: E402
from praxis.timeutil import utc_now  # noqa: E402
from praxis.universe import Universe  # noqa: E402


def tickers_between(universe: Universe, start: date, end: date) -> list[str]:
    seen: set[str] = set()
    for s in calendar.sessions(max(start, date(2010, 1, 4)), min(end, universe.anchor_date)):
        seen |= universe.members(s)
    return sorted(seen)


def rename_after(universe: Universe, ticker: str, since: date) -> tuple[date, str] | None:
    """The first rename of ``ticker`` on or after ``since``: (date, new ticker)."""
    for e in universe.events:
        if e.action == "rename" and e.ticker == ticker and e.date >= since:
            return e.date, e.new_ticker
    return None


def ingest(
    source: AlpacaData,
    store: PriceStore,
    universe: Universe,
    tickers: Sequence[str],
    start: date,
    end: date,
    batch: int = 50,
) -> dict[str, int]:
    stats = {"bars": 0, "actions": 0, "rejected": 0, "fallback": 0, "empty": 0, "revised": 0}
    now = utc_now()
    fixes = corrections.load()

    def keep(bars: list[Bar]) -> list[Bar]:
        good = [b for b in bars if bar_problem(b) is None]
        for b in bars:
            if bar_problem(b) is not None:
                print(f"  rejected {b.symbol} {b.session}: {bar_problem(b)}")
        stats["rejected"] += len(bars) - len(good)
        return good

    for i in range(0, len(tickers), batch):
        chunk = list(tickers[i : i + batch])
        got = source.daily_bars(chunk, start, end)
        acts = source.corporate_actions(chunk, start, end)
        for t in chunk:
            bars = keep(got.get(t, []))
            if not bars:
                renamed = rename_after(universe, t, start)
                if renamed is not None:
                    cut, later = renamed
                    alt = source.daily_bars([later], start, cut - timedelta(days=1), mapped_on=cut)
                    bars = keep(
                        [
                            replace(b, symbol=t, source=f"{b.source}:{later}")
                            for b in alt.get(later, [])
                            if b.session < cut  # never trust the source to honour `end`
                        ]
                    )
                    # No actions are taken from the later ticker: actions are filed under
                    # the ticker at the time, so the old ticker's own are already in `acts`.
                    if bars:
                        stats["fallback"] += 1
            if not bars:
                stats["empty"] += 1
            stats["bars"] += store.write_bars(bars, now)
            stats["revised"] += store.last_revised
        acts = corrections.apply(acts, fixes, source, chunk, start, end)
        # The chunk's actions in range are replaced as a whole, after the fetch succeeded.
        stats["actions"] += store.reconcile_actions(chunk, start, end, _dedupe(acts), now)
        print(f"  {min(i + batch, len(tickers))}/{len(tickers)} tickers", flush=True)
    return stats


def _dedupe(actions: list[CorporateAction]) -> list[CorporateAction]:
    return list({a.id: a for a in actions}.values())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2015, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat, default=None)
    ap.add_argument("--feed", default="sip")
    ap.add_argument("--symbols", nargs="*", default=None)
    ap.add_argument(
        "--skip", type=int, default=0, help="resume: skip this many tickers already ingested"
    )
    ap.add_argument(
        "--min-history-start",
        type=date.fromisoformat,
        default=None,
        help="also fetch from this date every ticker whose stored bars start after it",
    )
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--report-start", type=date.fromisoformat, default=date(2016, 1, 1))
    args = ap.parse_args()

    today = utc_now().date()
    end = args.end or calendar.previous_session(today)
    universe = Universe.load().carried_forward(end)
    args.db.parent.mkdir(parents=True, exist_ok=True)
    store = PriceStore(connect(args.db))

    if not args.report_only:
        tickers = (args.symbols or tickers_between(universe, args.start, end))[args.skip :]
        if not tickers:
            raise SystemExit(f"no tickers to ingest for {args.start}..{end}")
        short: list[str] = []
        if args.min_history_start is not None and args.min_history_start < args.start:
            first = store.first_sessions()
            short = [t for t in tickers if first.get(t, date.max) > args.min_history_start]
        print(f"ingesting {len(tickers)} tickers, {args.start}..{end}, feed {args.feed}")
        try:
            keys = alpaca_keys()
        except MissingSettingError as e:
            raise SystemExit(str(e)) from None
        source = AlpacaData(http_fetch(keys), feed=args.feed)
        if short:
            print(f"  {len(short)} tickers have no history from {args.min_history_start}: "
                  "fetching it")  # fmt: skip
            ingest(source, store, universe, short, args.min_history_start, end)
        stats = ingest(source, store, universe, tickers, args.start, end)
        print(
            f"wrote {stats['bars']:,} bars and {stats['actions']:,} corporate actions; "
            f"{stats['fallback']} tickers filled from a later ticker, {stats['empty']} with "
            f"no bars, {stats['rejected']} bars rejected, {len(source.skipped)} skipped; "
            f"{stats['revised']} stored bars revised by the source (earlier versions kept)"
        )
        for line in source.skipped:
            if line.startswith("spin-off"):
                print(f"  not recorded: {line}")

    print(price_coverage(universe, store, args.report_start, end).render())


if __name__ == "__main__":
    main()
