"""Compare ``praxis/funds/leverage.csv`` with what each fund's prospectuses say.

Usage: python jobs/check_leverage.py [--out reports/leverage_evidence.json]

Reads every summary prospectus (Form 497K) each fund filed from 2015 on, finds the daily
multiple it promises and the index it follows, and checks both against the table for the
filing date. Where a fund's terms changed, a filing must state that date. Exits with an
error on any disagreement.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.config import sec_user_agent  # noqa: E402
from praxis.funds import leverage  # noqa: E402
from praxis.funds.edgar import Fetch, http_fetch, series_filings  # noqa: E402

SINCE = date(2015, 1, 1)
OBJECTIVE = re.compile(r"seeks?\s+(?:to provide\s+)?daily\s+investment\s+results.{0,400}", re.I)
WORDS = {"one": 1, "two": 2, "three": 3}
INVERSE = re.compile(r"inverse|opposite|\(-\d", re.I)
TIMES = re.compile(r"\b(one|two|three)\s+times\b", re.I)
DEFINED = re.compile(r"(.{0,90})\(\s*(?:the\s+)?\W{0,3}Index\W{0,3}\s*\)")
PERCENT = re.compile(r"\b([123])00\s*%")
INDEXES = {
    "Nasdaq-100": r"nasdaq[\s-]*100",
    "S&P 500": r"s&p\s*500",
    "Russell 2000": r"russell\s*2000",
    "Russell 1000": r"russell\s*1000",
    "Dow Jones Industrial Average": r"dow jones industrial average",
    "S&P MidCap 400": r"s&p\s*mid\s*cap\s*400",
    "PHLX Semiconductor": r"phlx\s+semiconductor",
    "ICE Semiconductor": r"ice\s+semiconductor",
    "NYSE Semiconductor": r"nyse\s+semiconductor",
}


def plain(text: str) -> str:
    text = re.sub(r"(?is)<(style|script)\b.*?</\1>", " ", text)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"[®™\ufffd\u2120]", " ", text).replace("\u2013", "-").replace("\u2212", "-")
    return re.sub(r"\s+", " ", text)


def read_objective(text: str) -> tuple[int, str] | None:
    """The daily multiple and index a prospectus states; None if it states no objective."""
    m = OBJECTIVE.search(text)
    if m is None:
        return None
    sentence = re.split(r"(?<=[a-z)])\.\s", m.group(0))[0]
    size = TIMES.search(sentence)
    pct = PERCENT.search(sentence)
    if size is not None:
        multiple = WORDS[size.group(1).lower()]
    elif pct is not None:
        multiple = int(pct.group(1))
    elif INVERSE.search(sentence):
        multiple = 1
    else:
        return None
    if INVERSE.search(sentence):
        multiple = -multiple
    return multiple, index_in(sentence) or defined_index(text) or "not found"


def index_in(text: str) -> str | None:
    """The one known index the text names; None if it names none, or several."""
    named = [k for k, p in INDEXES.items() if re.search(p, text, re.I)]
    return named[0] if len(named) == 1 else None


def defined_index(text: str) -> str | None:
    """The index a prospectus calls "the Index". An objective that says only "the Index"
    relies on this definition, and a page can also name indexes the fund used to follow."""
    found = {index_in(m.group(1)) for m in DEFINED.finditer(text)} - {None}
    return found.pop() if len(found) == 1 else None


def switch_evidence(fetch: Fetch, terms: leverage.Terms) -> str | None:
    """The accession number of a filing by the fund that states the day ``terms`` began."""
    day = f"{terms.start:%B} {terms.start.day}, {terms.start.year}"
    says = re.compile(rf"(?:as of|effective|on or about)\s+{day}.{{0,1500}}", re.I)
    for form in ("497", "497K"):
        for ref in series_filings(fetch, terms.series_id, form):
            if not timedelta(-90) <= ref.filed - terms.start <= timedelta(30):
                continue
            text = plain(fetch(ref.text_url).decode("utf-8", "replace"))
            if any(re.search(INDEXES[terms.index], m.group(0), re.I) for m in says.finditer(text)):
                return ref.accession
    return None


def check(fetch: Fetch, ticker: str, series_id: str) -> list[dict[str, object]]:
    """One entry per filing. ``agrees`` is null for a supplement with no objective in it."""
    out: list[dict[str, object]] = []
    for ref in (r for r in series_filings(fetch, series_id, "497K") if r.filed >= SINCE):
        found = read_objective(plain(fetch(ref.text_url).decode("utf-8", "replace")))
        want = leverage.terms_on(ticker, ref.filed)
        row: dict[str, object] = {
            "ticker": ticker,
            "filed": ref.filed.isoformat(),
            "accession": ref.accession,
            "leverage": found[0] if found else None,
            "index": found[1] if found else None,
            "agrees": found == (want.leverage, want.index) if found else None,
        }
        out.append(row)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Check the leverage table against prospectuses.")
    ap.add_argument("--out", type=Path, default=REPO / "reports" / "leverage_evidence.json")
    args = ap.parse_args()
    fetch = http_fetch(sec_user_agent())
    funds = sorted({(t.ticker, t.series_id) for t in leverage.table()})
    with ThreadPoolExecutor(8) as pool:
        parts = list(pool.map(lambda f: check(fetch, *f), funds))
    rows = [r for part in parts for r in part]
    bad = [r for r in rows if r["agrees"] is False]
    for (ticker, _), part in zip(funds, parts, strict=True):
        read = [r for r in part if r["agrees"] is not None]
        print(f"{ticker}: {len(part)} filings, {len(read)} state the objective, "
              f"{sum(r['agrees'] is True for r in read)} agree")  # fmt: skip
        if not read:
            bad.append({"ticker": ticker, "problem": "no filing states the objective"})
    changes: list[dict[str, object]] = []
    for t in leverage.table():
        begins = [o for o in leverage.table() if o.ticker == t.ticker and o.start < t.start]
        if begins:
            source = switch_evidence(fetch, t)
            changes.append(
                {
                    "ticker": t.ticker,
                    "index": t.index,
                    "leverage": t.leverage,
                    "from": t.start.isoformat(),
                    "accession": source,
                }
            )
            print(f"{t.ticker}: {t.index} from {t.start}, stated in {source}")
            if source is None:
                bad.append({"ticker": t.ticker, "problem": f"no filing states {t.start}"})
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps({"prospectuses": rows, "changes": changes}, indent=1) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    for r in bad:
        print("DISAGREES", r)
    if bad:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
