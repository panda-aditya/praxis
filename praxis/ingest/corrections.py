"""Audited corrections to the price vendor's corporate actions.

``praxis/data/action_corrections.csv`` lists vendor records that the prices contradict
(spin-offs recorded as reverse splits, a payment listed twice on one security), each with
its reason. A row drops a vendor record by id and, where the event distributed shares of
another company, adds the distribution as a spin-off, valued like the vendor's own: the
ratio times the new company's open on the ex-date.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from importlib import resources

from praxis.ingest.alpaca_bars import AlpacaData
from praxis.store.prices import CorporateAction


@dataclass(frozen=True)
class Correction:
    symbol: str
    ex_date: date
    drop_id: str  # a vendor record to remove, or ""
    new_symbol: str  # the distributed company, or ""
    ratio: float | None  # its shares per parent share
    reason: str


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
        )
        if not c.reason or (bool(c.new_symbol) != (c.ratio is not None)):
            raise ValueError(f"incomplete correction: {row}")
        if c.ratio is not None and c.ratio <= 0:
            raise ValueError(f"bad ratio: {row}")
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
    """``actions`` without the dropped records, plus the corrections' spin-offs for
    ``symbols`` with ex-dates in ``start..end``."""
    corrections = list(corrections)
    drop = dropped_ids(corrections)
    out = [a for a in actions if a.id not in drop]
    wanted = set(symbols)
    for c in corrections:
        if c.new_symbol and c.symbol in wanted and start <= c.ex_date <= end:
            assert c.ratio is not None
            ident = f"correction:{c.symbol}:{c.ex_date}:{c.new_symbol}"
            action = source.spin_off(
                ident, c.symbol, c.new_symbol, c.ratio, c.ex_date, origin="correction"
            )
            if action is not None:
                out.append(action)
    return out
