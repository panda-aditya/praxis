"""Check the stored prices and write ``reports/prices.md`` and ``.json``.

Usage: python jobs/check_prices.py [--db data/praxis.sqlite] [--root data/minutes] [--offline]

1. Coverage: every session of 2016-2023 has minute bars, with the missing minutes counted.
2. Closes: the closing auction agrees with the last minute traded before it, and with a
   second source (Yahoo Finance), asked for dates up to 29 December 2023 only.
3. Dividends: the stored list, fixes included, agrees with the second source.

Only counts, dates and gaps in basis points are written, never the vendors' prices.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from praxis import calendar, holdout, market
from praxis.flow.facts import ENTRY_DELAY
from praxis.market.closing import ClosingStore, log_gap
from praxis.market.minutes import MinuteStore, signal_time
from praxis.store.prices import PriceStore
from praxis.store.schema import connect

CLOSE_TOLERANCE_BP = 5.0  # against the second source, whose prices are rounded to a cent
SPLITS_SINCE = {"SOXX": 9.0}  # the second source restates for splits after 2023

# Payments this data has and the second source lacks, each confirmed elsewhere.
CONFIRMED = {
    ("QQQ", "2020-09-21"): "$0.38824, listed by Dividendvision with the same date and amount",
    ("MDY", "2021-06-18"): "$1.28462, listed by StockAnalysis with the same date and amount",
}


def second_source(symbol: str) -> tuple[dict[date, float], dict[date, float]]:
    """Closes and dividends by date, both restated for every split since."""
    first, last = market.DEVELOPMENT
    begin = datetime.combine(first, datetime.min.time(), UTC)
    end = datetime.combine(last + timedelta(days=1), datetime.min.time(), UTC)
    holdout.check(last)
    query = urllib.parse.urlencode({"period1": int(begin.timestamp()),
                                    "period2": int(end.timestamp()),
                                    "interval": "1d", "events": "div"})  # fmt: skip
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?{query}"
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        result: dict[str, Any] = json.load(response)["chart"]["result"][0]

    def day(t: int) -> date:
        found = datetime.fromtimestamp(t, calendar.NEW_YORK).date()
        holdout.check(found, symbol)
        return found

    closes = {
        day(t): float(c)
        for t, c in zip(result["timestamp"], result["indicators"]["quote"][0]["close"], strict=True)
        if c is not None
    }
    paid = result.get("events", {}).get("dividends", {}).values()
    return closes, {day(x["date"]): float(x["amount"]) for x in paid}


def main() -> None:
    ap = argparse.ArgumentParser(description="Check the stored prices.")
    ap.add_argument("--db", type=Path, default=Path("data/praxis.sqlite"))
    ap.add_argument("--root", type=Path, default=Path("data/minutes"))
    ap.add_argument("--out", type=Path, default=Path("reports"))
    ap.add_argument("--offline", action="store_true", help="skip the second source")
    args = ap.parse_args()
    conn = connect(args.db)
    minutes, closing, prices = MinuteStore(args.root), ClosingStore(conn), PriceStore(conn)
    days = calendar.sessions(*market.DEVELOPMENT)
    now = datetime.now(UTC)
    failures: list[str] = []
    table: dict[str, Any] = {}

    for symbol in market.MINUTE_SYMBOLS:
        auctions = closing.all(symbol)
        missing = signal_gap = scheduled = late_entry = 0
        worst: tuple[int, str] = (0, "")
        gaps: list[float] = []
        far: list[str] = []
        for d in days:
            bars = minutes.session(symbol, d, now)
            opens, closes = calendar.session_open(d), calendar.session_close(d)
            length = int((closes - opens) / timedelta(minutes=1))
            scheduled += length
            absent = length - len(bars)
            missing += absent
            worst = max(worst, (absent, d.isoformat()))
            at = signal_time(d)
            if not len(minutes.session(symbol, d, at, first=at - timedelta(minutes=5), before=at)):
                signal_gap += 1
            enter = at + ENTRY_DELAY
            if not len(minutes.session(symbol, d, now, first=enter, before=enter + ENTRY_DELAY)):
                late_entry += 1
            if not len(bars):
                failures.append(f"{symbol} {d}: no minute bars")
            elif d in auctions:
                gap = log_gap(auctions[d].price, float(bars.close[-1]))
                gaps.append(gap)
                if gap > 50:
                    far.append(f"{d} {gap:.0f} bp")
        no_auction = [d.isoformat() for d in days if d not in auctions]
        late = [d.isoformat() for d, a in auctions.items()
                if a.available_at > calendar.session_close(d) + timedelta(minutes=10)]  # fmt: skip
        row: dict[str, Any] = {
            "sessions": len(days),
            "missing_minutes": missing,
            "missing_share": round(missing / scheduled, 5),
            "worst_day": f"{worst[1]} ({worst[0]} missing)",
            "no_trade_in_5_minutes_before_signal": signal_gap,
            "no_trade_in_the_entry_minute": late_entry,
            "no_listing_auction": no_auction,
            "auction_reported_late": late,
            "auction_vs_last_minute_bp": {
                "median": round(statistics.median(gaps), 2),
                "p99": round(sorted(gaps)[int(len(gaps) * 0.99)], 2),
                "over_50": far,
            },
        }
        if len(no_auction) > 10:
            failures.append(f"{symbol}: {len(no_auction)} sessions without a closing auction")
        if not args.offline:
            other, other_paid = second_source(symbol)
            k = SPLITS_SINCE.get(symbol, 1.0)
            off = {d: log_gap(a.price / k, other[d]) for d, a in auctions.items() if d in other}
            bad = {d: g for d, g in off.items() if g > CLOSE_TOLERANCE_BP}
            # In 2016 the second source often gives the last trade on any exchange, which is
            # the vendor's daily close, in place of the auction.
            tape = {b.session: b.close for b in prices.bars(symbol, days[0], days[-1], now)}
            odd = {d: g for d, g in bad.items() if log_gap(tape[d] / k, other[d]) > 1.0}
            row["second_source"] = {
                "compared": len(off),
                "median_gap_bp": round(statistics.median(off.values()), 3),
                "over_tolerance": len(bad),
                "not_explained_by_last_trade": sorted(d.isoformat() for d in odd),
                "largest": [f"{d} {g:.1f} bp" for d, g in
                            sorted(bad.items(), key=lambda x: -x[1])[:5]],
            }  # fmt: skip
            if len(off) < len(auctions) or len(odd) > 0.002 * len(off):
                failures.append(f"{symbol}: {len(odd)} of {len(off)} closes disagree")
            ours: dict[date, float] = {}
            for a in prices.actions(symbol, now):
                if a.cash is not None:
                    ours[a.ex_date] = ours.get(a.ex_date, 0.0) + a.cash / k
            only_other = sorted(d.isoformat() for d in other_paid.keys() - ours.keys())
            only_here = sorted(d.isoformat() for d in ours.keys() - other_paid.keys())
            differ = sorted(d.isoformat() for d in ours.keys() & other_paid.keys()
                            if abs(ours[d] - other_paid[d]) > 0.005)  # fmt: skip
            row["dividends"] = {
                "stored": len(ours),
                "missing_here": only_other,
                "amount_differs": differ,
                "missing_there": only_here,
            }
            extra = [d for d in only_here if (symbol, d) not in CONFIRMED]
            if only_other or differ or extra:
                failures.append(f"{symbol}: dividends disagree {only_other} {differ} {extra}")
        table[symbol] = row

    report = {"period": [d.isoformat() for d in market.DEVELOPMENT], "failures": failures,
              "symbols": table}  # fmt: skip
    text = json.dumps(report, indent=2) + "\n"
    (args.out / "prices.json").write_text(text, encoding="utf-8", newline="\n")
    (args.out / "prices.md").write_text(markdown(report), encoding="utf-8", newline="\n")
    print(f"{len(table)} ETFs, {len(failures)} failures")
    for f in failures:
        print("  " + f)
    if failures:
        raise SystemExit(1)


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Price checks",
        "",
        f"Sessions from {report['period'][0]} to {report['period'][1]}. "
        "Later prices are locked. Written by `jobs/check_prices.py`.",
        "",
        "| ETF | Missing minutes | No trade in the 5 minutes before the signal | "
        "No listing auction | Auction vs last minute, median bp | Closes off by over "
        f"{CLOSE_TOLERANCE_BP:g} bp from a second source |",
        "|---|---|---|---|---|---|",
    ]
    for s, r in report["symbols"].items():
        other = r.get("second_source")
        off = "not checked"
        if other:
            odd = len(other["not_explained_by_last_trade"])
            off = f"{other['over_tolerance']} of {other['compared']} ({odd} unexplained)"
        lines.append(
            f"| {s} | {r['missing_minutes']:,} ({r['missing_share']:.2%}) | "
            f"{r['no_trade_in_5_minutes_before_signal']} | {len(r['no_listing_auction'])} | "
            f"{r['auction_vs_last_minute_bp']['median']} | {off} |"
        )
    lines += [
        "",
        "- A missing minute is one without a trade. It is never filled in.",
        "- A session without a listing auction has no official close here, so no trade can exit "
        "in it. NYSE Arca's closing auction failed on 20 March 2017.",
        "- On 12 August 2019 the consolidated tape broke, and some auctions were reported after "
        "20:00 New York time. They count as known only from then.",
        "- Almost every close that differs from the second source is in 2016, where that source "
        "gives the last trade on any exchange and this data gives the closing auction. "
        "Unexplained means it matches neither.",
        "- Dividends the vendor missed or repeated are corrected in "
        "`praxis/market/dividend_fixes.csv`.",
        "",
        f"Failures: {len(report['failures'])}." + "".join(f"\n- {f}" for f in report["failures"]),
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
