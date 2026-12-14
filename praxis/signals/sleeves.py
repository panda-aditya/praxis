"""P12a's four signal families (sleeves), as pre-declared in the plan.

Each sleeve is called at a decision with the point-in-time view and the members to score,
and returns z-scores across the stocks it can score (standardised as a family). Data it
needs beyond the view (quarterly figures, filings, results releases, filing text) is built
once with each value's ``available_at`` and read only as known at the time it is about.
A cross-section from an earlier date (a past month's quality ranks, a past event's
reaction and its sector's reference reactions) is computed with the membership, issuer
identities, sectors and figures known at that date's close, so a later index change or
filing can never rewrite it.

1. **Quality and cash conversion** (``quality``): at each month end, from the last four
   consecutive quarters known, three ratios to average total assets: TTM gross profit,
   TTM net income, and TTM operating cash flow minus net income. Each is ranked within its
   FF12 sector among the stocks that have it. Non-financials score the mean of their
   ranks, needing the net income rank and at least one other; financials score their net
   income rank. The family score is the mean of the issuer's three most recent month-end
   scores, all three needed.
2. **Accounting revision** (``revision``): at each original 10-Q or 10-K, the quarter's net
   income change on the same quarter a year earlier, both as reported in that filing, over
   total assets a year earlier (``praxis.quarters.revisions``); ranked within FF12, used for
   63 sessions (the filing's usable session and the 62 after it) or until the company's
   next original filing, whichever is first.
3. **Earnings-event drift** (``drift``): for each issuer-quarter's first results 8-K, the
   reaction is the issuer's total return on the session it became usable (from the close
   before acceptance to the first close after it) minus the equal-weighted return of the
   other issuers in its FF12 sector that session; it is ranked against the same sector's
   reactions over the previous 252 sessions (at least 30). The event is entered at the
   next opening auction and held for 21 sessions: it scores from its usable close until
   the decision 21 sessions later. A stronger reaction predicts continuation.
4. **Risk Factors stability** (``risk_factor_stability``): P11's signal
   (``praxis.text.signals``), ranked within FF12. Higher, a more stable filing, is better.

Implementation notes, fixed before any sleeve ran:

- Ranks within FF12 are ``praxis.signals.factors.rank`` within each sector; a stock whose
  sector is unknown at the time is not scored.
- An issuer-quarter is the fiscal quarter a results 8-K reports: the latest quarter end at
  least 10 days before it, projected forward from the report date of the issuer's latest
  original 10-Q or 10-K known at the time (by calendar quarter for month-end fiscal
  calendars, by 13 weeks otherwise). An 8-K is left out as ambiguous when a newer quarter
  end falls within the 10 days before it, when the quarter end is more than 100 days
  before it, or when no periodic filing is known yet. Of each issuer-quarter's results
  8-Ks only the first counts; if that first one has no EDGAR acceptance time, the whole
  issuer-quarter is left out (none were found in the ingest).
- An issuer's return is the mean over its share classes in the index; its sector
  benchmark leaves out every class of the issuer and needs at least one other issuer.
  All of an issuer's classes get its score.
- Drift trades between monthly rebalances: the strategy re-optimises at the close where an
  event that scores becomes usable and at the close 21 sessions later, with the other
  inputs and the risk model held at their latest month-end values, the members and tickers
  as of the event close, and departed members sold (``praxis.portfolio.strategy``). An
  event that does not score (not a member, no sector peers, too few reference reactions)
  triggers nothing.
- Each reaction is read from a view fixed at its own close, so the decision that first
  asks for it cannot change it.
- The revision's total assets a year earlier are the balance at the end of the year-earlier
  quarter itself: the filing's own figure where it states one, otherwise the balance as
  first reported, known at the filing; it must be positive. A 10-K's year-earlier fourth
  quarter is used only where the 10-K states that year as first reported (the nine months
  it is reduced by were reported on that basis). A filing that does not give both quarters
  scores nothing but still ends the previous filing's signal.
- Average assets are the balances at the TTM's last quarter end and at the end of the
  quarter before its first, so exactly four quarters apart.
"""

from __future__ import annotations

import bisect
from calendar import monthrange
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from praxis import calendar
from praxis.backtest.pit import PointInTime, PriceSource
from praxis.ingest.sec_events import Release
from praxis.quarters import ORIGINAL_FORMS, Quarters, Revision
from praxis.sectors import SectorHistory
from praxis.signals.factors import rank, zscore
from praxis.store.facts import Filing
from praxis.text.signals import SIGNALS, TextHistory, text_factor
from praxis.universe import CikMap, Universe

Sleeve = Callable[[PointInTime, Sequence[str]], dict[str, float]]

FINANCIALS = "Money"
REVISION_SESSIONS = 63
DRIFT_HOLD = 21
DRIFT_LOOKBACK = 252
DRIFT_MIN_EVENTS = 30


def sector_rank(raw: Mapping[str, float], sectors: Mapping[str, str | None]) -> dict[str, float]:
    """Ranks in [-0.5, 0.5] within each known sector; unknown sectors are left out."""
    groups: dict[str, dict[str, float]] = defaultdict(dict)
    for t, v in raw.items():
        s = sectors.get(t)
        if s is not None:
            groups[s][t] = v
    out: dict[str, float] = {}
    for g in groups.values():
        out.update(rank(g))
    return out


def _session_of(at: datetime) -> date:
    return at.astimezone(calendar.NEW_YORK).date()


def month_ends_back(session: date, n: int) -> list[date]:
    """``session`` and the last sessions of the ``n - 1`` months before it."""
    out = [session]
    d = session
    for _ in range(n - 1):
        d = calendar.session_on_or_before(d.replace(day=1) - timedelta(days=1))
        out.append(d)
    return out


class Sessions:
    """Session arithmetic over a fixed span, by index."""

    def __init__(self, start: date, end: date):
        self.days = calendar.sessions(start, end)
        self.index = {d: i for i, d in enumerate(self.days)}

    def add(self, d: date, n: int) -> date | None:
        i = self.index[d] + n
        return self.days[i] if 0 <= i < len(self.days) else None

    def between(self, a: date, b: date) -> int:
        """Sessions from ``a`` to ``b`` (0 when equal)."""
        return self.index[b] - self.index[a]


SESSIONS = Sessions(*calendar.covered())


@dataclass(frozen=True)
class Cross:
    """The index at one close: each member's issuer and sector as known then."""

    session: date
    cik: dict[str, str]
    sector: dict[str, str | None]


class History:
    """Past cross-sections, each as known at its own close."""

    def __init__(self, universe: Universe, ciks: CikMap, sectors: Mapping[str, SectorHistory]):
        self.universe = universe
        self.ciks = ciks
        self.sectors = sectors
        self._cache: dict[date, Cross] = {}

    def at(self, session: date) -> Cross:
        found = self._cache.get(session)
        if found is None:
            close = calendar.session_close(session)
            cik: dict[str, str] = {}
            sector: dict[str, str | None] = {}
            for t in sorted(self.universe.members(session)):
                c = self.ciks.cik(t, session)
                if c is None:
                    continue
                cik[t] = c
                h = self.sectors.get(c)
                sector[t] = h.sector(close) if h else None
            found = self._cache[session] = Cross(session, cik, sector)
        return found


# --- 1. quality --------------------------------------------------------------------------


class Quality:
    def __init__(self, quarters: Mapping[str, Quarters], history: History):
        self.quarters = quarters
        self.history = history
        self._months: dict[date, dict[str, float]] = {}  # month end -> cik -> score

    def month(self, m: date) -> dict[str, float]:
        """Each issuer's score at month end ``m``, as known at that close."""
        found = self._months.get(m)
        if found is not None:
            return found
        cross = self.history.at(m)
        at = calendar.session_close(m)
        by_cik: dict[str, str] = {}
        for t in sorted(cross.cik):
            by_cik.setdefault(cross.cik[t], t)  # one row per issuer, its first class
        gp: dict[str, float] = {}
        ni: dict[str, float] = {}
        acc: dict[str, float] = {}
        sectors: dict[str, str | None] = {}
        for cik, t in by_cik.items():
            q = self.quarters.get(cik)
            sectors[cik] = cross.sector.get(t)
            if q is None:
                continue
            n = q.ttm(q.net_income, at)
            g = q.ttm(q.gross_profit, at)
            c = q.ttm(q.operating_cash_flow, at)
            # Each ratio stands on its own: ranked among every issuer that has it.
            if n is not None and (avg := q.average_assets(n[1], n[2], at)) is not None:
                ni[cik] = n[0] / avg
            if g is not None and (avg := q.average_assets(g[1], g[2], at)) is not None:
                gp[cik] = g[0] / avg
            if (
                c is not None
                and n is not None
                and c[1:] == n[1:]
                and (avg := q.average_assets(c[1], c[2], at)) is not None
            ):
                acc[cik] = (c[0] - n[0]) / avg
        ni_r, gp_r, acc_r = (sector_rank(x, sectors) for x in (ni, gp, acc))
        out: dict[str, float] = {}
        for cik, v in ni_r.items():
            if sectors.get(cik) == FINANCIALS:
                out[cik] = v
                continue
            others = [r[cik] for r in (gp_r, acc_r) if cik in r]
            if others:
                out[cik] = (v + sum(others)) / (1 + len(others))
        self._months[m] = out
        return out

    def __call__(self, pit: PointInTime, tickers: Sequence[str]) -> dict[str, float]:
        months = [self.month(m) for m in month_ends_back(pit.session, 3)]
        cross = self.history.at(pit.session)
        raw: dict[str, float] = {}
        for t in tickers:
            cik = cross.cik.get(t)
            if cik is not None and all(cik in m for m in months):
                raw[t] = sum(m[cik] for m in months) / 3
        return zscore(raw)


# --- 2. accounting revision --------------------------------------------------------------


class RevisionSleeve:
    def __init__(self, events: Mapping[str, Sequence[Revision]], ciks: CikMap):
        self.events = {
            c: sorted(e, key=lambda r: (r.available_at, r.accepted_at, r.accn))
            for c, e in events.items()
        }
        self.times = {c: [r.available_at for r in e] for c, e in self.events.items()}
        self.ciks = ciks

    def __call__(self, pit: PointInTime, tickers: Sequence[str]) -> dict[str, float]:
        at = pit.decision_time
        raw: dict[str, float] = {}
        for t in tickers:
            cik = self.ciks.cik(t, pit.session)
            if cik is None or not self.times.get(cik):
                continue
            i = bisect.bisect_right(self.times[cik], at)
            if i == 0:
                continue
            ev = self.events[cik][i - 1]
            age = SESSIONS.between(_session_of(ev.available_at), pit.session)
            if ev.value is not None and age < REVISION_SESSIONS:
                raw[t] = ev.value
        return zscore(sector_rank(raw, {t: pit.sector(t) for t in raw}))


# --- 3. earnings-event drift -------------------------------------------------------------


@dataclass(frozen=True)
class Event:
    cik: str
    accn: str
    session: date  # the session whose close it became usable at


RESULTS_LAG = (10, 100)  # days from a fiscal quarter's end to its results 8-K


def _month_end(year: int, month: int) -> date:
    return date(year, month, monthrange(year, month)[1])


def _quarter_ends(last: date, until: date) -> list[date]:
    """``last`` and the fiscal quarter ends projected after it, up to ``until``."""
    out = [last]
    month_end = (last + timedelta(days=1)).day == 1
    k = 1
    while True:
        if month_end:
            m = last.month - 1 + 3 * k
            nxt = _month_end(last.year + m // 12, m % 12 + 1)
        else:
            nxt = last + timedelta(weeks=13 * k)
        if nxt > until:
            return out
        out.append(nxt)
        k += 1


def reported_quarter(release: datetime, report_dates: Sequence[date]) -> date | None:
    """The fiscal quarter end a results 8-K accepted at ``release`` reports, from the
    report dates of the issuer's periodic filings known then; None when ambiguous."""
    if not report_dates:
        return None
    day = _session_of(release)
    ends = _quarter_ends(max(report_dates), day)
    lo, hi = RESULTS_LAG
    if any(0 <= (day - e).days < lo for e in ends):
        return None
    eligible = [e for e in ends if (day - e).days >= lo]
    if not eligible or (day - eligible[-1]).days > hi:
        return None
    return eligible[-1]


def quarter_key(end: date) -> date:
    """The calendar month end nearest a fiscal quarter end: one key for a quarter whether
    its end was projected or reported (52/53-week calendars end a few days either side)."""
    before = date(end.year, end.month, 1) - timedelta(days=1)
    after = _month_end(end.year, end.month)
    return before if (end - before) < (after - end) else after


def issuer_quarter_events(
    releases: Iterable[Release], filings: Mapping[str, Sequence[Filing]]
) -> list[Event]:
    """Each issuer-quarter's first results 8-K, if it has an EDGAR acceptance time and no
    release of that quarter without one could have come first (filed the same day or
    earlier); otherwise the issuer-quarter is left out."""
    by_cik: dict[str, list[Release]] = defaultdict(list)
    for r in releases:
        by_cik[r.cik].append(r)
    out: list[Event] = []
    for cik, rels in by_cik.items():
        periodic = sorted(
            (f.accepted_at, f.report_date)
            for f in filings.get(cik, [])
            if f.form in ORIGINAL_FORMS and f.report_date is not None
        )
        times = [t for t, _ in periodic]
        quarters: dict[date, list[Release]] = defaultdict(list)
        for r in sorted(rels, key=lambda r: (r.accepted_at, r.accn)):
            known = [d for _, d in periodic[: bisect.bisect_left(times, r.accepted_at)]]
            q = reported_quarter(r.accepted_at, [d for d in known if d is not None])
            if q is not None:
                quarters[quarter_key(q)].append(r)
        for group in quarters.values():
            first = group[0]
            if first.acceptance_source != "edgar":
                continue
            day = _session_of(first.accepted_at)
            if any(
                r.acceptance_source != "edgar" and _session_of(r.accepted_at) <= day
                for r in group[1:]
            ):
                continue
            out.append(Event(cik, first.accn, _session_of(first.available_at)))
    return sorted(out, key=lambda e: (e.session, e.cik, e.accn))


class Drift:
    def __init__(self, events: Sequence[Event], history: History, market: PriceSource):
        self.history = history
        self.market = market
        self.by_session: dict[date, list[Event]] = defaultdict(list)
        self.by_exit: dict[date, list[Event]] = defaultdict(list)
        self.by_cik: dict[str, list[Event]] = defaultdict(list)
        for e in events:
            self.by_session[e.session].append(e)
            self.by_cik[e.cik].append(e)
            exit_ = SESSIONS.add(e.session, DRIFT_HOLD)
            if exit_ is not None:
                self.by_exit[exit_].append(e)
        self._returns: dict[date, dict[str, float]] = {}
        self._reactions: dict[date, dict[str, tuple[str, float]]] = {}  # cik -> (sector, x)
        self._scores: dict[tuple[str, date], float | None] = {}

    def changes_on(self, session: date, eligible: tuple[date, Sequence[str]] | None = None) -> bool:
        """Whether an issuer's drift score changes at this close: an event that scores
        becomes usable, or the event the issuer holds ends its hold here (the end of one
        already superseded by a newer scored event changes nothing). With ``eligible``
        (a decision date and its tickers), only issuers among those tickers count.
        Everything it reads is known at this close."""
        ciks: set[str] | None = None
        if eligible is not None:
            at, tickers = eligible
            cross = self.history.at(at).cik
            ciks = {cross[t] for t in tickers if t in cross}
        for e in self.by_session.get(session, []):
            if (ciks is None or e.cik in ciks) and self.score(e) is not None:
                return True
        before = calendar.previous_session(session)
        for e in self.by_exit.get(session, []):
            if ciks is not None and e.cik not in ciks:
                continue
            held = self.active(before, e.cik)
            if held is not None and held[0] == e:
                return True
        return False

    def _view(self, s: date) -> PointInTime:
        return PointInTime(s, self.history.universe, self.market)

    def _day_returns(self, s: date) -> dict[str, float]:
        """Each member's total return on session ``s``, as known at its close."""
        found = self._returns.get(s)
        if found is None:
            view = self._view(s)
            prev = calendar.previous_session(s)
            found = {}
            for t in self.history.at(s).cik:
                bars = view.bars(t, prev, s, "total")
                if len(bars) == 2 and bars[0].session == prev and bars[0].close > 0:
                    found[t] = bars[1].close / bars[0].close - 1
            self._returns[s] = found
        return found

    def reactions(self, s: date) -> dict[str, tuple[str, float]]:
        """Each event issuer's sector and excess return on session ``s``, as known then."""
        found = self._reactions.get(s)
        if found is not None:
            return found
        found = {}
        events = self.by_session.get(s, [])
        if events:
            cross = self.history.at(s)
            rets = self._day_returns(s)
            issuer_rets: dict[str, list[float]] = defaultdict(list)
            issuer_sector: dict[str, str | None] = {}
            for t, c in cross.cik.items():
                issuer_sector.setdefault(c, cross.sector.get(t))
                if t in rets:
                    issuer_rets[c].append(rets[t])
            mean = {c: sum(v) / len(v) for c, v in issuer_rets.items()}
            for e in events:
                sec = issuer_sector.get(e.cik)
                if sec is None or e.cik not in mean:
                    continue
                peers = [v for c, v in mean.items() if c != e.cik and issuer_sector.get(c) == sec]
                if peers:
                    found[e.cik] = (sec, mean[e.cik] - sum(peers) / len(peers))
        self._reactions[s] = found
        return found

    def score(self, e: Event) -> float | None:
        """The event's reaction ranked against its sector's previous 252 sessions."""
        key = (e.cik, e.session)
        if key in self._scores:
            return self._scores[key]
        own = self.reactions(e.session).get(e.cik)
        result = None
        if own is not None:
            sec, x = own
            lo = SESSIONS.add(e.session, -DRIFT_LOOKBACK)
            ref: list[float] = []
            if lo is not None:
                i, j = SESSIONS.index[lo], SESSIONS.index[e.session]
                for s in SESSIONS.days[i:j]:
                    if s in self.by_session:
                        ref.extend(y for sc, y in self.reactions(s).values() if sc == sec)
            if len(ref) >= DRIFT_MIN_EVENTS:
                below = sum(1 for y in ref if y < x) + 0.5 * sum(1 for y in ref if y == x)
                result = below / len(ref)
        self._scores[key] = result
        return result

    def active(self, session: date, cik: str) -> tuple[Event, float] | None:
        """The issuer's newest scored event held at this decision (usable within the last
        21 sessions), with its score."""
        for e in reversed(self.by_cik.get(cik, [])):
            if e.session > session:
                continue
            if SESSIONS.between(e.session, session) >= DRIFT_HOLD:
                return None
            p = self.score(e)
            if p is not None:
                return e, p
        return None

    def __call__(self, pit: PointInTime, tickers: Sequence[str]) -> dict[str, float]:
        cross = self.history.at(pit.session)
        raw: dict[str, float] = {}
        for t in tickers:
            cik = cross.cik.get(t)
            held = self.active(pit.session, cik) if cik else None
            if held is not None:
                raw[t] = held[1]
        return zscore(raw)


# --- 4. risk factors stability -----------------------------------------------------------


class RiskFactorStability:
    def __init__(self, history: TextHistory, ciks: CikMap):
        self.factor = text_factor(history, ciks, SIGNALS["risk_factor_stability"])

    def __call__(self, pit: PointInTime, tickers: Sequence[str]) -> dict[str, float]:
        raw = self.factor(pit, tickers)
        return zscore(sector_rank(raw, {t: pit.sector(t) for t in raw}))


SLEEVES = ("quality", "revision", "drift", "risk_factor_stability")
SLEEVE_VERSION = 1  # bump on any change to a definition above (a correction, with a reason)
