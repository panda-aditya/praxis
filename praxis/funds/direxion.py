"""A Direxion fund's assets from its daily holdings file.

The file covers the current day only and never states total assets. Each row gives a market
value and its percentage of the fund, so every row implies the same total. The file for
trade date ``t`` is published before ``t``'s open and is priced at the previous close, so
its assets belong to the session before the trade date.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime

from praxis import calendar
from praxis.funds.fund_day import FundDay
from praxis.timeutil import require_utc

URL = "https://www.direxion.com/holdings/{ticker}.csv"
SOURCE = "direxion"
COLUMNS = [
    "TradeDate",
    "AccountTicker",
    "StockTicker",
    "SecurityDescription",
    "Shares",
    "Price",
    "MarketValue",
    "Cusip",
    "HoldingsPercent",
]


class DirexionError(ValueError):
    pass


def parse_holdings(ticker: str, body: bytes, published_at: datetime) -> FundDay:
    published = require_utc(published_at)
    lines = body.decode("utf-8-sig").splitlines()
    shares = [m for line in lines[:6] if (m := re.fullmatch(r"Shares Outstanding:\s*(\d+)", line))]
    head = next((i for i, line in enumerate(lines) if line.startswith('"TradeDate"')), None)
    if len(shares) != 1 or head is None:
        raise DirexionError(f"{ticker}: unexpected layout")
    reader = csv.DictReader(lines[head:])
    if reader.fieldnames != COLUMNS:
        raise DirexionError(f"{ticker}: unexpected columns {reader.fieldnames}")
    rows = list(reader)
    if any(None in r or None in r.values() for r in rows):
        raise DirexionError(f"{ticker}: a row with missing or extra fields")
    if not rows or {r["AccountTicker"] for r in rows} != {ticker}:
        raise DirexionError(f"{ticker}: the file holds another fund, or nothing")
    dates = {r["TradeDate"] for r in rows}
    if len(dates) != 1:
        raise DirexionError(f"{ticker}: several trade dates {sorted(dates)}")
    day = dates.pop().removesuffix(" 12:00:00 AM")
    trade_date = datetime.strptime(day, "%m/%d/%Y").replace(tzinfo=calendar.NEW_YORK).date()
    if not calendar.is_session(trade_date):
        raise DirexionError(f"{ticker}: {trade_date} is not a trading session")

    # Percentages have 10 decimals, so a row of at least 1% pins the total closely.
    totals = [
        float(r["MarketValue"]) / float(r["HoldingsPercent"]) * 100
        for r in rows
        if r["HoldingsPercent"] and abs(float(r["HoldingsPercent"])) >= 1
    ]
    if not totals or min(totals) <= 0 or max(totals) / min(totals) - 1 > 1e-6:
        raise DirexionError(f"{ticker} {trade_date}: the rows don't agree on total assets")
    session = calendar.previous_session(trade_date)
    if published < calendar.session_close(session):
        raise DirexionError(f"{ticker}: published {published}, before the {session} close")
    count = float(shares[0].group(1))
    assets = sorted(totals)[len(totals) // 2]
    return FundDay(
        ticker=ticker,
        session=session,
        nav=assets / count,
        shares=count,
        assets=assets,
        source=SOURCE,
    )
