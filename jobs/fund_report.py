"""Summarise the fund data and run its checks: ``reports/fund_data.json`` and ``.md``.

Usage: python jobs/fund_report.py [--root data/fund_files] [--db data/praxis.sqlite]

Exits with an error if a check fails:

1. every fund file was fetched on the latest day and could be read;
2. every ProShares fund has every session up to the latest one that should be out, assets
   equal NAV times shares within 1%, and the store holds what the latest file says;
3. TQQQ's assets on 21 December 2026 are the $35.5 billion ProShares showed that day;
4. ProShares' daily files match the net assets in the funds' quarterly SEC filings, for the
   funds whose filings are loaded. A filing counts shares created or redeemed on its date a
   session later than the daily file does, so it is compared with that day's NAV times the
   shares of the session before;
5. every Direxion quarter from October 2019 to the latest one due is present;
6. every fund's prospectuses agree with the leverage table, and a filing states the date of
   every change in it (``check_leverage.py``'s output).

Assets only: no return is calculated, so nothing here opens the holdout.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis import calendar  # noqa: E402
from praxis.funds import direxion, leverage, proshares, snapshots  # noqa: E402
from praxis.funds.fund_day import missing_sessions  # noqa: E402
from praxis.store.schema import connect  # noqa: E402
from praxis.timeutil import from_iso, to_iso  # noqa: E402

ASSETS_TOLERANCE = 0.01
FILING_TOLERANCE = 0.002
MATERIAL = 0.01  # a change in shares large enough to tell the two ways of counting apart
KNOWN_DAY, KNOWN_ASSETS = date(2026, 12, 21), 35.5e9
FIRST_QUARTER = date(2019, 10, 31)
FILING_DUE = 70  # days after a quarter's end; the filings so far took 56 to 63
FLOW_YEARS = range(2016, 2026)  # the last session of each, then the latest session
SHOWN = ("2016-12-30", "2019-12-31", "2023-12-29")  # in the page, with the latest
TRADED = ("QQQ", "SPY", "DIA", "IWM", "MDY")


def main() -> None:
    ap = argparse.ArgumentParser(description="Summarise and check the fund data.")
    ap.add_argument("--root", type=Path, default=REPO / "data" / "fund_files")
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    ap.add_argument("--evidence", type=Path, default=REPO / "reports" / "leverage_evidence.json")
    ap.add_argument("--out", type=Path, default=REPO / "reports")
    args = ap.parse_args()
    conn = connect(args.db)
    failures: list[str] = []

    log = snapshots.read_log(args.root)
    as_of = max(from_iso(c.fetched_at) for c in log)
    failures += snapshots.replay(args.root).problems
    for source, ticker in snapshots.every_file():
        copy = snapshots.latest(log, source, ticker)
        if copy is None or from_iso(copy.fetched_at) < as_of - timedelta(hours=1):
            failures.append(f"{ticker}: not fetched with the latest copies")
    # The newest close that must be in the files: its next session had opened by the fetch.
    due = calendar.session_on_or_before(as_of.date())
    while calendar.session_open(calendar.next_session(due)) > as_of:
        due = calendar.previous_session(due)

    funds: dict[str, dict[str, Any]] = {}
    booking: list[tuple[float, float]] = []  # errors with the earlier and same-day shares
    for ticker in leverage.tickers(proshares.SOURCE):
        # NAV and shares are restated by splits, so take both from one file: the latest.
        copy = snapshots.latest(log, proshares.SOURCE, ticker, full=True)
        assert copy is not None
        body = snapshots.body_of(args.root, copy)
        days = {
            d.session: (d.nav, d.shares, d.assets) for d in proshares.parse_history(ticker, body)
        }
        stored = newest_assets(conn, ticker)
        if stored != {s: a for s, (_, _, a) in days.items()}:
            failures.append(f"{ticker}: the store differs from the latest file")
        first, last = min(days), max(days)
        missing = missing_sessions(list(days), proshares.SINCE, max(last, due))
        worst = max(abs(n * s - a) / a for n, s, a in days.values())
        filings = conn.execute(
            "SELECT report_date, net_assets FROM fund_reports WHERE ticker = ? ORDER BY 1",
            (ticker,),
        ).fetchall()
        gaps: list[tuple[float, str]] = []
        for report_date, net in filings:
            close = calendar.session_on_or_before(date.fromisoformat(report_date))
            before = calendar.previous_session(close)
            nav, shares, _ = days[close]
            gap = abs(nav * days[before][1] / net - 1)
            gaps.append((gap, report_date))
            if abs(shares / days[before][1] - 1) > MATERIAL:
                booking.append((gap, abs(nav * shares / net - 1)))
        worst_filing = max(gaps) if gaps else None
        funds[ticker] = {
            "first": first.isoformat(),
            "last": last.isoformat(),
            "sessions": len(days),
            "missing": sum(len(run) for run in missing),
            "worst_assets_error": round(worst, 6),
            "filings": len(filings),
            "worst_filing_error": round(worst_filing[0], 6) if worst_filing else None,
            "worst_filing_date": worst_filing[1] if worst_filing else None,
        }
        if missing:
            failures.append(f"{ticker}: {len(missing)} runs of missing sessions")
        if worst > ASSETS_TOLERANCE:
            failures.append(f"{ticker}: assets are {worst:.2%} from NAV times shares")
        if worst_filing and worst_filing[0] > FILING_TOLERANCE:
            failures.append(f"{ticker}: {worst_filing[0]:.2%} from the {worst_filing[1]} filing")

    found = newest_assets(conn, "TQQQ").get(KNOWN_DAY)
    if found is None or abs(found / KNOWN_ASSETS - 1) > 0.005:
        failures.append(f"TQQQ: assets on {KNOWN_DAY} are {found}, not {KNOWN_ASSETS:.3g}")

    held = {t: newest_assets(conn, t) for t in leverage.tickers(proshares.SOURCE)}
    newest = min(max(days) for days in held.values())
    ends = [calendar.session_on_or_before(date(y, 12, 31)) for y in FLOW_YEARS]
    pro = frozenset({proshares.SOURCE})

    def forced(ticker: str, multiple: int, day: date) -> float:
        """Millions of dollars a fund must trade when its index moves 1%."""
        return float(held[ticker][day] * leverage.multiplier(multiple) / 1e8)

    flow = {
        traded: {
            d.isoformat(): round(
                sum(forced(t.ticker, t.leverage, d) for t in leverage.funds_for(traded, d, pro)), 1
            )
            for d in (*ends, newest)
        }
        for traded in TRADED
    }
    by_fund = [
        {"fund": t.ticker, "traded": traded, "index": t.index, "leverage": t.leverage,
         "musd": round(forced(t.ticker, t.leverage, newest), 1)}
        for traded in TRADED
        for t in leverage.funds_for(traded, newest, pro)
    ]  # fmt: skip

    quarterly: dict[str, dict[str, Any]] = {}
    for ticker in leverage.tickers(direxion.SOURCE):
        rows = conn.execute(
            "SELECT report_date, available_at FROM fund_reports WHERE ticker = ? ORDER BY 1, 2",
            (ticker,),
        ).fetchall()
        dates = sorted({date.fromisoformat(r) for r, _ in rows})
        lags = [(from_iso(a).date() - date.fromisoformat(r)).days for r, a in rows]
        skipped = [b.isoformat() for a, b in pairwise(dates) if (b - a).days > 93]
        quarterly[ticker] = {
            "filings": len(rows),
            "first": dates[0].isoformat(),
            "last": dates[-1].isoformat(),
            "days_to_public": [min(lags), max(lags)],
        }
        if dates[0] > FIRST_QUARTER:
            failures.append(f"{ticker}: filings start at {dates[0]}")
        if (as_of.date() - dates[-1]).days > 92 + FILING_DUE:
            failures.append(f"{ticker}: the quarter after {dates[-1]} is overdue")
        if skipped:
            failures.append(f"{ticker}: quarters missing before {', '.join(skipped)}")

    evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    stated = [e for e in evidence["prospectuses"] if e["agrees"] is not None]
    disagree = [e for e in stated if not e["agrees"]]
    unread = {t.ticker for t in leverage.table()} - {e["ticker"] for e in stated}
    failures += [f"{e['ticker']}: prospectus of {e['filed']} disagrees" for e in disagree]
    failures += [f"{t}: no prospectus read" for t in sorted(unread)]
    shown = {
        (c["ticker"], c["index"], c["leverage"], c["from"])
        for c in evidence["changes"]
        if c["accession"]
    }
    begun: set[str] = set()
    for t in leverage.table():
        key = (t.ticker, t.index, t.leverage, t.start.isoformat())
        if t.ticker in begun and key not in shown:
            failures.append(f"{t.ticker}: no filing states the change on {t.start}")
        begun.add(t.ticker)

    published = snapshots.publications(args.root)
    waits = [
        (from_iso(p.seen_at) - calendar.session_close(date.fromisoformat(p.session)))
        for p in published
    ]
    corrected = conn.execute("SELECT count(*) FROM fund_days WHERE version > 1").fetchone()[0]
    copies = {
        "latest": to_iso(as_of),
        "days_recorded": len({c.fetched_at[:10] for c in log}),
        "closes_timed": len({p.session for p in published}),
        "most_hours_until_seen": round(max(waits).total_seconds() / 3600, 1) if waits else None,
        "corrections": corrected,
    }

    summary = {
        "proshares": funds,
        "direxion_filings": quarterly,
        "flow_per_1pct_musd": flow,
        "flow_by_fund": {"session": newest.isoformat(), "funds": by_fund},
        "share_booking": {
            "quarters": len(booking),
            "worst_with_earlier_shares": round(max(a for a, _ in booking), 6),
            "best_with_same_day_shares": round(min(b for _, b in booking), 6),
        },
        "prospectuses": {
            "filings": len(evidence["prospectuses"]),
            "state_objective": len(stated),
            "agree": len(stated) - len(disagree),
        },
        "saved_copies": copies,
        "failures": failures,
    }  # fmt: skip
    args.out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(summary, indent=1) + "\n"
    (args.out / "fund_data.json").write_text(text, encoding="utf-8", newline="\n")
    (args.out / "fund_data.md").write_text(markdown(summary), encoding="utf-8", newline="\n")
    print(
        f"{len(funds)} ProShares funds, {len(quarterly)} Direxion funds, {len(failures)} failures"
    )
    for f in failures:
        print("FAILED", f)
    if failures:
        raise SystemExit(1)


def newest_assets(conn: sqlite3.Connection, ticker: str) -> dict[date, float]:
    """The latest version of every close. For checks only: a decision must ask the store
    what was known at its own time."""
    rows = conn.execute(
        "SELECT session, assets FROM fund_days WHERE ticker = ? ORDER BY session, version",
        (ticker,),
    )
    return {date.fromisoformat(s): float(a) for s, a in rows}


def markdown(s: dict[str, Any]) -> str:
    b = s["share_booking"]
    pro, dx, flow = s["proshares"], s["direxion_filings"], s["flow_per_1pct_musd"]
    shown = [*SHOWN, s["flow_by_fund"]["session"]]
    worst = max(pro, key=lambda t: pro[t]["worst_assets_error"])
    checked = [t for t in pro if pro[t]["filings"]]
    filed = max(checked, key=lambda t: pro[t]["worst_filing_error"])
    text = [
        "# Fund data checks",
        "",
        "Made by `jobs/fund_report.py`. Assets only: no return is calculated here.",
        "",
        "## ProShares (daily, the primary sample)",
        "",
        f"- **Coverage:** {len(pro)} funds, every session from "
        f"{min(p['first'] for p in pro.values())} "
        f"to {max(p['last'] for p in pro.values())}; "
        f"{sum(p['missing'] for p in pro.values())} missing.",
        f"- **Assets against NAV times shares:** at most {pro[worst]['worst_assets_error']:.2%} "
        f"apart ({worst}).",
        f"- **Assets against the funds' SEC filings:** {sum(p['filings'] for p in pro.values())} "
        f"quarterly reports from {len(checked)} funds, at most "
        f"{pro[filed]['worst_filing_error']:.2%} apart "
        f"({filed}, {pro[filed]['worst_filing_date']}).",
        "",
        "  A filing leaves out shares created or redeemed on its own date, so it is compared with "
        "that day's NAV times the previous session's shares. "
        f"{b['quarters']} of the reports fall on a day when shares changed by more than "
        f"{MATERIAL:.0%}. On those, the earlier shares match within "
        f"{b['worst_with_earlier_shares']:.2%}, and the same day's shares are never closer than "
        f"{b['best_with_same_day_shares']:.2%}.",
        "",
        "  The daily file includes those new shares at once. The signal assumes the fund "
        "rebalances that larger amount the next session. No filing confirms it.",
        "",
        "Forced trading for a 1% index move, in $ millions:",
        "",
        "| Traded ETF | " + " | ".join(shown) + " |",
        "|---|" + "---|" * len(shown),
        *(f"| {t} | " + " | ".join(f"{d[day]:,.1f}" for day in shown) + " |"
          for t, d in flow.items()),
        "",
        "## Direxion (quarterly, the secondary sample)",
        "",
        "| Fund | Filings | First quarter | Last quarter | Days until public |",
        "|---|---|---|---|---|",
        *(f"| {t} | {d['filings']} | {d['first']} | {d['last']} | "
          f"{d['days_to_public'][0]} to {d['days_to_public'][1]} |" for t, d in dx.items()),
        "",
        "## Leverage and index of each fund",
        "",
        f"{s['prospectuses']['agree']} of the {s['prospectuses']['state_objective']} prospectuses "
        "since 2015 that state an objective agree with `praxis/funds/leverage.csv`. Each one is "
        "listed in `leverage_evidence.json`, with the filing that states the date of each change.",
        "",
        "## When ProShares publishes",
        "",
    ]  # fmt: skip
    c = s["saved_copies"]
    if c["closes_timed"]:
        text.append(
            f"{c['closes_timed']} closes timed so far. Each was in a saved copy at most "
            f"{c['most_hours_until_seen']} hours after the close, and {c['corrections']} values "
            "were corrected later."
        )
    else:
        text.append(
            "**Still open.** Measuring it needs saved copies from at least two days. Until then, "
            "no row's publication time is proven, and reading one requires stating how many "
            "sessions to wait."
        )
    return "\n".join(text) + "\n"


if __name__ == "__main__":
    main()
