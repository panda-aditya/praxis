"""Corrections to the vendor's dividend list, and the previous close adjusted for the day.

``dividend_fixes.csv`` names every payment the vendor missed or listed twice, with the
evidence. If the vendor's list changes so that a correction no longer fits, loading raises
instead of paying a dividend twice.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from praxis import calendar
from praxis.store.prices import CorporateAction

FIXES = Path(__file__).with_name("dividend_fixes.csv")


class ActionError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Fix:
    symbol: str
    ex_date: date
    change: str  # "add" a missing payment, or keep a repeated one "once"
    cash: float


def fixes(path: Path = FIXES) -> list[Fix]:
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out = [
        Fix(r["symbol"], date.fromisoformat(r["ex_date"]), r["change"], float(r["cash"]))
        for r in rows
    ]
    if any(f.change not in ("add", "once") for f in out):
        raise ActionError(f"{path} has an unknown change")
    return out


def corrected(
    actions: Iterable[CorporateAction], changes: Sequence[Fix], symbols: Iterable[str]
) -> list[CorporateAction]:
    """The vendor's actions for ``symbols`` with every fix applied."""
    out = list(actions)
    wanted = set(symbols)
    splits = [(a.symbol, a.ex_date) for a in out if a.kind == "split"]
    twice = {s for s in splits if splits.count(s) > 1}
    if twice:
        raise ActionError(f"splits listed twice: {sorted(twice)}")
    for f in changes:
        if f.symbol not in wanted:
            continue
        same = [a for a in out if a.symbol == f.symbol and a.ex_date == f.ex_date
                and a.kind == "cash_dividend"]  # fmt: skip
        if f.change == "add":
            if same:
                raise ActionError(f"the vendor now lists {f.symbol} {f.ex_date}: drop its fix")
            known = calendar.session_open(calendar.session_on_or_after(f.ex_date))
            out.append(
                CorporateAction(
                    f"fix:{f.symbol}:{f.ex_date}", f.symbol, "cash_dividend", f.ex_date, None,
                    f.cash, None, None, "praxis:dividend_fixes", known,
                )
            )  # fmt: skip
        else:
            if len(same) != 2 or any(a.cash != f.cash for a in same):
                raise ActionError(f"{f.symbol} {f.ex_date} is no longer listed twice: drop its fix")
            out.remove(max(same, key=lambda a: a.id))
    return out


def held_overnight(actions: Iterable[CorporateAction]) -> tuple[float, float]:
    """What one share bought before these actions has become: shares, and dollars paid out.

    Applied in order of ex-date. On one ex-date a split comes first, so a dividend that day is
    per new share; a dividend from an earlier date is per old share."""
    shares, cash = 1.0, 0.0
    for a in sorted(actions, key=lambda a: (a.ex_date, a.kind != "split", a.id)):
        if a.kind == "split":
            assert a.ratio is not None
            shares *= a.ratio
        else:
            assert a.cash is not None
            cash += shares * a.cash
    return shares, cash


def adjusted_previous_close(close: float, actions: Iterable[CorporateAction]) -> float:
    """The previous close restated for the splits and dividends of the day: what the price
    would open at if nothing else happened."""
    shares, cash = held_overnight(actions)
    result = (close - cash) / shares
    if result <= 0:
        raise ActionError(f"a previous close of {close} adjusts to {result}")
    return result
