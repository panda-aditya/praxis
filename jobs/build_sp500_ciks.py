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
   holding company, such as Alphabet for Google) leaves a gap at the start.
   ``PREDECESSORS`` names the earlier registrants in order, each with the first day its
   successor takes over. Where that day is left out, it is the successor's first periodic
   filing; it is given where the successor filed as a shell before taking over (Linde plc
   before the Praxair merger closed, for example).

``MANUAL`` settles the companies whose names don't match, and corrects wrong name matches.
``NOT_SEC`` lists members that never filed with the SEC (banks that filed with the FDIC);
they have no fundamentals. Everything else left unmatched is listed in the report.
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
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.config import sec_user_agent  # noqa: E402
from praxis.fundamentals import PERIODIC_FORMS  # noqa: E402
from praxis.ingest.sec_facts import DATA_URL, Fetch, cik10, http_fetch  # noqa: E402
from praxis.universe import UNIVERSE_START, Spell, Universe  # noqa: E402

OUT = REPO / "praxis" / "data" / "sp500_cik.csv"
LOOKUP_URL = "https://www.sec.gov/Archives/edgar/cik-lookup-data.txt"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
WINDOW_BEFORE = timedelta(days=450)  # a 10-K filed this long before joining still counts
WINDOW_AFTER = timedelta(days=60)
LATE_START = timedelta(days=180)  # first filing this long after joining leaves a gap

D = date.fromisoformat
START = UNIVERSE_START

# Earlier registrants of companies that re-registered under a new holding company:
# (first ticker of the company chain, chain start) -> [(CIK, first day of its successor)],
# oldest first. ``None`` means the successor's first periodic filing.
PREDECESSORS: dict[tuple[str, date], list[tuple[str, date | None]]] = {
    ("APA", START): [("6769", None)],  # Apache Corp -> APA Corp (2021)
    ("CBS", START): [("813828", D("2025-08-08"))],  # CBS/ViacomCBS/Paramount -> Skydance
    ("CCE", START): [("804055", None)],  # old Coca-Cola Enterprises -> new CCE (2010)
    ("CI", START): [("701221", None)],  # Cigna Corp -> Cigna Group (2018)
    ("DIS", START): [("1001039", None)],  # Walt Disney -> new holding company (2019)
    ("ESRX", START): [("885721", None)],  # Express Scripts Inc -> Holding (2012)
    ("ETN", START): [("31277", None)],  # Eaton Corp -> Eaton Corp plc (2012)
    ("FTI", START): [("1135152", None)],  # FMC Technologies -> TechnipFMC (2017)
    ("GOOG", START): [("1288776", None)],  # Google Inc -> Alphabet (2015)
    ("GOOG", D("2014-04-03")): [("1288776", None)],  # class C shares
    ("ICE", START): [("1174746", D("2013-11-13"))],  # ICE Holdings -> ICE Inc at NYSE deal
    ("JCI", START): [("53669", D("2016-09-06"))],  # Johnson Controls Inc -> JCI plc (Tyco)
    ("MDT", START): [("64670", None)],  # Medtronic Inc -> Medtronic plc (2015)
    ("MWV", START): [  # MeadWestvaco -> WestRock (2015) -> WestRock (2018) -> Smurfit Westrock
        ("1159297", None),
        ("1636023", None),
        ("1732845", D("2024-07-08")),
    ],
    ("MYL", START): [  # Mylan Inc -> Mylan NV (2015) -> Viatris (2020)
        ("69499", None),
        ("1623613", D("2020-11-17")),
    ],
    ("PX", START): [("884905", D("2018-10-31"))],  # Praxair -> Linde plc
    ("WBA", START): [("104207", None)],  # Walgreen Co -> Walgreens Boots Alliance (2014)
    ("WPI", START): [("884629", None)],  # Watson/Actavis Inc -> Actavis plc (2013)
    ("XOM", START): [("34088", None)],  # Exxon Mobil Corp -> holding company (2026)
    ("BLK", D("2011-04-04")): [("1364742", None)],  # BlackRock -> new holding company (2024)
    ("PRGO", D("2011-12-19")): [("820096", None)],  # Perrigo Co -> Perrigo plc (2013)
    ("AVGO", D("2014-05-08")): [  # Avago -> Broadcom Ltd (2016) -> Broadcom Inc (2018)
        ("1441634", None),
        ("1649338", None),
    ],
    ("BG", D("2023-03-15")): [("1144519", None)],  # Bunge Ltd -> Bunge Global (2023)
}

# Companies whose names don't match EDGAR's, or matched the wrong registrant:
# (first ticker, chain start) -> CIK. Checked by name and filing dates against EDGAR.
MANUAL: dict[tuple[str, date], str] = {
    ("AET", START): "1122304",  # Aetna
    ("AIV", START): "922864",  # Apartment Investment & Management
    ("BCR", START): "9892",  # C. R. Bard
    ("BEAM", START): "789073",  # Beam Inc (formerly Fortune Brands)
    ("CA", START): "356028",  # CA Technologies
    ("DD", START): "30554",  # E. I. du Pont de Nemours
    ("DFS", START): "1393612",  # Discover Financial Services
    ("FDO", START): "34408",  # Family Dollar
    ("FII", START): "1056288",  # Federated Investors
    ("GHC", START): "104889",  # Graham Holdings (Washington Post Co), not Graham Corp
    ("GT", START): "42582",  # Goodyear
    ("HAR", START): "800459",  # Harman International
    ("HNZ", START): "46640",  # H. J. Heinz
    ("HOT", START): "316206",  # Starwood Hotels & Resorts
    ("IPG", START): "51644",  # Interpublic Group
    ("JCP", START): "1166126",  # J. C. Penney
    ("JDSU", START): "912093",  # JDS Uniphase
    ("KSS", START): "885639",  # Kohl's
    ("LLTC", START): "791907",  # Linear Technology
    ("LO", START): "1424847",  # Lorillard
    ("LXK", START): "1001288",  # Lexmark
    ("MJN", START): "1452575",  # Mead Johnson
    ("PCS", START): "1283699",  # MetroPCS
    ("Q", START): "1037949",  # Qwest Communications
    ("RRD", START): "29669",  # R. R. Donnelley
    ("TAP", START): "24545",  # Molson Coors
    ("TSS", START): "721683",  # Total System Services
    ("VFC", START): "103379",  # V. F. Corp
    ("WIN", START): "1282266",  # Windstream
    ("ZION", START): "109380",  # Zions Bancorporation
    ("CMCSK", D("2015-09-21")): "1166691",  # Comcast class K special shares
    ("ADT", D("2012-10-02")): "1546640",  # ADT Corp, not its former parent Tyco
    ("CB", START): "20171",  # old Chubb Corp, not ACE (which took the CB ticker in 2016)
    ("DNB", START): "1115222",  # Dun & Bradstreet (2000 registrant), not Moody's
    ("KRFT", D("2012-10-02")): "1545158",  # Kraft Foods Group, not Mondelez
    ("Q", D("2017-08-29")): "1478242",  # QuintilesIMS (IQVIA)
    ("DWDP", D("2017-09-01")): "1666700",  # DowDuPont
    ("MXIM", D("2018-12-03")): "743316",  # Maxim Integrated
    ("PAYC", D("2020-01-28")): "1590955",  # Paycom Software
    ("SEDG", D("2021-12-20")): "1419612",  # SolarEdge
    ("MBC", D("2022-12-15")): "1941365",  # MasterBrand
}

# Members that filed with a bank regulator, not the SEC: no CIK, no fundamentals.
NOT_SEC: dict[tuple[str, date], str] = {
    ("FRC", D("2019-01-02")): "First Republic Bank filed with the FDIC",
    ("SBNY", D("2021-12-20")): "Signature Bank filed with the FDIC",
}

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
    # Earlier registrants, oldest first, each with the first day of its successor.
    predecessors: list[tuple[str, date]] = field(default_factory=list)


def resolve(
    chain: tuple[Spell, ...],
    universe: Universe,
    edgar: Edgar,
    by_name: dict[str, set[str]],
    by_ticker: dict[str, tuple[str, str]],
) -> Match:
    key = (chain[0].ticker, chain[0].start)
    lo, hi = window(chain, universe.anchor_date)
    if key in NOT_SEC:
        return Match(None, "not_sec", NOT_SEC[key])
    if key in MANUAL:
        match = Match(cik10(MANUAL[key]), "manual")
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
    preds = PREDECESSORS.get(key)
    if preds is not None:
        chain_ciks = [cik10(c) for c, _ in preds] + [match.cik]
        for idx, (c, until) in enumerate(preds):
            if until is None:
                nxt = edgar.registrant(chain_ciks[idx + 1])
                until = nxt.first_periodic() if nxt else None
            if until is None:
                raise SystemExit(f"{key}: no first filing for {chain_ciks[idx + 1]}")
            match.predecessors.append((cik10(c), until))
        return match
    reg = edgar.registrant(match.cik)
    first = reg.first_periodic() if reg else None
    if first is None or first > chain[0].start + LATE_START:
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

    # Each registrant's dates: predecessors up to their successor's first day, then the
    # matched CIK. Spells are split where the registrant changes.
    segments: list[tuple[str | None, date | None, str]] = []
    begin: date | None = None
    for c, until in m.predecessors:
        segments.append((c, begin, "predecessor"))
        begin = until
    segments.append((m.cik, begin, m.method))
    bounds = [b for _, b, _ in segments[1:]]
    for sp in chain:
        for k, (cik, seg_start, method) in enumerate(segments):
            seg_end = bounds[k] if k < len(bounds) else None
            lo = max(sp.start, seg_start) if seg_start else sp.start
            hi = min(sp.end, seg_end) if sp.end and seg_end else (sp.end or seg_end)
            if hi is not None and hi <= lo:
                continue
            yield row(sp, lo, hi, cik, method)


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
