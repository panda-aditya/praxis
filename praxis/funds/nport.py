"""A fund's net assets from its SEC Form N-PORT filings.

Funds report holdings every quarter, up to 60 days after the quarter ends. A report can be
read from the time EDGAR accepted it, never from the date it describes. Net assets leave
out shares created or redeemed on the report date itself, which are booked a session later.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime

from praxis.funds.edgar import EdgarError, Fetch, FilingRef, accepted_at, series_filings

FORM = "NPORT-P"
_NS = {"n": "http://www.sec.gov/edgar/nport"}
_DOCUMENT = re.compile(r"<edgarSubmission\b.*?</edgarSubmission>", re.DOTALL)


@dataclass(frozen=True, slots=True)
class FundReport:
    accession: str
    ticker: str
    series_id: str
    form: str
    report_date: date  # the date the assets describe
    net_assets: float
    available_at: datetime  # EDGAR's acceptance time


def parse_report(ticker: str, series_id: str, ref: FilingRef, text: str) -> FundReport:
    m = _DOCUMENT.search(text)
    if m is None:
        raise EdgarError(f"{ref.accession}: no N-PORT document")
    root = ET.fromstring(m.group(0))

    def value(path: str) -> str:
        found = root.findtext(path, namespaces=_NS)
        if not found or not found.strip():
            raise EdgarError(f"{ref.accession}: no {path}")
        return found.strip()

    series = value("n:formData/n:genInfo/n:seriesId")
    if series != series_id:
        raise EdgarError(f"{ref.accession} is for {series}, not {ticker} ({series_id})")
    report_date = date.fromisoformat(value("n:formData/n:genInfo/n:repPdDate"))
    net_assets = float(value("n:formData/n:fundInfo/n:netAssets"))
    available = accepted_at(text)
    if net_assets <= 0 or report_date >= available.date():
        raise EdgarError(f"{ref.accession}: net assets {net_assets} for {report_date}")
    return FundReport(
        accession=ref.accession,
        ticker=ticker,
        series_id=series_id,
        form=ref.form,
        report_date=report_date,
        net_assets=net_assets,
        available_at=available,
    )


def fund_reports(
    fetch: Fetch, ticker: str, series_id: str, known: frozenset[str] = frozenset()
) -> tuple[list[FundReport], list[str]]:
    """The fund's filings not in ``known`` (accession numbers), and what could not be
    fetched or read. A failed filing is left for the next run, never guessed."""
    reports: list[FundReport] = []
    problems: list[str] = []
    for ref in series_filings(fetch, series_id, FORM):
        if ref.accession in known:
            continue
        try:
            text = fetch(ref.text_url).decode("utf-8", "replace")
            reports.append(parse_report(ticker, series_id, ref, text))
        except (EdgarError, ValueError, ET.ParseError) as e:
            problems.append(f"{ticker} {ref.accession}: {e}")
    return reports, problems
