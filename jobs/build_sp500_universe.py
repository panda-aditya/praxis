"""Rebuild praxis/data/sp500_*.csv from public sources.

Sources (see praxis/data/SP500_SOURCES.md):
  1. Wikipedia, "List of S&P 500 companies": today's constituents (the anchor).
  2. Wikipedia, "Historical components of the S&P 500": dated additions and removals.
  3. fja05680/sp500 on GitHub (MIT): a full constituent snapshot on every change date,
     used to infer ticker renames and to cross-check the rebuilt membership.

Usage:
  python jobs/build_sp500_universe.py --cache data/raw/sp500 [--download]

The script prints a cross-check report and writes the CSVs. Ticker renames are inferred
from the snapshots; anything that cannot be inferred is listed in MANUAL_EVENTS below
with a reason.
"""

from __future__ import annotations

import argparse
import csv
import itertools
import re
import sys
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.universe import (  # noqa: E402
    UNIVERSE_START,
    Event,
    MembershipError,
    apply_backward,
    replay_forward,
    undo,
)

USER_AGENT = "praxis-research/0.1 (https://github.com/panda-aditya/praxis)"
SOURCES = {
    "current.wikitext": "https://en.wikipedia.org/w/index.php?title=List_of_S%26P_500_companies&action=raw",
    "history.wikitext": "https://en.wikipedia.org/w/index.php?title=Historical_components_of_the_S%26P_500&action=raw",
    "snapshots.csv": "https://raw.githubusercontent.com/fja05680/sp500/master/"
    "S%26P%20500%20Historical%20Components%20%26%20Changes%20(Updated).csv",
}
TICKER = re.compile(r"[A-Z][A-Z0-9]*(?:\.[A-Z])?")

# Events the automatic steps cannot get right. Each carries its reason.
_M = "manual"
MANUAL_EVENTS: list[Event] = [
    Event(
        date(2018, 10, 31),
        "rename",
        "PX",
        "LIN",
        "Linde",
        _M,
        "Linde plc replaced Praxair on completion of their merger; the snapshots drop PX on "
        "2018-10-31 but only show LIN from 2018-11-06",
    ),
    Event(
        date(2019, 3, 19),
        "rename",
        "FOXA",
        "TFCFA",
        "21st Century Fox Class A",
        _M,
        "21st Century Fox gave up FOXA/FOX to the new Fox Corporation; date approximate "
        "(on or before Fox Corporation's addition)",
    ),
    Event(
        date(2019, 3, 19), "rename", "FOX", "TFCF", "21st Century Fox Class B", _M, "as for FOXA"
    ),
    Event(
        date(2019, 11, 5),
        "rename",
        "HCP",
        "PEAK",
        "Healthpeak Properties",
        _M,
        "HCP renamed Healthpeak; date from the snapshots",
    ),
    Event(
        date(2019, 11, 5),
        "rename",
        "SYMC",
        "NLOK",
        "NortonLifeLock",
        _M,
        "Symantec renamed NortonLifeLock; date from the snapshots",
    ),
    Event(
        date(2026, 10, 6),
        "rename",
        "PSKY",
        "SKYD",
        "Skydance",
        _M,
        "Paramount Skydance renamed Skydance after closing the WBD acquisition on "
        "2026-10-06; date approximate",
    ),
    # Share-class splits: the existing class changed ticker and a new class took the old one.
    Event(
        date(2014, 4, 3),
        "rename",
        "GOOG",
        "GOOGL",
        "Google Class A",
        _M,
        "class A moved from GOOG to GOOGL when the class C shares were issued",
    ),
    Event(
        date(2014, 4, 3),
        "add",
        "GOOG",
        "",
        "Google Class C",
        _M,
        "new class C shares took the GOOG ticker",
    ),
    Event(
        date(2016, 4, 8),
        "rename",
        "UA",
        "UAA",
        "Under Armour Class A",
        _M,
        "class A moved from UA to UAA when the class C shares were issued",
    ),
    Event(
        date(2016, 4, 8),
        "add",
        "UA",
        "",
        "Under Armour Class C",
        _M,
        "new class C shares took the UA ticker",
    ),
    # Renames that Wikipedia records under today's ticker or not at all.
    Event(
        date(2010, 7, 14),
        "add",
        "ACE",
        "",
        "ACE Limited",
        _M,
        "Wikipedia lists this addition under CB, the ticker ACE took in 2016",
    ),
    Event(
        date(2016, 1, 19),
        "remove",
        "CB",
        "",
        "Chubb Corporation",
        _M,
        "the old Chubb Corporation, acquired by ACE; Wikipedia lists it under ACE",
    ),
    Event(
        date(2016, 1, 19),
        "rename",
        "ACE",
        "CB",
        "Chubb Limited",
        _M,
        "ACE renamed Chubb after the acquisition; date approximate",
    ),
    Event(
        date(2017, 7, 7),
        "add",
        "BHGE",
        "",
        "Baker Hughes, a GE company",
        _M,
        "Wikipedia lists this addition under BKR, the ticker taken in 2019",
    ),
    Event(
        date(2019, 10, 18),
        "rename",
        "BHGE",
        "BKR",
        "Baker Hughes",
        _M,
        "BHGE changed ticker to BKR",
    ),
    Event(
        date(2017, 12, 5),
        "rename",
        "DLPH",
        "APTV",
        "Aptiv",
        _M,
        "Delphi Automotive renamed Aptiv after spinning off Delphi Technologies",
    ),
    Event(
        date(2019, 1, 2),
        "rename",
        "KORS",
        "CPRI",
        "Capri Holdings",
        _M,
        "Michael Kors Holdings renamed Capri Holdings",
    ),
    # Replacements missing from Wikipedia's table; dates from the snapshots.
    Event(
        date(2010, 2, 8),
        "remove",
        "ACS",
        "",
        "Affiliated Computer Services",
        _M,
        "acquired by Xerox; missing from Wikipedia's table",
    ),
    Event(
        date(2010, 2, 8),
        "add",
        "URBN",
        "",
        "Urban Outfitters",
        _M,
        "replaced ACS; missing from Wikipedia's table",
    ),
    Event(
        date(2010, 2, 16),
        "remove",
        "BNI",
        "",
        "Burlington Northern Santa Fe",
        _M,
        "acquired by Berkshire Hathaway; missing from Wikipedia's table",
    ),
    Event(
        date(2010, 2, 16),
        "add",
        "BRK.B",
        "",
        "Berkshire Hathaway",
        _M,
        "replaced BNI; missing from Wikipedia's table",
    ),
    Event(
        date(2010, 3, 1),
        "remove",
        "PBG",
        "",
        "Pepsi Bottling Group",
        _M,
        "acquired by PepsiCo; missing from Wikipedia's table",
    ),
    Event(
        date(2010, 3, 1),
        "add",
        "DISCA",
        "",
        "Discovery Communications",
        _M,
        "replaced PBG; missing from Wikipedia's table",
    ),
    Event(
        date(2010, 3, 15),
        "remove",
        "BDK",
        "",
        "Black & Decker",
        _M,
        "merged into Stanley Works; missing from Wikipedia's table",
    ),
    Event(
        date(2010, 3, 15),
        "add",
        "OKE",
        "",
        "ONEOK",
        _M,
        "replaced BDK; missing from Wikipedia's table",
    ),
    Event(date(2011, 1, 18), "remove", "QLGC", "", "QLogic", _M, "missing from Wikipedia's table"),
    Event(
        date(2011, 1, 18),
        "add",
        "NE",
        "",
        "Noble Corporation",
        _M,
        "replaced QLGC; missing from Wikipedia's table",
    ),
    Event(
        date(2019, 7, 1),
        "rename",
        "HRS",
        "LHX",
        "L3Harris Technologies",
        _M,
        "Harris renamed L3Harris after merging with L3",
    ),
    Event(
        date(2013, 7, 1),
        "rename",
        "NWSA",
        "FOXA",
        "21st Century Fox",
        _M,
        "the old News Corp renamed 21st Century Fox when it spun off the new News Corp",
    ),
    Event(
        date(2013, 7, 1),
        "add",
        "NWSA",
        "",
        "News Corp",
        _M,
        "the new News Corp took the NWSA ticker; Wikipedia names this row 21st Century Fox",
    ),
    Event(
        date(2013, 1, 24),
        "rename",
        "WPI",
        "ACT",
        "Actavis",
        _M,
        "Watson Pharmaceuticals renamed Actavis",
    ),
    Event(
        date(2015, 6, 15),
        "rename",
        "ACT",
        "AGN",
        "Allergan plc",
        _M,
        "Actavis renamed Allergan after acquiring the old Allergan (AGN, removed 2015-03-23)",
    ),
    Event(
        date(2011, 2, 28),
        "rename",
        "JOYG",
        "JOY",
        "Joy Global",
        _M,
        "Wikipedia adds Joy Global as JOYG and removes it as JOY; the exact date of the "
        "ticker change is not verified, so this date is a label-only approximation",
    ),
    Event(
        date(2020, 3, 3),
        "rename",
        "IR",
        "TT",
        "Trane Technologies",
        _M,
        "Ingersoll-Rand plc renamed Trane Technologies, and the IR ticker passed to the "
        "former Gardner Denver, added the same day",
    ),
]
# Auto-inferred renames are rejected if a Wikipedia event touches either ticker this close.
NEAR_WIKI_DAYS = 45
# Wikipedia and snapshot dates for the same change are reconciled when this close.
RECONCILE_DAYS = 7
# Wikipedia change rows known to be wrong, as (date, action, ticker), each with a reason.
DROP_WIKI: dict[tuple[date, str, str], str] = {
    (date(2014, 4, 3), "add", "GOOGL"): "a share-class split, replaced by manual events",
    (date(2010, 7, 14), "add", "CB"): "this was ACE; replaced by a manual add of ACE",
    (date(2016, 1, 19), "remove", "ACE"): "this was the old Chubb (CB); replaced manually",
    (date(2017, 7, 7), "add", "BKR"): "this was BHGE; replaced by a manual add of BHGE",
    (date(2016, 4, 8), "add", "UA.C"): "class C traded as UA; replaced by manual events",
    (date(2013, 7, 1), "add", "NWSA"): "misnamed; replaced by manual events",
}


@dataclass(frozen=True)
class Anchor:
    ticker: str
    name: str
    cik: str


def download(cache: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    for name, url in SOURCES.items():
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=60) as resp:
            (cache / name).write_bytes(resp.read())
        print(f"downloaded {name}")


def _clean(cell: str) -> str:
    cell = re.sub(r"<ref[^>]*/>", "", cell)
    cell = re.sub(r"<ref.*?</ref>", "", cell, flags=re.S)
    cell = re.sub(r"<ref.*", "", cell, flags=re.S)
    cell = re.sub(r"<!--.*?-->", "", cell, flags=re.S)
    cell = re.sub(r"\{\{(?:NyseSymbol|NasdaqSymbol|BZX link)\|([^}|]+)[^}]*\}\}", r"\1", cell)
    cell = re.sub(r"\[\[(?:[^]|]*\|)?([^]]*)\]\]", r"\1", cell)
    return cell.strip()


def _wiki_rows(text: str, table_id: str) -> list[list[str]]:
    start = text.index(f'id="{table_id}"')
    end = text.index("\n|}", start)
    rows = []
    for chunk in text[start:end].split("\n|-")[1:]:
        if chunk.lstrip().startswith("!"):
            continue
        cells: list[str] = []
        for line in chunk.split("\n"):
            if not line.startswith("|"):
                if cells:  # continuation of a multi-line cell
                    cells[-1] += "\n" + line
                continue
            line = line[2:] if line.startswith("||") else line[1:]
            cells.extend(line.split("||"))
        if cells:
            rows.append([_clean(c) for c in cells])
    return rows


def _ticker(cell: str) -> str:
    m = TICKER.match(cell.strip())
    return m.group(0) if m else ""


def parse_anchor(text: str) -> list[Anchor]:
    out = []
    for r in _wiki_rows(text, "constituents"):
        out.append(Anchor(ticker=_ticker(r[0]), name=r[1], cik=r[6].strip().zfill(10)))
    if len({a.ticker for a in out}) != len(out):
        raise SystemExit("duplicate tickers in the current list")
    return out


def parse_changes(text: str) -> list[Event]:
    events = []
    for r in _wiki_rows(text, "changes"):
        try:
            d = datetime.strptime(r[0].strip(), "%B %d, %Y").replace(tzinfo=UTC).date()
        except ValueError:
            raise SystemExit(f"unparseable change date: {r[:5]}") from None
        if d < UNIVERSE_START:
            continue
        add, rem = _ticker(r[1]), _ticker(r[3])
        if add and (d, "add", add) not in DROP_WIKI:
            events.append(Event(d, "add", add, "", r[2], "wikipedia", ""))
        if rem and (d, "remove", rem) not in DROP_WIKI:
            events.append(Event(d, "remove", rem, "", r[4], "wikipedia", ""))
    return events


def parse_snapshots(path: Path) -> list[tuple[date, frozenset[str]]]:
    csv.field_size_limit(10**9)
    snaps = []
    with path.open(newline="") as f:
        for row in csv.DictReader(f):
            d = date.fromisoformat(row["date"])
            snaps.append((d, frozenset(row["tickers"].split(","))))
    snaps.sort()
    return snaps


def reconcile_dates(events: list[Event], snaps: list[tuple[date, frozenset[str]]]) -> list[Event]:
    """Wikipedia sometimes dates a change on the last trading day before it took effect.
    Where the snapshots record the same addition or removal within RECONCILE_DAYS, use the
    snapshot date, which follows S&P's 'effective before the open' convention."""
    seen: dict[tuple[str, str], list[date]] = defaultdict(list)
    for (_, s0), (d1, s1) in itertools.pairwise(snaps):
        for t in s1 - s0:
            seen[("add", t)].append(d1)
        for t in s0 - s1:
            seen[("remove", t)].append(d1)
    out = []
    for e in events:
        if e.source != "wikipedia" or e.action == "rename":
            out.append(e)
            continue
        near = [d for d in seen[(e.action, e.ticker)] if abs((d - e.date).days) <= RECONCILE_DAYS]
        if len(near) == 1 and near[0] != e.date:
            e = Event(
                near[0],
                e.action,
                e.ticker,
                e.new_ticker,
                e.name,
                e.source,
                f"date from the snapshots; Wikipedia gives {e.date.isoformat()}",
            )
        out.append(e)
    return out


def disagreements(
    anchor: frozenset[str], events: list[Event], snaps: list[tuple[date, frozenset[str]]]
) -> dict[tuple[str, str], list[date]]:
    """Tickers on which the rebuilt membership and each snapshot disagree, with the
    snapshot dates of each disagreement in ascending order. One backward pass."""
    runs: dict[tuple[str, str], list[date]] = defaultdict(list)
    pending = sorted(events, key=Event.sort_key, reverse=True)
    members = set(anchor)
    i = 0
    for d, s in reversed(snaps):
        if d < UNIVERSE_START:
            break
        while i < len(pending) and pending[i].date > d:
            undo(members, pending[i], strict=False)
            i += 1
        for t in members - s:
            runs[("ours", t)].append(d)
        for t in s - members:
            runs[("theirs", t)].append(d)
    for ds in runs.values():
        ds.reverse()
    return runs


def infer_renames(
    anchor: frozenset[str], events: list[Event], snaps: list[tuple[date, frozenset[str]]]
) -> list[Event]:
    """Pair disagreement runs that end on the same snapshot: the snapshot's ticker was
    renamed to ours on the next snapshot date. Repeat until nothing new pairs up."""
    dates = [d for d, _ in snaps]
    found: list[Event] = []
    seen: set[tuple[date, str, str]] = set()
    wiki_touch: dict[str, list[date]] = defaultdict(list)
    for e in events:
        wiki_touch[e.ticker].append(e.date)
        if e.new_ticker:
            wiki_touch[e.new_ticker].append(e.date)

    def near_wiki(t: str, d: date) -> bool:
        return any(abs((w - d).days) <= NEAR_WIKI_DAYS for w in wiki_touch[t])

    for _ in range(500):
        runs = disagreements(anchor, events + found, snaps)
        by_end: dict[date, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        for (side, t), ds in runs.items():
            by_end[ds[-1]][side].append(t)
        new = []
        for end, sides in sorted(by_end.items()):
            if len(sides["ours"]) == 1 and len(sides["theirs"]) == 1:
                ours_run = runs[("ours", sides["ours"][0])]
                theirs_run = runs[("theirs", sides["theirs"][0])]
                # A pure rename: the snapshot holds the old ticker over a contiguous stretch
                # that ends where ours (holding the new one) ends. Ours may start earlier when
                # the addition was recorded under the old ticker.
                if ours_run[-len(theirs_run) :] != theirs_run:
                    continue
                lo = dates.index(theirs_run[0])
                if dates[lo : lo + len(theirs_run)] != theirs_run:
                    continue
                i = dates.index(end)
                if i + 1 == len(dates):
                    continue  # runs to the end of the snapshots: not a rename
                eff = dates[i + 1]
                key = (eff, sides["theirs"][0], sides["ours"][0])
                if key in seen or near_wiki(key[1], eff) or near_wiki(key[2], eff):
                    continue
                seen.add(key)
                new.append(
                    Event(
                        eff,
                        "rename",
                        key[1],
                        key[2],
                        "",
                        "fja05680",
                        "ticker change inferred from snapshots",
                    )
                )
        if not new:
            return found
        found.extend(new)
    raise SystemExit("rename inference did not settle")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, default=REPO / "data" / "raw" / "sp500")
    ap.add_argument("--download", action="store_true")
    ap.add_argument("--anchor-date", type=date.fromisoformat, required=True)
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    if args.download:
        download(args.cache)

    anchor_rows = parse_anchor((args.cache / "current.wikitext").read_text(encoding="utf-8"))
    anchor = frozenset(a.ticker for a in anchor_rows)
    events = parse_changes((args.cache / "history.wikitext").read_text(encoding="utf-8"))
    events = [e for e in events if e.date <= args.anchor_date] + MANUAL_EVENTS
    snaps = parse_snapshots(args.cache / "snapshots.csv")
    events = reconcile_dates(events, snaps)
    moved = sum(1 for e in events if e.note.startswith("date from the snapshots"))
    print(f"{moved} Wikipedia dates moved to the snapshot date")

    renames = infer_renames(anchor, events, snaps)
    events = sorted(events + renames, key=Event.sort_key)
    print(
        f"anchor {args.anchor_date}: {len(anchor)} tickers; {len(events)} events "
        f"({len(renames)} inferred renames)"
    )

    runs = disagreements(anchor, events, snaps)
    checked = [d for d, _ in snaps if d >= UNIVERSE_START]
    bad_dates = {d for ds in runs.values() for d in ds}
    per_date: dict[date, list[int]] = defaultdict(lambda: [0, 0])
    for (side, _t), ds in runs.items():
        for d in ds:
            per_date[d][0 if side == "ours" else 1] += 1
    count_bad = sorted(d for d, (o, t) in per_date.items() if o != t)
    print(
        f"cross-check: {len(checked) - len(bad_dates)}/{len(checked)} snapshot dates agree "
        f"exactly; {len(checked) - len(count_bad)}/{len(checked)} agree on the member count"
    )
    for (side, ticker), ds in sorted(runs.items(), key=lambda kv: kv[1][0]):
        print(f"  {side:6} {ticker:7} {ds[0]} .. {ds[-1]} ({len(ds)} snapshots)")

    problems = []
    members = set(anchor)
    for e in sorted(events, key=Event.sort_key, reverse=True):
        try:
            undo(members, e, strict=True)
        except MembershipError as err:
            problems.append(str(err))
            undo(members, e, strict=False)
    if problems:
        print(f"{len(problems)} inconsistent events:")
        for p in problems:
            print("  " + p)
        raise SystemExit(1)
    start = apply_backward(anchor, events, UNIVERSE_START, strict=True)
    replay_forward(start, events, UNIVERSE_START, anchor)  # raises on any inconsistency

    if args.write:
        out = REPO / "praxis" / "data"
        with (out / "sp500_anchor.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(["anchor_date", "ticker", "name", "cik"])
            for a in sorted(anchor_rows, key=lambda a: a.ticker):
                w.writerow([args.anchor_date.isoformat(), a.ticker, a.name, a.cik])
        with (out / "sp500_changes.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(["date", "action", "ticker", "new_ticker", "name", "source", "note"])
            for e in events:
                w.writerow(
                    [e.date.isoformat(), e.action, e.ticker, e.new_ticker, e.name, e.source, e.note]
                )
        print("wrote praxis/data/sp500_anchor.csv and sp500_changes.csv")


if __name__ == "__main__":
    main()
