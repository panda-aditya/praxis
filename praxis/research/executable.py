"""Forward returns a monthly strategy can actually earn.

The factor report measures each score against the return from the decision close. The
strategy cannot trade at that close: its orders fill at the opening auction of the next
session. The return it can earn runs from that open to the open after the next decision.

A stock with a split or a payout going ex at either of those opens is left out of that
period, because its open and the previous close are then in different units. That drops a
small share of stock-months, and the count is reported.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from praxis import calendar
from praxis.backtest.data import MemoryPrices
from praxis.research.report import holding_return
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
    cc: Panel = {}
    ex: Panel = {}
    dropped = 0
    for d, d2 in itertools.pairwise(dates):
        entry, exit_ = calendar.next_session(d), calendar.next_session(d2)
        acted_entry = {a.symbol for a in market.actions_on(entry)}
        acted_exit = {a.symbol for a in market.actions_on(exit_)}
        row_cc: dict[str, float] = {}
        row_ex: dict[str, float] = {}
        for t in sorted(tickers_by_date[d]):
            first = market.bar(t, d)
            held = holding_return(market, universe, t, d, d2, False)
            if first is None or first.close <= 0 or held is None:
                continue
            growth, now = held
            row_cc[t] = growth
            if t in acted_entry or now in acted_exit:
                dropped += 1
                continue
            bought = market.open_price(t, entry)
            if bought is None or bought <= 0:
                continue
            last = market.bar(now, d2)
            sold = market.open_price(now, exit_)
            # No bar at the exit open (the stock stopped trading): it stays at its last
            # close, as the delisting policy in ``holding_return`` already did.
            gap_out = sold / last.close if last and sold and last.close > 0 and sold > 0 else 1.0
            row_ex[t] = (1 + growth) * first.close / bought * gap_out - 1
        cc[d], ex[d] = row_cc, row_ex
    return Labels(cc, ex, dropped)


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
