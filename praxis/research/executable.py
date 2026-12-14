"""Forward returns a monthly strategy can actually earn.

The factor report measures each score against the return from the decision close. The
strategy cannot trade at that close: its orders fill at the opening auction of the next
session. The return it can earn runs from that open to the open after the next decision.

A stock with a split or a payout going ex at either of those opens is left out of that
period, because its open and the previous close are then in different units. That drops a
small share of stock-months, and the count is reported.

The holding follows the stock, not the ticker: a ticker change taking effect at the entry
or exit open is read under the new ticker. Dividends received are held as cash, so the
gap from the last close to the exit open applies to the shares only. A stock that still
trades on the exit session but has no opening price there is left out (counted with the
others); one with no bar at all that session has stopped trading and is valued at its
last close, as the delisting policy does.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from praxis import calendar
from praxis.backtest.data import FAR_FUTURE, MemoryPrices
from praxis.research.report import holding
from praxis.signals.factors import zscore
from praxis.universe import Universe

Panel = dict[date, dict[str, float]]


@dataclass(frozen=True)
class Labels:
    close_to_close: Panel  # decision close to the next decision close
    executable: Panel  # first open after each decision to the first open after the next
    dropped: int  # stock-periods left out for a corporate action at an entry or exit open


def labels(
    market: MemoryPrices,
    universe: Universe,
    dates: Sequence[date],
    tickers_by_date: Mapping[date, Iterable[str]],
) -> Labels:
    """One-period labels for each decision date but the last, for the same stocks."""
    return labels_between(market, universe, list(itertools.pairwise(dates)), tickers_by_date)


def labels_between(
    market: MemoryPrices,
    universe: Universe,
    periods: Sequence[tuple[date, date]],
    tickers_by_date: Mapping[date, Iterable[str]],
) -> Labels:
    """Labels for explicit (decision, exit decision) pairs: from the first open after the
    decision to the first open after the exit decision."""
    cc: Panel = {}
    ex: Panel = {}
    dropped = 0
    for d, d2 in periods:
        entry, exit_ = calendar.next_session(d), calendar.next_session(d2)
        renamed_in = dict(universe.renames_on(entry))
        renamed_out = dict(universe.renames_on(exit_))
        acted_entry = {a.symbol for a in market.actions_on(entry)}
        acted_exit = {a.symbol for a in market.actions_on(exit_)}
        row_cc: dict[str, float] = {}
        row_ex: dict[str, float] = {}
        for t in sorted(tickers_by_date[d]):
            h = holding(market, universe, t, d, d2, False)
            if h is None:
                continue
            row_cc[t] = h.growth
            t_in = renamed_in.get(t, t)
            t_out = renamed_out.get(h.ticker, h.ticker)
            if {t, t_in} & acted_entry or {h.ticker, t_out} & acted_exit:
                dropped += 1
                continue
            bought = market.open_price(t_in, entry)
            if bought is None or bought <= 0:
                continue
            if market.bar(t_out, exit_) is None:
                sold = h.price  # stopped trading: held at its last close
            else:
                found = market.open_price(t_out, exit_)
                if found is None or found <= 0:
                    dropped += 1
                    continue
                sold = found
            row_ex[t] = (h.shares * sold + h.cash) / bought - 1
        cc[d], ex[d] = row_cc, row_ex
    return Labels(cc, ex, dropped)


def known_at(
    market: MemoryPrices,
    universe: Universe,
    ticker: str,
    period: tuple[date, date],
    as_of: datetime,
) -> bool:
    """Whether the label of ``ticker`` for ``period`` (decision, exit decision) reads only
    what was stored at ``as_of``: every bar from the decision to the exit open, and every
    corporate action taking effect in between, under each ticker the stock had, unchanged
    since then. A model fitted at ``as_of`` may train only on such labels."""
    d, d2 = period
    entry, exit_ = calendar.next_session(d), calendar.next_session(d2)
    symbols = {ticker}
    for s in calendar.sessions(entry, exit_):
        for old, new in universe.renames_on(s):
            if old in symbols:
                symbols.add(new)
    for sym in sorted(symbols):
        if market.bars(sym, d, exit_, as_of) != market.bars(sym, d, exit_, FAR_FUTURE):
            return False
        now = [a for a in market.actions(sym, FAR_FUTURE) if d < a.ex_date <= exit_]
        then = [a for a in market.actions(sym, as_of) if d < a.ex_date <= exit_]
        if now != then:
            return False
    return True


def ahead(panel: Panel, dates: Sequence[date], k: int) -> Panel:
    """The one-period label ``k`` periods ahead: for decision ``d_i``, the label of
    ``d_{i+k-1}`` for the same ticker. ``k=1`` is the next period itself."""
    if k < 1:
        raise ValueError("k counts periods from 1")
    out: Panel = {}
    for i, d in enumerate(dates):
        j = i + k - 1
        if j < len(dates) and dates[j] in panel:
            out[d] = panel[dates[j]]
    return out


def composite(scores: Mapping[str, Mapping[str, float]], min_factors: int = 3) -> dict[str, float]:
    """The strategy's equal-weight composite of one date's factor z-scores: the mean of a
    stock's available scores, for stocks with at least ``min_factors`` of them (or all the
    factors there are, if fewer), z-scored again."""
    by_stock: dict[str, list[float]] = {}
    for z in scores.values():
        for t, v in z.items():
            by_stock.setdefault(t, []).append(v)
    need = min(min_factors, len(scores))
    return zscore({t: sum(vs) / len(vs) for t, vs in by_stock.items() if len(vs) >= need})
