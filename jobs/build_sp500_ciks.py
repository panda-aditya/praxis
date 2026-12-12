"""Map every S&P 500 membership spell since 2010 to the SEC registrant (CIK) whose filings
describe it, and write ``praxis/data/sp500_cik.csv``.

Usage:
  python jobs/build_sp500_ciks.py --cache DIR [--write]

How a company (a chain of spells joined by ticker changes) is matched:

1. A company still in the index takes the CIK of its anchor row.
2. Any other company is matched by name: the names the change log gives it, normalised
   (case, punctuation and suffixes such as Inc or Corp dropped), against EDGAR's
   ``cik-lookup-data.txt``, plus EDGAR's current ticker list for its tickers.
3. Each candidate must have filed 10-Ks or 10-Qs while the company was a member; the one
   with the most such filings wins.
4. A registrant that only started filing after the company joined the index (a new
   holding company, such as Alphabet for Google) leaves a gap at the start. ``PREDECESSORS``
   names the earlier registrant, which covers the spell until the successor's first
   periodic filing.

``MANUAL`` settles the companies whose names don't match. Everything left unmatched is
listed in the report, and fundamentals are missing for it.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.config import sec_user_agent  # noqa: E402
from praxis.fundamentals import PERIODIC_FORMS  # noqa: E402
from praxis.ingest.sec_facts import DATA_URL, Fetch, cik10, http_fetch  # noqa: E402
from praxis.universe import Spell, Universe  # noqa: E402

OUT = REPO / "praxis" / "data" / "sp500_cik.csv"
LOOKUP_URL = "https://www.sec.gov/Archives/edgar/cik-lookup-data.txt"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
WINDOW_BEFORE = timedelta(days=450)  # a 10-K filed this long before joining still counts
WINDOW_AFTER = timedelta(days=60)
LATE_START = timedelta(days=180)  # first filing this long after joining leaves a gap

# Earlier registrants of companies that re-registered under a new holding company.
# (first ticker of the company chain, chain start) -> predecessor CIK.
PREDECESSORS: dict[tuple[str, date], str] = {}

# Companies whose names don't match EDGAR's: (first ticker, chain start) -> CIK.
MANUAL: dict[tuple[str, date], str] = {}

_SUFFIXES = {
    "INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY", "COS", "COMPANIES",
    "LTD", "LIMITED", "PLC", "LP", "LLC", "NV", "SA", "AG", "THE", "HOLDINGS", "HOLDING",
    "GROUP", "DE", "NEW", "CLASS", "A", "B", "C",
}  # fmt: skip


def normalise(name: str) -> str:
    s = name.upper().replace("&", " AND ")
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    words = s.split()
    while words and words[-1] in _SUFFIXES:
        words.pop()
    while words and words[0] == "THE":
        words.pop(0)
    return " ".join(words)


class CachedFetch:
    """Fetch through a disk cache, so re-running the job costs no requests."""

    def __init__(self, fetch: Fetch, cache: Path):
        self.fetch = fetch
        self.cache = cache
        self.requests = 0
        cache.mkdir(parents=True, exist_ok=True)

    def __call__(self, url: str) -> bytes:
        path = self.cache / hashlib.sha256(url.encode()).hexdigest()[:24]
        if path.exists():
            return path.read_bytes()
        body = self.fetch(url)
        self.requests += 1
        path.write_bytes(body)
        return body


@dataclass
class Registrant:
    cik: str
    name: str
    periodic: list[date]  # filing dates of 10-K/10-Q and amendments

    def count(self, start: date, end: date) -> int:
        return sum(1 for d in self.periodic if start <= d <= end)

    def first_periodic(self) -> date | None:
        return min(self.periodic) if self.periodic else None


class Edgar:
    def __init__(self, fetch: CachedFetch):
        self.fetch = fetch
        self._registrants: dict[str, Registrant | None] = {}

    def json(self, url: str) -> Any:
        return json.loads(self.fetch(url))

    def registrant(self, cik: str) -> Registrant | None:
        cik = cik10(cik)
        if cik not in self._registrants:
            try:
                main = self.json(f"{DATA_URL}/submissions/CIK{cik}.json")
            except Exception:
                self._registrants[cik] = None
                return None
            pages = [main["filings"]["recent"]]
            pages += [
                self.json(f"{DATA_URL}/submissions/{f['name']}")
                for f in main["filings"].get("files", [])
                if f["filingTo"] >= "2008-01-01"
            ]
            periodic = [
                date.fromisoformat(d)
                for page in pages
                for form, d in zip(page["form"], page["filingDate"], strict=True)
                if form in PERIODIC_FORMS
            ]
            self._registrants[cik] = Registrant(cik, main.get("name", ""), sorted(periodic))
        return self._registrants[cik]


def chain_names(chain: tuple[Spell, ...], universe: Universe) -> set[str]:
    tickers = {sp.ticker for sp in chain}
    names = {e.name for e in universe.events if e.name and (e.ticker in tickers)}
    names |= {c.name for c in universe.anchor if c.ticker in tickers and chain[-1].end is None}
    return {n for n in names if n}


def window(chain: tuple[Spell, ...], anchor_date: date) -> tuple[date, date]:
    end = chain[-1].end or anchor_date
    return chain[0].start - WINDOW_BEFORE, end + WINDOW_AFTER


@dataclass
class Match:
    cik: str | None
    method: str
    note: str = ""
    predecessor: str | None = None
    switch: date | None = None  # first day the successor CIK applies


def resolve(
    chain: tuple[Spell, ...],
    universe: Universe,
    edgar: Edgar,
    by_name: dict[str, set[str]],
    by_ticker: dict[str, tuple[str, str]],
) -> Match:
    key = (chain[0].ticker, chain[0].start)
    lo, hi = window(chain, universe.anchor_date)
    if key in MANUAL:
        match = Match(MANUAL[key], "manual")
    elif chain[-1].end is None:
        anchor = {c.ticker: c.cik for c in universe.anchor}
        match = Match(anchor[chain[-1].ticker], "anchor")
    else:
        candidates: set[str] = set()
        names = chain_names(chain, universe)
        for n in names:
            candidates |= by_name.get(normalise(n), set())
        for sp in chain:
            hit = by_ticker.get(sp.ticker)
            if hit and any(normalise(hit[1]) == normalise(n) for n in names):
                candidates.add(hit[0])
        scored = []
        for c in candidates:
            reg = edgar.registrant(c)
            if reg is not None and reg.count(lo, hi) > 0:
                scored.append((reg.count(lo, hi), c))
        if not scored:
            return Match(None, "unmatched", f"names: {sorted(names)}")
        scored.sort(reverse=True)
        note = ""
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            note = f"tie between {[c for _, c in scored]}"
        match = Match(scored[0][1], "name", note)

    assert match.cik is not None
    reg = edgar.registrant(match.cik)
    first = reg.first_periodic() if reg else None
    if first is None or first > chain[0].start + LATE_START:
        pred = PREDECESSORS.get(key)
        if pred is not None:
            match.predecessor = pred
            match.switch = first
        else:
            match.note = (match.note + f" first periodic filing {first}").strip()
            match.method += "+gap"
    return match


def rows_for(chain: tuple[Spell, ...], m: Match, edgar: Edgar) -> Iterable[dict[str, str]]:
    def row(
        sp: Spell, start: date, end: date | None, cik: str | None, method: str
    ) -> dict[str, str]:
        reg = edgar.registrant(cik) if cik else None
        return {
            "ticker": sp.ticker,
            "start": start.isoformat(),
            "end": end.isoformat() if end else "",
            "cik": cik or "",
            "method": method,
            "sec_name": reg.name if reg else "",
            "note": m.note,
        }

    for sp in chain:
        if (
            m.predecessor
            and m.switch
            and sp.start < m.switch
            and (sp.end is None or m.switch < sp.end)
        ):
            yield row(sp, sp.start, m.switch, m.predecessor, "predecessor")
            yield row(sp, m.switch, sp.end, m.cik, m.method)
        elif m.predecessor and m.switch and (sp.end is not None and sp.end <= m.switch):
            yield row(sp, sp.start, sp.end, m.predecessor, "predecessor")
        else:
            yield row(sp, sp.start, sp.end, m.cik, m.method)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    fetch = CachedFetch(http_fetch(sec_user_agent()), args.cache)
    edgar = Edgar(fetch)
    by_name: dict[str, set[str]] = {}
    for line in fetch(LOOKUP_URL).decode("latin-1").splitlines():
        name, _, rest = line.rstrip(":").rpartition(":")
        if name and rest.isdigit():
            by_name.setdefault(normalise(name), set()).add(cik10(rest))
    by_ticker = {
        e["ticker"].upper(): (cik10(e["cik_str"]), e["title"])
        for e in json.loads(fetch(TICKERS_URL)).values()
    }

    universe = Universe.load()
    rows: list[dict[str, str]] = []
    methods: Counter[str] = Counter()
    for chain in universe.companies():
        m = resolve(chain, universe, edgar, by_name, by_ticker)
        methods[m.method] += 1
        if m.method != "anchor" or m.note:
            tickers = "->".join(sp.ticker for sp in chain)
            print(f"{m.method:12} {tickers:22} {chain[0].start} {m.cik or '-':10} {m.note}")
        rows.extend(rows_for(chain, m, edgar))
    rows.sort(key=lambda r: (r["ticker"], r["start"]))
    print(f"\n{dict(methods)}; {fetch.requests} new requests")
    if args.write:
        with OUT.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]), lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        print(f"wrote {len(rows)} rows to {OUT}")


if __name__ == "__main__":
    main()
