"""Audited corrections to the price vendor's corporate actions.

``praxis/data/action_corrections.csv`` lists vendor records that the prices contradict
(spin-offs recorded as reverse splits, a payment listed twice on one security), each with
its reason. A row drops a vendor record by id and, where the event distributed shares of
another company, adds the distribution as a spin-off, valued like the vendor's own: the
ratio times the new company's open on the ex-date, or, for a company that first traded
later, on ``priced_on`` (the distribution is then known to decisions only from that day).
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from importlib import resources

from praxis import calendar
from praxis.ingest.alpaca_bars import AlpacaData
from praxis.store.prices import CorporateAction


@dataclass(frozen=True)
class Correction:
    symbol: str
    ex_date: date
    drop_id: str  # a vendor record to remove, or ""
    new_symbol: str  # the distributed company, or "" (then a ratio is a split)
    ratio: float | None  # its shares per parent share, or the split's new shares per old
    reason: str
    priced_on: date | None = None  # when the new company first traded, if after ex_date


def load(text: str | None = None) -> list[Correction]:
    if text is None:
        text = (
            resources.files("praxis.data")
            .joinpath("action_corrections.csv")
            .read_text(encoding="utf-8")
        )
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        c = Correction(
            row["symbol"],
            date.fromisoformat(row["ex_date"]),
            row["drop_id"],
            row["new_symbol"],
            float(row["ratio"]) if row["ratio"] else None,
            row["reason"],
            date.fromisoformat(row["priced_on"]) if row.get("priced_on") else None,
        )
        if not c.reason or (c.new_symbol and c.ratio is None):
            raise ValueError(f"incomplete correction: {row}")
        if c.ratio is not None and c.ratio <= 0:
            raise ValueError(f"bad ratio: {row}")
        if c.priced_on is not None and (not c.new_symbol or c.priced_on <= c.ex_date):
            raise ValueError(f"priced_on must follow the ex-date of a distribution: {row}")
        out.append(c)
    return out


def dropped_ids(corrections: Iterable[Correction]) -> set[str]:
    return {c.drop_id for c in corrections if c.drop_id}


def apply(
    actions: Sequence[CorporateAction],
    corrections: Iterable[Correction],
    source: AlpacaData,
    symbols: Iterable[str],
    start: date,
    end: date,
) -> list[CorporateAction]:
    """``actions`` without the dropped records, plus the corrections' spin-offs and
    splits for ``symbols`` with ex-dates in ``start..end``."""
    corrections = list(corrections)
    drop = dropped_ids(corrections)
    out = [a for a in actions if a.id not in drop]
    wanted = set(symbols)
    for c in corrections:
        in_range = c.symbol in wanted and start <= c.ex_date <= end
        if in_range and not c.new_symbol and c.ratio is not None:
            out.append(
                CorporateAction(
                    id=f"correction:{c.symbol}:{c.ex_date}:split",
                    symbol=c.symbol,
                    kind="split",
                    ex_date=c.ex_date,
                    ratio=c.ratio,
                    cash=None,
                    record_date=None,
                    payable_date=None,
                    source="correction:split",
                    available_at=calendar.session_open(calendar.session_on_or_after(c.ex_date)),
                )
            )
        if in_range and c.new_symbol:
            assert c.ratio is not None
            ident = f"correction:{c.symbol}:{c.ex_date}:{c.new_symbol}"
            action = source.spin_off(
                ident,
                c.symbol,
                c.new_symbol,
                c.ratio,
                c.ex_date,
                origin="correction",
                priced_on=c.priced_on,
            )
            if action is not None:
                out.append(action)
    return out
