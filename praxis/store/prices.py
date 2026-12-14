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

import sqlite3
from bisect import bisect_right
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Literal

from praxis.timeutil import from_iso, to_iso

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


class PriceStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        # Every symbol's bars carry the same few thousand sessions, close times and
        # source names; one shared object per distinct value keeps a full load small.
        self._shared: dict[str, object] = {}
        self.last_revised = 0  # bars whose earlier version the last write_bars kept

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
        stamp = to_iso(ingested_at)
        rows = [
            (a.symbol, a.session.isoformat(), a.price, a.size, a.exchange, a.source,
             to_iso(a.available_at), stamp)
            for a in auctions
        ]  # fmt: skip
        with self.conn:
            self.conn.executemany(
                "INSERT OR REPLACE INTO opening_auctions VALUES (?,?,?,?,?,?,?,?)", rows
            )
        return len(rows)

    def opening_prices(self, symbol: str, start: date, end: date) -> dict[date, float]:
        """Opening-auction price by session (the market's own record, for fills)."""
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
        with self.conn:
            return self._insert_actions(actions, ingested_at)

    def _insert_actions(self, actions: Iterable[CorporateAction], ingested_at: datetime) -> int:
        stamp = to_iso(ingested_at)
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
            self.conn.executemany(
                "DELETE FROM corporate_actions WHERE symbol = ? AND ex_date BETWEEN ? AND ?",
                [(s, start.isoformat(), end.isoformat()) for s in syms],
            )
            n = self._insert_actions(acts, ingested_at)
        return n

    def remove_actions(self, ids: Iterable[str]) -> int:
        """Delete vendor records found to be wrong (see ``praxis.ingest.corrections``)."""
        with self.conn:
            cur = self.conn.executemany(
                "DELETE FROM corporate_actions WHERE id = ?", [(i,) for i in sorted(ids)]
            )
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
        rows = self.conn.execute(
            "SELECT * FROM bars WHERE symbol = ? AND session BETWEEN ? AND ? "
            "AND available_at <= ? ORDER BY session",
            (symbol, start.isoformat(), end.isoformat(), to_iso(as_of)),
        ).fetchall()
        raw = version_at([_bar(r, self._shared) for r in rows],
                         self.earlier_versions(symbol, start, end), as_of)  # fmt: skip
        if adjustment == "raw" or not raw:
            return raw
        actions = effective(self.actions(symbol, as_of), as_of)
        if adjustment == "split":
            actions = [a for a in actions if a.kind == "split"]
        return adjust(raw, actions, lambda ex: self._close_before(symbol, ex, as_of))

    def actions(self, symbol: str, as_of: datetime) -> list[CorporateAction]:
        """Corporate actions for ``symbol`` known at ``as_of``, by ex-date."""
        rows = self.conn.execute(
            "SELECT id, symbol, kind, ex_date, ratio, cash, record_date, payable_date, "
            "source, available_at FROM corporate_actions "
            "WHERE symbol = ? AND available_at <= ? ORDER BY ex_date, id",
            (symbol, to_iso(as_of)),
        ).fetchall()
        return [_action(r) for r in rows]

    def actions_on(self, ex_date: date, as_of: datetime) -> list[CorporateAction]:
        """Every known action with this ex-date (for applying to holdings)."""
        rows = self.conn.execute(
            "SELECT id, symbol, kind, ex_date, ratio, cash, record_date, payable_date, "
            "source, available_at FROM corporate_actions "
            "WHERE ex_date = ? AND available_at <= ? ORDER BY symbol, id",
            (ex_date.isoformat(), to_iso(as_of)),
        ).fetchall()
        return [_action(r) for r in rows]

    def last_bar_on_or_before(self, symbol: str, session: date, as_of: datetime) -> Bar | None:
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
        row = self.conn.execute(
            "SELECT close FROM bars WHERE symbol = ? AND session < ? AND available_at <= ? "
            "ORDER BY session DESC LIMIT 1",
            (symbol, ex_date.isoformat(), to_iso(as_of)),
        ).fetchone()
        return float(row[0]) if row else None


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
