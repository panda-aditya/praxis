"""One row per ETF and session: the signal, its standardised intensity, and what followed."""

from __future__ import annotations

import hashlib
import math
import statistics
from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from datetime import date
from functools import partial

import numpy as np

from praxis import calendar, holdout
from praxis.flow import signal
from praxis.flow.facts import (
    AFTERNOON,
    EARLIER,
    LAST,
    PROSHARES,
    WITH_DIREXION,
    Facts,
    NoPriceError,
)
from praxis.store.funds import MissingFundDataError
from praxis.study.regression import Design, Floats, Ints
from praxis.study.spec import REFERENCE_YEAR, Sample

OUTCOMES = ("to_close", "next_open", "next_close")
SOXX_FROM = date(2021, 8, 25)  # SOXL followed another index before


@dataclass(frozen=True)
class Panel:
    """Rows in order of session, then ETF. An outcome that doesn't exist is NaN."""

    symbols: tuple[str, ...]
    symbol: Ints  # an index into ``symbols``
    day: Ints  # date.toordinal()
    year: Ints
    r_day: Floats
    intensity: Floats
    z: Floats
    pressure: Floats
    to_close: Floats
    next_open: Floats
    next_close: Floats

    def __len__(self) -> int:
        return len(self.day)

    def keep(self, mask: np.ndarray) -> Panel:
        return replace(self, **{f.name: getattr(self, f.name)[mask] for f in fields(self)
                                if f.name != "symbols"})  # fmt: skip

    def digest(self) -> str:
        h = hashlib.sha256(",".join(self.symbols).encode())
        for f in fields(self):
            if f.name != "symbols":
                h.update(np.ascontiguousarray(getattr(self, f.name)).tobytes())
        return h.hexdigest()


def _or_nan(outcome: Callable[[], signal.Outcome], last: date) -> float:
    """NaN if there was no fill, or if the trade would end after the period."""
    try:
        got = outcome()
    except (NoPriceError, holdout.HoldoutError):
        return math.nan
    return got.value if got.ended <= last else math.nan


def build(
    facts: Facts, sample: Sample, first: date, last: date, *, from_day: date | None = None
) -> Panel:
    """Rows from ``first`` to ``last`` with a full window behind them. A trade that ends
    after ``last`` has no outcome. ``from_day`` drops earlier rows but keeps their history."""
    window = LAST if sample.window == "last" else AFTERNOON
    issuers = WITH_DIREXION if sample.direxion else PROSHARES
    days = [d for d in calendar.sessions(first, last) if window.exists(d)]
    warm = calendar.sessions(first, last)[signal.VOLUME_SESSIONS]
    rows: list[tuple[float, ...]] = []
    for index, symbol in enumerate(sample.symbols):
        history: list[float | None] = []  # one entry per session, None where it has no signal
        for d in days:
            if d < warm or (symbol == "SOXX" and d < SOXX_FROM):
                continue
            try:
                s = signal.compute(facts, symbol, d, window=window, lag=sample.lag,
                                   issuers=issuers, intensity_of=sample.borrow)  # fmt: skip
            except (NoPriceError, MissingFundDataError):
                history.append(None)
                continue
            past = [x for x in history[-signal.HISTORY :] if x is not None]
            history.append(s.intensity)
            if len(past) < signal.HISTORY or (from_day is not None and d < from_day):
                continue
            z = (s.intensity - statistics.fmean(past)) / statistics.stdev(past)
            to_close = _or_nan(partial(signal.window_return, facts, symbol, d, window), last)
            to_open = next_close = math.nan
            if window is LAST and d < last:
                to_open = _or_nan(partial(signal.reversal_to_open, facts, symbol, d), last)
                next_close = _or_nan(partial(signal.reversal_to_close, facts, symbol, d), last)
            rows.append((index, d.toordinal(), d.year, s.r_day, s.intensity, z, s.pressure,
                         to_close, to_open, next_close))  # fmt: skip
    rows.sort(key=lambda r: (r[1], r[0]))
    a = np.array(rows, dtype=np.float64).reshape(-1, 10)
    symbol_, day, year = (a[:, i].astype(np.int64) for i in range(3))
    return Panel(sample.symbols, symbol_, day, year, *(a[:, i] for i in range(3, 10)))


def half_hour_earlier(facts: Facts, panel: Panel) -> Panel:
    """The same rows with everything moved half an hour back: the day's return up to 15:00,
    and the return from 15:01 to 15:30. Flow intensity is unchanged, because it uses nothing
    from the day itself. Shows whether the move comes before the study's entry."""
    r, out = np.empty(len(panel)), np.empty(len(panel))
    for i in range(len(panel)):
        symbol, day = panel.symbols[panel.symbol[i]], date.fromordinal(int(panel.day[i]))
        r[i] = signal.day_return(facts, symbol, day, EARLIER.start(day))
        entry = facts.entry_price(symbol, day, EARLIER).value
        out[i] = facts.last_price(symbol, day, EARLIER.end(day)).value / entry - 1
    nothing = np.full(len(panel), math.nan)
    return replace(
        panel, r_day=r, pressure=panel.intensity * r, to_close=out,
        next_open=nothing, next_close=nothing,
    )  # fmt: skip


def design(panel: Panel, *, c_by_year: bool = False) -> Design:
    """The regressors of the frozen model. Years and ETFs without rows get no column."""
    columns: list[Floats] = []
    names: list[str] = []
    r = panel.r_day
    for i, s in enumerate(panel.symbols):
        mine = (panel.symbol == i).astype(np.float64)
        if mine.any():
            columns += [mine, mine * r]
            names += [f"a_{s}", f"b_{s}"]
    years = sorted(set(panel.year.tolist()))
    reference = REFERENCE_YEAR if REFERENCE_YEAR in years else years[0]
    for y in years:
        if y != reference:
            columns.append((panel.year == y) * r)
            names.append(f"d_{y}")
    columns.append(panel.z)
    names.append("e")
    if c_by_year:
        for y in years:
            columns.append((panel.year == y) * panel.z * r)
            names.append(f"c_{y}")
    else:
        columns.append(panel.z * r)
        names.append("c")
    return Design(np.column_stack(columns), names, panel.day)
