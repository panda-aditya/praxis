"""ProShares' daily fund history: NAV, shares outstanding and assets for every close.

One CSV per fund, newest row first, going back to the fund's launch. NAV and shares are
restated for every later split; assets are not affected, so assets are what is used.

A row counts the shares created and redeemed on its own day, at that day's NAV. The funds'
SEC filings count them one session later (``jobs/fund_report.py`` measures both). The signal
assumes the daily file's figure is what a fund rebalances the next session. No filing says
when a fund takes on exposure for new shares, so that stays an assumption.
"""

from __future__ import annotations

import csv
import io
import math
from datetime import date, datetime
from itertools import pairwise

from praxis import calendar
from praxis.funds.fund_day import FundDay

URL = "https://accounts.profunds.com/etfdata/ByFund/{ticker}-historical_nav.csv"
SOURCE = "proshares"
# A month before the sample, so the first sessions of 2016 have earlier assets to use. Rows
# before mid-2014 have rounded share counts, and one from 2010 is zero.
SINCE = date(2015, 12, 1)
COLUMNS = (
    "Date",
    "ProShares Name",
    "Ticker",
    "NAV",
    "Prior NAV",
    "NAV Change (%)",
    "NAV Change ($)",
    "Shares Outstanding (000)",
    "Assets Under Management",
)


class ProSharesError(ValueError):
    pass


def parse_history(ticker: str, body: bytes, since: date = SINCE) -> list[FundDay]:
    """The file's rows from ``since`` on, oldest first. Anything unexpected raises: a changed
    layout must not turn into wrong assets."""
    reader = csv.DictReader(io.StringIO(body.decode("utf-8-sig")))
    if tuple(reader.fieldnames or ()) != COLUMNS:
        raise ProSharesError(f"{ticker}: unexpected columns {reader.fieldnames}")
    out: list[FundDay] = []
    for r in reader:
        if None in r or None in r.values():
            raise ProSharesError(f"{ticker}: a row with missing or extra fields: {r}")
        try:
            day = datetime.strptime(r["Date"], "%m/%d/%Y").replace(tzinfo=calendar.NEW_YORK)
            session = day.date()
            if session < since:
                continue
            nav = float(r["NAV"])
            shares = float(r["Shares Outstanding (000)"]) * 1000
            assets = float(r["Assets Under Management"])
        except (TypeError, ValueError) as e:
            raise ProSharesError(f"{ticker}: bad row {r}: {e}") from None
        if r["Ticker"] != ticker:
            raise ProSharesError(f"{ticker}: the file holds {r['Ticker']}")
        if not all(math.isfinite(v) and v > 0 for v in (nav, shares, assets)):
            raise ProSharesError(f"{ticker} {session}: NAV, shares and assets must be positive")
        if not calendar.is_session(session):
            raise ProSharesError(f"{ticker}: {session} is not a trading session")
        out.append(
            FundDay(
                ticker=ticker,
                session=session,
                nav=nav,
                shares=shares,
                assets=assets,
                source=SOURCE,
            )
        )
    out.sort(key=lambda d: d.session)
    for a, b in pairwise(out):
        if a.session == b.session:
            raise ProSharesError(f"{ticker}: two rows for {a.session}")
    if not out:
        raise ProSharesError(f"{ticker}: no rows")
    return out
