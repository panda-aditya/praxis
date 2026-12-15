"""Point-in-time S&P 500 membership.

Membership is rebuilt from an anchor list (the constituents on ``anchor_date``) and a
dated log of additions, removals and ticker renames, walking backwards from the anchor.
An event dated ``d`` is in effect from the open of ``d``: a stock added on ``d`` is a
member on ``d`` and not on the session before.

Tickers are the ones in use on the date asked about. A renamed stock keeps its membership
and changes label on the rename date; ``latest_ticker`` follows a ticker through later
renames. Ticker reuse by an unrelated company is possible across years, so the ticker
alone is not a permanent identity.

Membership is only defined between ``UNIVERSE_START`` and the anchor date. Asking outside
that range raises instead of guessing.
"""

from __future__ import annotations

import bisect
import csv
import datetime as dt
import io
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from importlib import resources
from typing import Literal

UNIVERSE_START = date(2010, 1, 1)

Action = Literal["add", "remove", "rename"]
_ORDER: dict[str, int] = {"remove": 0, "rename": 1, "add": 2}


class MembershipError(ValueError):
    """The change log is inconsistent with the membership it is applied to."""


class OutOfRangeError(ValueError):
    """Membership was asked for a date the data does not cover."""


@dataclass(frozen=True)
class Event:
    date: dt.date
    action: Action
    ticker: str
    new_ticker: str  # only for renames
    name: str
    source: str
    note: str

    def sort_key(self) -> tuple[dt.date, int, str]:
        return (self.date, _ORDER[self.action], self.ticker)


def undo(members: set[str], e: Event, strict: bool) -> None:
    if e.action == "add":
        if e.ticker not in members:
            if strict:
                raise MembershipError(f"undo add: {e.ticker} not a member before {e.date}")
            return
        members.discard(e.ticker)
    elif e.action == "remove":
        if e.ticker in members:
            if strict:
                raise MembershipError(f"undo remove: {e.ticker} already a member on {e.date}")
            return
        members.add(e.ticker)
    else:
        if e.new_ticker not in members or e.ticker in members:
            if strict:
                raise MembershipError(f"undo rename {e.ticker}->{e.new_ticker} on {e.date}")
            return
        members.discard(e.new_ticker)
        members.add(e.ticker)


def _apply(members: set[str], e: Event) -> None:
    if e.action == "add":
        if e.ticker in members:
            raise MembershipError(f"add: {e.ticker} already a member on {e.date}")
        members.add(e.ticker)
    elif e.action == "remove":
        if e.ticker not in members:
            raise MembershipError(f"remove: {e.ticker} not a member on {e.date}")
        members.discard(e.ticker)
    else:
        if e.ticker not in members or e.new_ticker in members:
            raise MembershipError(f"rename {e.ticker}->{e.new_ticker} invalid on {e.date}")
        members.discard(e.ticker)
        members.add(e.new_ticker)


def apply_backward(
    anchor: Iterable[str], events: Sequence[Event], on: date, *, strict: bool = True
) -> frozenset[str]:
    """Membership on ``on``: start from the anchor and undo every event dated after ``on``."""
    members = set(anchor)
    for e in sorted((e for e in events if e.date > on), key=Event.sort_key, reverse=True):
        undo(members, e, strict)
    return frozenset(members)


def replay_forward(
    start: Iterable[str], events: Sequence[Event], start_date: date, anchor: Iterable[str]
) -> None:
    """Replay every event after ``start_date`` strictly and check it ends at the anchor."""
    members = set(start)
    for e in sorted((e for e in events if e.date > start_date), key=Event.sort_key):
        _apply(members, e)
    if members != set(anchor):
        extra, missing = sorted(members - set(anchor)), sorted(set(anchor) - members)
        raise MembershipError(f"replay does not reach the anchor: extra {extra}, missing {missing}")


@dataclass(frozen=True)
class Constituent:
    ticker: str
    name: str
    cik: str


@dataclass(frozen=True)
class Spell:
    """One unbroken stretch of index membership under one ticker.

    In effect from ``start`` (inclusive) until ``end`` (exclusive), or still a member at the
    anchor date when ``end`` is None. ``renamed_to`` is set when the spell ended because
    the same company changed ticker, rather than leaving the index.
    """

    ticker: str
    start: date
    end: date | None
    renamed_to: str | None = None

    def covers(self, on: date) -> bool:
        return self.start <= on and (self.end is None or on < self.end)


# Written by jobs/confirm_membership.py when the index changed in a way the stored files
# do not hold yet; removed once a reviewed update covers it.
UNVERIFIED_FILE = "sp500_unverified.csv"


class Universe:
    """Point-in-time S&P 500 membership between ``UNIVERSE_START`` and the anchor date."""

    def __init__(
        self,
        anchor: Sequence[Constituent],
        anchor_date: date,
        events: Sequence[Event],
        unverified_from: date | None = None,
    ):
        self.anchor_date = anchor_date
        # The first date the stored membership is known to be possibly wrong: the weekly
        # check found a change it cannot apply alone. ``load`` drops it once the reviewed
        # anchor reaches it; a carried-forward anchor keeps it.
        self.unverified_from = unverified_from
        self.anchor = tuple(anchor)
        self.events = tuple(sorted(events, key=Event.sort_key))
        self._renames: dict[date, list[tuple[str, str]]] = {}
        for e in self.events:
            if e.action == "rename":
                self._renames.setdefault(e.date, []).append((e.ticker, e.new_ticker))
        if any(e.date > anchor_date for e in self.events):
            raise MembershipError("events dated after the anchor date")
        tickers = frozenset(c.ticker for c in anchor)
        start = apply_backward(tickers, self.events, UNIVERSE_START, strict=True)
        replay_forward(start, self.events, UNIVERSE_START, tickers)

        # Membership in effect from each change date onward.
        self._dates: list[date] = [UNIVERSE_START]
        self._sets: list[frozenset[str]] = [start]
        members = set(start)
        for e in self.events:
            if e.date <= UNIVERSE_START:
                continue
            _apply(members, e)
            if self._dates[-1] == e.date:
                self._sets[-1] = frozenset(members)
            else:
                self._dates.append(e.date)
                self._sets.append(frozenset(members))

    @classmethod
    def load(cls) -> Universe:
        """Load the packaged S&P 500 data."""
        data = resources.files("praxis") / "data"
        rows = list(csv.DictReader(io.StringIO((data / "sp500_anchor.csv").read_text("utf-8"))))
        anchor_dates = {r["anchor_date"] for r in rows}
        if len(anchor_dates) != 1:
            raise MembershipError(f"expected one anchor date, got {sorted(anchor_dates)}")
        anchor = [Constituent(r["ticker"], r["name"], r["cik"]) for r in rows]
        changes = (data / "sp500_changes.csv").read_text("utf-8")
        events = [_event(r) for r in csv.DictReader(io.StringIO(changes))]
        pending = data / UNVERIFIED_FILE
        unverified = None
        if pending.is_file():
            pending_rows = csv.DictReader(io.StringIO(pending.read_text("utf-8")))
            unverified = min(
                (date.fromisoformat(r["from_date"]) for r in pending_rows), default=None
            )
        anchor_date = date.fromisoformat(anchor_dates.pop())
        if unverified is not None and unverified <= anchor_date:
            unverified = None  # the reviewed files cover it
        return cls(anchor, anchor_date, events, unverified)

    def carried_forward(self, on: date, max_days: int = 35) -> Universe:
        """This membership assumed unchanged from the anchor date to ``on``, for live
        runs after the data was last rebuilt. Refuses to stretch more than ``max_days``:
        index changes since then would be missed, so the data must be rebuilt."""
        if on <= self.anchor_date:
            return self
        if (on - self.anchor_date).days > max_days:
            raise OutOfRangeError(
                f"membership data ends {self.anchor_date}, more than {max_days} days before "
                f"{on}: rebuild it with jobs/build_sp500_universe.py"
            )
        return Universe(self.anchor, on, self.events, self.unverified_from)

    def check_verified(self, on: date) -> None:
        """Refuse a decision on or after a membership change the weekly check found and
        the stored files do not yet hold: the index's members that day are not known."""
        if self.unverified_from is not None and on >= self.unverified_from:
            raise OutOfRangeError(
                f"the S&P 500 membership changed from {self.unverified_from} and the "
                f"membership files are not yet updated (praxis/data/{UNVERIFIED_FILE}); "
                f"no decision on {on} until they are"
            )

    def _check(self, on: date) -> None:
        if not UNIVERSE_START <= on <= self.anchor_date:
            raise OutOfRangeError(
                f"{on} is outside the covered range {UNIVERSE_START}..{self.anchor_date}"
            )

    def members(self, on: date) -> frozenset[str]:
        """Tickers in the index on ``on`` (changes dated ``on`` already in effect)."""
        self._check(on)
        return self._sets[bisect.bisect_right(self._dates, on) - 1]

    def is_member(self, ticker: str, on: date) -> bool:
        return ticker in self.members(on)

    def latest_ticker(self, ticker: str, on: date, until: date | None = None) -> str:
        """The ticker the stock trading as ``ticker`` on ``on`` was later renamed to, if any
        (only renames dated on or before ``until``, when given, which are the ones known then)."""
        self._check(on)
        for e in sorted(self.events, key=lambda e: e.date):
            if until is not None and e.date > until:
                break
            if e.action == "rename" and e.date > on and e.ticker == ticker:
                ticker = e.new_ticker
        return ticker

    def ticker_history(
        self, ticker: str, start: date, end: date, known_on: date
    ) -> list[tuple[str, date, date]]:
        """The tickers the stock known as ``ticker`` on ``known_on`` traded under over
        ``start..end``, as (ticker, first date, last date), oldest first: earlier tickers
        before each rename into ``ticker``. Only renames dated on or before ``known_on``
        are followed, since later ones are not yet known.

        History stops where an earlier company renamed away from a ticker (Ingersoll-Rand
        became Trane Technologies and the IR ticker passed to the new Ingersoll Rand): what
        traded under the ticker before that date was another company."""
        # Walk back from ``known_on``, not from ``end``: a rename after ``end`` still says
        # which ticker the stock had then (asked in June 2020 for February, Trane is IR),
        # and a company leaving the ticker after ``end`` means the window predates this
        # stock (the new Ingersoll Rand has no February 2020 history).
        pieces: list[tuple[str, date, date]] = []
        current, hi = ticker, end
        for e in sorted(self.events, key=lambda e: e.date, reverse=True):
            if e.action != "rename" or e.date > known_on:
                continue
            if e.ticker == current and e.new_ticker != current:
                # Before ``e.date`` the ticker was another company's.
                if e.date > hi:
                    return pieces[::-1]
                if e.date > start:
                    pieces.append((current, e.date, hi))
                    return pieces[::-1]
                break
            if e.new_ticker != current:
                continue
            if e.date > hi:
                current = e.ticker
                continue
            if e.date <= start:
                break
            pieces.append((current, e.date, hi))
            hi = e.date - dt.timedelta(days=1)
            current = e.ticker
        pieces.append((current, start, hi))
        return pieces[::-1]

    def history_tickers(
        self, tickers: Iterable[str], start: date, end: date, known_on: date
    ) -> set[str]:
        """``tickers`` and every earlier ticker their stocks traded under in ``start..end``
        (Jefferies' history under LUK): what a loader must read for their lookbacks."""
        out: set[str] = set()
        for t in tickers:
            out.add(t)
            out.update(piece for piece, _, _ in self.ticker_history(t, start, end, known_on))
        return out

    def renames_on(self, on: date) -> list[tuple[str, str]]:
        """(old ticker, new ticker) for each ticker change that takes effect on ``on``."""
        return list(self._renames.get(on, ()))

    def change_dates(self) -> tuple[date, ...]:
        return tuple(self._dates[1:])

    def spells(self) -> list[Spell]:
        """Every membership spell since ``UNIVERSE_START``, ordered by start and ticker.

        Built by replaying events, not by comparing member sets, so a ticker that leaves and
        is taken over by a renamed member on the same day gives two spells.
        """
        open_: dict[str, date] = {t: UNIVERSE_START for t in self._sets[0]}
        out: list[Spell] = []
        for e in self.events:
            if e.date <= UNIVERSE_START:
                continue
            if e.action == "add":
                open_[e.ticker] = e.date
                continue
            out.append(
                Spell(
                    e.ticker,
                    open_.pop(e.ticker),
                    e.date,
                    e.new_ticker if e.action == "rename" else None,
                )
            )
            if e.action == "rename":
                open_[e.new_ticker] = e.date
        out.extend(Spell(t, start, None) for t, start in open_.items())
        return sorted(out, key=lambda sp: (sp.start, sp.ticker))

    def companies(self) -> list[tuple[Spell, ...]]:
        """Spells joined into companies through ticker changes, oldest spell first."""
        spells = self.spells()
        by_start = {(sp.ticker, sp.start): sp for sp in spells}
        continued = {
            (sp.renamed_to, sp.end) for sp in spells if sp.renamed_to is not None and sp.end
        }
        chains: list[tuple[Spell, ...]] = []
        for sp in spells:
            if (sp.ticker, sp.start) in continued:
                continue  # picked up from the spell it continues
            chain = [sp]
            while chain[-1].renamed_to is not None and chain[-1].end is not None:
                nxt = by_start.get((chain[-1].renamed_to, chain[-1].end))
                if nxt is None:
                    break
                chain.append(nxt)
            chains.append(tuple(chain))
        return chains


def _event(row: dict[str, str]) -> Event:
    action = row["action"]
    if action not in _ORDER:
        raise MembershipError(f"unknown action {action!r}")
    return Event(
        date=date.fromisoformat(row["date"]),
        action=action,  # type: ignore[arg-type]
        ticker=row["ticker"],
        new_ticker=row["new_ticker"],
        name=row["name"],
        source=row["source"],
        note=row["note"],
    )


@dataclass(frozen=True)
class CikSpan:
    """The SEC registrant describing ``ticker`` from ``start`` until ``end`` (exclusive)."""

    ticker: str
    start: date
    end: date | None
    cik: str | None  # None where no registrant was matched


class CikMap:
    """Which SEC registrant (CIK) a member ticker refers to on a given date.

    Tickers are reused (``Q`` was Qwest, then Quintiles IMS, then Qnity), and companies
    re-register under new holding companies, so the mapping is by ticker *and* date.
    """

    def __init__(self, spans: Iterable[CikSpan]):
        self._by_ticker: dict[str, list[CikSpan]] = {}
        for s in sorted(spans, key=lambda s: (s.ticker, s.start)):
            self._by_ticker.setdefault(s.ticker, []).append(s)

    @classmethod
    def load(cls) -> CikMap:
        path = resources.files("praxis") / "data" / "sp500_cik.csv"
        if not path.is_file():
            raise FileNotFoundError(
                "praxis/data/sp500_cik.csv is missing: build it with "
                "`python jobs/build_sp500_ciks.py --write`"
            )
        text = path.read_text("utf-8")
        return cls(
            CikSpan(
                r["ticker"],
                date.fromisoformat(r["start"]),
                date.fromisoformat(r["end"]) if r["end"] else None,
                r["cik"] or None,
            )
            for r in csv.DictReader(io.StringIO(text))
        )

    def cik(self, ticker: str, on: date) -> str | None:
        for s in self._by_ticker.get(ticker, []):
            if s.start <= on and (s.end is None or on < s.end):
                return s.cik
        return None

    def ciks(self, start: date | None = None, end: date | None = None) -> set[str]:
        """Every registrant, or those mapped to a member at some point in [start, end]."""
        return {
            s.cik
            for spans in self._by_ticker.values()
            for s in spans
            if s.cik
            and (start is None or s.end is None or s.end > start)
            and (end is None or s.start <= end)
        }
