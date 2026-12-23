"""Raw daily bars, corporate actions, and point-in-time price adjustment.

Bars are stored exactly as traded. Adjustment for splits (and, for total-return series,
cash dividends) is computed on read, as of a decision time, from the actions known by then.
A split announced or effective after the decision time never touches earlier prices, so an
adjusted series can never carry information from the future.

Adjustment is backward: a price on session ``s`` is multiplied by the factor of every known
action with an ex-date after ``s``.

- Split with ratio ``r`` (new shares per old share, so 4.0 for a 4-for-1 and 0.1 for a
  1-for-10 reverse split): prices times ``1/r``, volume times ``r``.
- Cash dividend ``d`` per share: prices times ``1 - d / c``, where ``c`` is the raw close
  on the last session before the ex-date (the usual total-return convention).
"""

from __future__ import annotations

import json
import sqlite3
from bisect import bisect_right
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Literal

from praxis import holdout
from praxis.timeutil import from_iso, require_utc, to_iso

Adjustment = Literal["raw", "split", "total"]
ActionKind = Literal["split", "cash_dividend"]


@dataclass(frozen=True, slots=True)
class Bar:
    symbol: str
    session: date
    open: float
    high: float
    low: float
    close: float
    volume: float | None  # None only where a view hides a total not yet known
    vwap: float | None
    trade_count: int | None
    source: str
    available_at: datetime


@dataclass(frozen=True, slots=True)
class CorporateAction:
    id: str
    symbol: str
    kind: ActionKind
    ex_date: date
    ratio: float | None  # splits: new shares per old share
    cash: float | None  # dividends: cash per share
    record_date: date | None
    payable_date: date | None
    source: str
    available_at: datetime

    def __post_init__(self) -> None:
        if self.kind == "split":
            if self.ratio is None or self.ratio <= 0 or self.cash is not None:
                raise ValueError(f"bad split {self}")
        elif self.cash is None or self.cash < 0 or self.ratio is not None:
            raise ValueError(f"bad dividend {self}")


@dataclass(frozen=True, slots=True)
class OpeningAuction:
    symbol: str
    session: date
    price: float
    size: float
    exchange: str
    source: str
    available_at: datetime


# Every table that holds prices or actions, with the column that dates them.
_DATED = (("bars", "session"), ("bar_revisions", "session"), ("opening_auctions", "session"),
          ("auction_revisions", "session"), ("corporate_actions", "ex_date"),
          ("action_changes", "ex_date"))  # fmt: skip


class PriceStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        # Every symbol's bars carry the same few thousand sessions, close times and
        # source names; one shared object per distinct value keeps a full load small.
        self._shared: dict[str, object] = {}
        self.last_revised = 0  # bars whose earlier version the last write_bars kept
        for table, column in _DATED:
            (last,) = conn.execute(f"SELECT MAX({column}) FROM {table}").fetchone()
            if last is not None:
                holdout.check(date.fromisoformat(last), f"this store's {table}")

    # --- writes ---------------------------------------------------------------------

    def write_bars(self, bars: Iterable[Bar], ingested_at: datetime) -> int:
        stamp = to_iso(ingested_at)
        # One row per bar: the last of any repeats in this write.
        bars_list = list({(b.symbol, b.session): b for b in bars}.values())
        rows = [
            (
                b.symbol,
                b.session.isoformat(),
                b.open,
                b.high,
                b.low,
                b.close,
                b.volume,
                b.vwap,
                b.trade_count,
                b.source,
                to_iso(b.available_at),
                stamp,
            )
            for b in bars_list
        ]
        for b in bars_list:
            holdout.check(b.session, b.symbol)
            problem = bar_problem(b)
            if problem:
                raise ValueError(f"{b.symbol} {b.session}: {problem}")
        with self.conn:
            # Keep the version a revised bar replaces; an unchanged one is just rewritten.
            cur = self.conn.executemany(
                "INSERT INTO bar_revisions (symbol, session, open, high, low, close, volume, "
                "vwap, trade_count, source, available_at, ingested_at, replaced_at) "
                "SELECT symbol, session, open, high, low, "
                "close, volume, vwap, trade_count, source, available_at, ingested_at, ? "
                "FROM bars WHERE symbol = ? AND session = ? AND NOT (open IS ? AND high IS ? "
                "AND low IS ? AND close IS ? AND volume IS ? AND vwap IS ? AND trade_count IS ?)",
                [(stamp, *r[:2], *r[2:9]) for r in rows],
            )
            self.last_revised = max(cur.rowcount, 0)
            self.conn.executemany(
                "INSERT OR REPLACE INTO bars VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows
            )
        return len(rows)

    def write_auctions(self, auctions: Iterable[OpeningAuction], ingested_at: datetime) -> int:
        """Store auction prices; a stored price replaced by a different one is kept in
        ``auction_revisions`` first."""
        stamp = to_iso(ingested_at)
        auctions = list(auctions)
        for a in auctions:
            holdout.check(a.session, a.symbol)
        rows = [
            (a.symbol, a.session.isoformat(), a.price, a.size, a.exchange, a.source,
             to_iso(_ceil_second(a.available_at)), stamp)
            for a in auctions
        ]  # fmt: skip
        with self.conn:
            self.conn.executemany(
                "INSERT INTO auction_revisions (symbol, session, price, size, exchange, "
                "source, available_at, ingested_at, replaced_at) SELECT symbol, session, "
                "price, size, exchange, source, available_at, ingested_at, ? "
                "FROM opening_auctions WHERE symbol = ? AND session = ? "
                "AND NOT (price IS ? AND size IS ? AND exchange IS ? AND available_at IS ?)",
                [(stamp, *r[:5], r[6]) for r in rows],
            )
            self.conn.executemany(
                "INSERT OR REPLACE INTO opening_auctions VALUES (?,?,?,?,?,?,?,?)", rows
            )
        return len(rows)

    def replace_auctions(
        self, symbols: Sequence[str], start: date, end: date,
        auctions: Iterable[OpeningAuction], ingested_at: datetime,
    ) -> int:  # fmt: skip
        """Make ``auctions`` the only opening auctions of these symbols and dates. A stored
        one that isn't among them is moved to ``auction_revisions``. Returns how many were."""
        holdout.check(end)
        auctions = list(auctions)
        keep = {(a.symbol, a.session) for a in auctions}
        gone = [(s, d.isoformat()) for s in symbols
                for d in self.opening_prices(s, start, end) if (s, d) not in keep]  # fmt: skip
        with self.conn:
            self.conn.executemany(
                "INSERT INTO auction_revisions (symbol, session, price, size, exchange, "
                "source, available_at, ingested_at, replaced_at) SELECT symbol, session, "
                "price, size, exchange, source, available_at, ingested_at, ? "
                "FROM opening_auctions WHERE symbol = ? AND session = ?",
                [(to_iso(ingested_at), *g) for g in gone],
            )
            self.conn.executemany(
                "DELETE FROM opening_auctions WHERE symbol = ? AND session = ?", gone
            )
        self.write_auctions(auctions, ingested_at)
        return len(gone)

    def auction_revisions(
        self, symbol: str, start: date, end: date
    ) -> list[tuple[date, float, datetime, datetime]]:
        """(session, replaced price, its available_at, when it was replaced), in order of
        replacement."""
        holdout.check(end, symbol)
        rows = self.conn.execute(
            "SELECT session, price, available_at, replaced_at FROM auction_revisions "
            "WHERE symbol = ? AND session BETWEEN ? AND ? ORDER BY revision",
            (symbol, start.isoformat(), end.isoformat()),
        ).fetchall()
        return [(date.fromisoformat(d), float(p), from_iso(str(a)), from_iso(str(t)))
                for d, p, a, t in rows]  # fmt: skip

    def opening_times(self, symbol: str, start: date, end: date) -> dict[date, datetime]:
        """When each stored opening-auction price became known (its print)."""
        holdout.check(end, symbol)
        rows = self.conn.execute(
            "SELECT session, available_at FROM opening_auctions WHERE symbol = ? "
            "AND session BETWEEN ? AND ?",
            (symbol, start.isoformat(), end.isoformat()),
        ).fetchall()
        return {date.fromisoformat(d): from_iso(str(a)) for d, a in rows}

    def opening_prices(self, symbol: str, start: date, end: date) -> dict[date, float]:
        """Opening-auction price by session (the market's own record, for fills)."""
        holdout.check(end, symbol)
        rows = self.conn.execute(
            "SELECT session, price FROM opening_auctions WHERE symbol = ? "
            "AND session BETWEEN ? AND ?",
            (symbol, start.isoformat(), end.isoformat()),
        ).fetchall()
        return {date.fromisoformat(d): float(p) for d, p in rows}

    def revisions(self, symbol: str) -> list[tuple[date, float, str]]:
        """(session, close of the replaced version, when it was replaced), oldest first."""
        rows = self.conn.execute(
            "SELECT session, close, replaced_at FROM bar_revisions WHERE symbol = ? "
            "ORDER BY session, revision",
            (symbol,),
        ).fetchall()
        return [(date.fromisoformat(d), float(c), str(t)) for d, c, t in rows]

    def write_actions(self, actions: Iterable[CorporateAction], ingested_at: datetime) -> int:
        acts = list(actions)
        with self.conn:
            old = self._action_rows("id IN (SELECT value FROM json_each(?))",
                                    (json.dumps(sorted({a.id for a in acts})),))  # fmt: skip
            n = self._insert_actions(acts, ingested_at)
            self._log_action_change(old, acts, ingested_at)
        return n

    def _action_rows(self, where: str, args: tuple[object, ...]) -> list[CorporateAction]:
        rows = self.conn.execute(
            "SELECT id, symbol, kind, ex_date, ratio, cash, record_date, payable_date, "
            f"source, available_at FROM corporate_actions WHERE {where}",
            args,
        ).fetchall()
        return [_action(r) for r in rows]

    def _log_action_change(
        self, old: Sequence[CorporateAction], new: Sequence[CorporateAction], at: datetime
    ) -> None:
        """Record the stored actions a write changed or removed, and the ids it added with
        them, so ``action_changes`` can undo it. A write that only adds is not recorded."""
        now = {a.id: a for a in new}
        gone = [a for a in old if a.id not in now or _action_key(now[a.id]) != _action_key(a)]
        before = {a.id: a for a in old}
        if not gone:
            # A pure addition is recorded only when it brings back an id a recorded change
            # removed (an action moved to another ticker by a later download), so reads
            # from before it still see the action where it was.
            fresh = [i for i in now if i not in before]
            known = {str(r[0]) for r in self.conn.execute(
                "SELECT DISTINCT id FROM action_changes WHERE role = 'old' "
                "AND id IN (SELECT value FROM json_each(?))", (json.dumps(fresh),))}  # fmt: skip
            if not known:
                return
        # Every id the write put in place, new or changed, under its new symbol, so a read
        # of either ticker sees the change.
        added = sorted(
            i for i in now if i not in before or _action_key(before[i]) != _action_key(now[i])
        )
        (last,) = self.conn.execute(
            "SELECT COALESCE(MAX(change), 0) FROM action_changes"
        ).fetchone()
        stamp = to_iso(at)
        self.conn.executemany(
            "INSERT INTO action_changes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(last + 1, "old", a.id, a.symbol, a.kind, a.ex_date.isoformat(), a.ratio, a.cash,
              a.record_date.isoformat() if a.record_date else None,
              a.payable_date.isoformat() if a.payable_date else None,
              a.source, to_iso(a.available_at), stamp) for a in gone]
            + [(last + 1, "added", i, now[i].symbol, None, None, None, None, None, None, None,
                None, stamp) for i in added],
        )  # fmt: skip

    def action_changes(self, symbols: Iterable[str]) -> list[ActionChange]:
        """Every recorded change touching ``symbols``, oldest first."""
        syms = sorted(set(symbols))
        rows = self.conn.execute(
            "SELECT change, role, id, symbol, kind, ex_date, ratio, cash, record_date, "
            "payable_date, source, available_at, replaced_at FROM action_changes WHERE change "
            "IN (SELECT change FROM action_changes WHERE symbol IN "
            "(SELECT value FROM json_each(?))) ORDER BY change, role, id",
            (json.dumps(syms),),
        ).fetchall()
        out: dict[int, ActionChange] = {}
        for r in rows:
            c = out.setdefault(int(r[0]), ActionChange(int(r[0]), from_iso(str(r[12])), (), ()))
            c = replace(c, symbols=c.symbols | {str(r[3])})
            if r[1] == "old":
                c = replace(c, old=(*c.old, _action((r[2], *r[3:12]))))
            else:
                c = replace(c, added=(*c.added, str(r[2])))
            out[c.change] = c
        return [out[k] for k in sorted(out)]

    def _insert_actions(self, actions: Iterable[CorporateAction], ingested_at: datetime) -> int:
        stamp = to_iso(ingested_at)
        actions = list(actions)
        for a in actions:
            holdout.check(a.ex_date, a.symbol)
        rows = [
            (
                a.id,
                a.symbol,
                a.kind,
                a.ex_date.isoformat(),
                a.ratio,
                a.cash,
                a.record_date.isoformat() if a.record_date else None,
                a.payable_date.isoformat() if a.payable_date else None,
                a.source,
                to_iso(a.available_at),
                stamp,
            )
            for a in actions
        ]
        self.conn.executemany(
            "INSERT OR REPLACE INTO corporate_actions VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows
        )
        return len(rows)

    def reconcile_actions(
        self,
        symbols: Iterable[str],
        start: date,
        end: date,
        actions: Iterable[CorporateAction],
        ingested_at: datetime,
    ) -> int:
        """Replace every stored action of ``symbols`` with an ex-date in ``start..end`` by
        ``actions``, in one transaction: a record the source no longer lists (a duplicate
        under another id, or one a correction drops) goes, and nothing is left half done."""
        syms = sorted(set(symbols))
        acts = [a for a in actions if a.symbol in syms and start <= a.ex_date <= end]
        with self.conn:
            # Every row the write can replace: the window's, and any stored elsewhere
            # under an id it brings (an action whose ex-date moved into the window).
            old = self._action_rows(
                "(symbol IN (SELECT value FROM json_each(?)) AND ex_date BETWEEN ? AND ?) "
                "OR id IN (SELECT value FROM json_each(?))",
                (json.dumps(syms), start.isoformat(), end.isoformat(),
                 json.dumps(sorted({a.id for a in acts}))),
            )  # fmt: skip
            self.conn.executemany(
                "DELETE FROM corporate_actions WHERE symbol = ? AND ex_date BETWEEN ? AND ?",
                [(s, start.isoformat(), end.isoformat()) for s in syms],
            )
            n = self._insert_actions(acts, ingested_at)
            self._log_action_change(old, acts, ingested_at)
        return n

    def remove_actions(self, ids: Iterable[str], removed_at: datetime) -> int:
        """Delete vendor records found to be wrong,
        recording the removal in ``action_changes``."""
        keys = sorted(set(ids))
        with self.conn:
            old = self._action_rows("id IN (SELECT value FROM json_each(?))", (json.dumps(keys),))
            cur = self.conn.executemany(
                "DELETE FROM corporate_actions WHERE id = ?", [(i,) for i in keys]
            )
            self._log_action_change(old, [], removed_at)
        return cur.rowcount

    # --- reads ----------------------------------------------------------------------

    def bars(
        self,
        symbol: str,
        start: date,
        end: date,
        as_of: datetime,
        adjustment: Adjustment = "raw",
    ) -> list[Bar]:
        """Bars for ``start..end`` known at ``as_of``, optionally adjusted as of then."""
        holdout.check(end, symbol)
        as_of = require_utc(as_of)
        rows = self.conn.execute(
            "SELECT * FROM bars WHERE symbol = ? AND session BETWEEN ? AND ? ORDER BY session",
            (symbol, start.isoformat(), end.isoformat()),
        ).fetchall()
        # The version held at ``as_of`` first, then whether that version was known then.
        raw = version_at([_bar(r, self._shared) for r in rows],
                         self.earlier_versions(symbol, start, end), as_of)  # fmt: skip
        raw = [b for b in raw if b.available_at <= as_of]
        if adjustment == "raw" or not raw:
            return raw
        actions = effective(self.actions(symbol, as_of), as_of)
        if adjustment == "split":
            actions = [a for a in actions if a.kind == "split"]
        return adjust(raw, actions, lambda ex: self._close_before(symbol, ex, as_of))

    def actions(self, symbol: str, as_of: datetime) -> list[CorporateAction]:
        """Corporate actions for ``symbol`` as stored at ``as_of`` (later changes and
        removals undone) and known then, by ex-date."""
        as_of = require_utc(as_of)
        rows = self.conn.execute(
            "SELECT id, symbol, kind, ex_date, ratio, cash, record_date, payable_date, "
            "source, available_at FROM corporate_actions WHERE symbol = ?",
            (symbol,),
        ).fetchall()
        held = actions_at([_action(r) for r in rows], self.action_changes([symbol]), as_of)
        return sorted((a for a in held if a.symbol == symbol and a.available_at <= as_of),
                      key=lambda a: (a.ex_date, a.id))  # fmt: skip

    def actions_on(self, ex_date: date, as_of: datetime) -> list[CorporateAction]:
        """Every known action with this ex-date (for applying to holdings)."""
        holdout.check(ex_date, "corporate actions")
        rows = self.conn.execute(
            "SELECT id, symbol, kind, ex_date, ratio, cash, record_date, payable_date, "
            "source, available_at FROM corporate_actions "
            "WHERE ex_date = ? AND available_at <= ? ORDER BY symbol, id",
            (ex_date.isoformat(), to_iso(as_of)),
        ).fetchall()
        return [_action(r) for r in rows]

    def last_bar_on_or_before(self, symbol: str, session: date, as_of: datetime) -> Bar | None:
        holdout.check(session, symbol)
        row = self.conn.execute(
            "SELECT * FROM bars WHERE symbol = ? AND session <= ? AND available_at <= ? "
            "ORDER BY session DESC LIMIT 1",
            (symbol, session.isoformat(), to_iso(as_of)),
        ).fetchone()
        return _bar(row, self._shared) if row else None

    def first_sessions(self) -> dict[str, date]:
        """Each symbol's earliest stored session."""
        rows = self.conn.execute("SELECT symbol, MIN(session) FROM bars GROUP BY symbol")
        return {s: date.fromisoformat(d) for s, d in rows}

    def earlier_versions(self, symbol: str, start: date, end: date) -> list[tuple[Bar, datetime]]:
        """Versions of bars the source later revised: (the version, when it was replaced),
        by session and order of replacement. A version was what the store held until
        it was replaced."""
        holdout.check(end, symbol)
        rows = self.conn.execute(
            f"SELECT {_BAR_COLUMNS}, replaced_at FROM bar_revisions WHERE symbol = ? "
            "AND session BETWEEN ? AND ? ORDER BY session, revision",
            (symbol, start.isoformat(), end.isoformat()),
        ).fetchall()
        return [(_bar(r[:12], self._shared), from_iso(r[12])) for r in rows]

    def sessions_with_bars(self, symbol: str) -> set[date]:
        rows = self.conn.execute("SELECT session FROM bars WHERE symbol = ?", (symbol,))
        return {date.fromisoformat(r[0]) for r in rows}

    def _close_before(self, symbol: str, ex_date: date, as_of: datetime) -> float | None:
        """The close of the last session before ``ex_date`` as stored and known at
        ``as_of``: each bar's version held then, then whether that version was known."""
        rows = self.conn.execute(
            "SELECT * FROM bars WHERE symbol = ? AND session < ? ORDER BY session DESC LIMIT 10",
            (symbol, ex_date.isoformat()),
        ).fetchall()
        if not rows:
            return None
        bars = [_bar(r, self._shared) for r in rows]
        held = version_at(bars, self.earlier_versions(symbol, bars[-1].session,
                                                      bars[0].session), as_of)  # fmt: skip
        known = [b for b in held if b.available_at <= as_of]
        return max(known, key=lambda b: b.session).close if known else None


def _ceil_second(ts: datetime) -> datetime:
    """Stored times keep whole seconds, so a time inside a second rounds up, never back."""
    whole = ts.replace(microsecond=0)
    return whole if whole == ts else whole + timedelta(seconds=1)


def bar_problem(b: Bar) -> str | None:
    """Why a bar is unusable, or None. Prices must be positive and consistent."""
    if min(b.open, b.high, b.low, b.close) <= 0:
        return "non-positive price"
    if b.low > min(b.open, b.close) or b.high < max(b.open, b.close):
        return "open or close outside the low-high range"
    if b.volume is None or b.volume < 0:
        return "missing or negative volume"
    return None


_BAR_COLUMNS = (
    "symbol, session, open, high, low, close, volume, vwap, trade_count, source, "
    "available_at, ingested_at"
)


def version_at(
    bars: Sequence[Bar], earlier: Iterable[tuple[Bar, datetime]], as_of: datetime
) -> list[Bar]:
    """Each bar as the store held it at ``as_of``: where the source revised a bar after
    ``as_of``, the version that was replaced first after then. A bar never revised, or
    revised before ``as_of``, is read as it is now. The first version stored is taken
    as known from the bar's own ``available_at``: no earlier vintage exists to say
    otherwise."""
    held: dict[date, Bar] = {}
    for version, replaced_at in earlier:  # by session, then order of replacement
        if replaced_at > as_of and version.session not in held:
            held[version.session] = version
    if not held:
        return list(bars)
    return [held.get(b.session, b) for b in bars]


def effective(actions: Iterable[CorporateAction], as_of: datetime) -> list[CorporateAction]:
    """Actions whose ex-date has arrived by ``as_of`` (New York date): an announced split
    or dividend changes no price before it takes effect, however early it was known."""
    from praxis.calendar import NEW_YORK

    today = as_of.astimezone(NEW_YORK).date()
    return [a for a in actions if a.ex_date <= today]


def adjust(
    raw: Sequence[Bar],
    actions: Sequence[CorporateAction],
    close_before: Callable[[date], float | None],
) -> list[Bar]:
    """Backward-adjust ``raw`` (one symbol, sorted by session) for ``actions``.

    ``close_before(ex_date)`` gives the raw close on the last session before an ex-date, for
    dividend factors. A dividend with no earlier close cannot be priced and is skipped: it
    can only matter for sessions before any bar, which are not in ``raw``.
    """
    price_factor: list[tuple[date, float]] = []
    volume_factor: list[tuple[date, float]] = []
    for ex in sorted({a.ex_date for a in actions}):
        today = [a for a in actions if a.ex_date == ex]
        split = 1.0
        for a in today:
            if a.kind == "split":
                assert a.ratio is not None
                split *= a.ratio
        f = 1.0 / split
        cash = sum(a.cash or 0.0 for a in today if a.kind == "cash_dividend")
        if cash:
            prev = close_before(ex)
            if prev is not None:
                # A dividend declared alongside a split is per new share.
                per_new_share_prev = prev / split
                if cash >= per_new_share_prev:
                    raise ValueError(f"dividend {cash} >= previous close on {ex}")
                f *= 1.0 - cash / per_new_share_prev
        price_factor.append((ex, f))
        volume_factor.append((ex, split))

    if not price_factor:
        return list(raw)
    # Suffix products: the factor for a bar is the product over ex-dates after it.
    exs = [ex for ex, _ in price_factor]
    pf_suffix = [1.0] * (len(exs) + 1)
    vf_suffix = [1.0] * (len(exs) + 1)
    for k in range(len(exs) - 1, -1, -1):
        pf_suffix[k] = pf_suffix[k + 1] * price_factor[k][1]
        vf_suffix[k] = vf_suffix[k + 1] * volume_factor[k][1]
    out = []
    for b in raw:
        k = bisect_right(exs, b.session)
        pf, vf = pf_suffix[k], vf_suffix[k]
        if pf == 1.0 and vf == 1.0:
            out.append(b)
            continue
        out.append(
            replace(
                b,
                open=b.open * pf,
                high=b.high * pf,
                low=b.low * pf,
                close=b.close * pf,
                vwap=b.vwap * pf if b.vwap is not None else None,
                volume=None if b.volume is None else b.volume * vf,
            )
        )
    return out


def apply_actions_to_holding(
    shares: float, cash: float, actions: Iterable[CorporateAction]
) -> tuple[float, float]:
    """A holding's shares and cash after the actions with today's ex-date.

    Splits scale the share count. A dividend is credited (or, for a short, debited) on the
    ex-date for the shares held going into it; any dividend that comes with a split is per
    new share, so splits apply first.
    """
    acts = list(actions)
    if len({a.ex_date for a in acts}) > 1:
        raise ValueError("actions span more than one ex-date")
    for a in acts:
        if a.kind == "split":
            assert a.ratio is not None
            shares *= a.ratio
    for a in acts:
        if a.kind == "cash_dividend":
            assert a.cash is not None
            cash += shares * a.cash
    return shares, cash


def _bar(r: tuple[object, ...], shared: dict[str, object]) -> Bar:
    symbol, session, source, available = str(r[0]), str(r[1]), str(r[9]), str(r[10])
    if session not in shared:
        shared[session] = date.fromisoformat(session)
    if available not in shared:
        shared[available] = from_iso(available)
    return Bar(
        symbol=shared.setdefault(symbol, symbol),  # type: ignore[arg-type]
        session=shared[session],  # type: ignore[arg-type]
        open=float(r[2]),  # type: ignore[arg-type]
        high=float(r[3]),  # type: ignore[arg-type]
        low=float(r[4]),  # type: ignore[arg-type]
        close=float(r[5]),  # type: ignore[arg-type]
        volume=float(r[6]),  # type: ignore[arg-type]
        vwap=float(r[7]) if r[7] is not None else None,  # type: ignore[arg-type]
        trade_count=int(r[8]) if r[8] is not None else None,  # type: ignore[call-overload]
        source=shared.setdefault(source, source),  # type: ignore[arg-type]
        available_at=shared[available],  # type: ignore[arg-type]
    )


@dataclass(frozen=True)
class ActionChange:
    """One write that changed or removed stored actions: the rows it replaced and the
    ids it added alongside them, undone for any time before ``replaced_at``."""

    change: int
    replaced_at: datetime
    old: tuple[CorporateAction, ...]
    added: tuple[str, ...]
    symbols: frozenset[str] = frozenset()  # every symbol the change touched


def actions_at(
    current: Iterable[CorporateAction], changes: Sequence[ActionChange], at: datetime
) -> list[CorporateAction]:
    """The actions as stored at ``at``: each change made after then undone, newest first
    (its added and changed ids taken out, the rows it replaced put back)."""
    held = {a.id: a for a in current}
    for c in sorted(changes, key=lambda c: c.change, reverse=True):
        if c.replaced_at <= at:
            continue
        for i in c.added:
            held.pop(i, None)
        for a in c.old:
            held[a.id] = a
    return list(held.values())


def _action_key(a: CorporateAction) -> tuple[object, ...]:
    """Every stored field of an action except when it was ingested."""
    return (a.symbol, a.kind, a.ex_date, a.ratio, a.cash, a.record_date, a.payable_date,
            a.source, a.available_at)  # fmt: skip


def _action(r: tuple[object, ...]) -> CorporateAction:
    return CorporateAction(
        id=str(r[0]),
        symbol=str(r[1]),
        kind=str(r[2]),  # type: ignore[arg-type]
        ex_date=date.fromisoformat(str(r[3])),
        ratio=float(r[4]) if r[4] is not None else None,  # type: ignore[arg-type]
        cash=float(r[5]) if r[5] is not None else None,  # type: ignore[arg-type]
        record_date=date.fromisoformat(str(r[6])) if r[6] else None,
        payable_date=date.fromisoformat(str(r[7])) if r[7] else None,
        source=str(r[8]),
        available_at=from_iso(str(r[9])),
    )


__all__ = ["Bar", "CorporateAction", "PriceStore", "adjust", "apply_actions_to_holding"]
