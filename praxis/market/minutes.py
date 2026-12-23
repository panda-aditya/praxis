"""Raw one-minute bars of the regular session, one compressed file per symbol and year.

A bar is stamped with the minute it starts and is knowable when that minute ends. Only
minutes from the open up to the close are kept: the closing auction prints after the last
minute and is stored on its own (``praxis.market.closing``), and extended hours aren't used.

A minute without trades has no bar. That is normal for a quiet ETF, so a missing minute is
counted in the coverage report and never filled in.

Files are written once. A second download that disagrees with a stored file raises, so a
result can't change because the vendor changed its history.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from praxis import calendar, holdout
from praxis.timeutil import LookAheadError, require_utc

FIELDS = ("open", "high", "low", "close", "volume", "vwap")
MINUTE = 60


class MissingMinutesError(LookupError):
    pass


@dataclass(frozen=True)
class Minutes:
    """Bars in time order. ``start`` and ``available_at`` are seconds since 1970, UTC."""

    start: NDArray[np.int64]
    available_at: NDArray[np.int64]
    open: NDArray[np.float64]
    high: NDArray[np.float64]
    low: NDArray[np.float64]
    close: NDArray[np.float64]
    volume: NDArray[np.float64]
    vwap: NDArray[np.float64]

    def __len__(self) -> int:
        return len(self.start)

    def slice(self, lo: int, hi: int) -> Minutes:
        return Minutes(*(getattr(self, f)[lo:hi] for f in self.__dataclass_fields__))

    def between(self, first: datetime, before: datetime) -> Minutes:
        """The bars whose minute starts in ``first <= start < before``."""
        lo, hi = np.searchsorted(self.start, [_seconds(first), _seconds(before)])
        return self.slice(int(lo), int(hi))


def _seconds(t: datetime) -> int:
    return int(require_utc(t).timestamp())


def parse(rows: list[dict[str, Any]]) -> Minutes:
    """Vendor rows to bars, keeping only the regular session's minutes."""
    kept: dict[int, tuple[float, ...]] = {}
    for r in rows:
        t = datetime.fromisoformat(str(r["t"]).replace("Z", "+00:00"))
        day = t.astimezone(calendar.NEW_YORK).date()
        holdout.check(day)
        if not calendar.is_session(day):
            continue
        if not calendar.session_open(day) <= t < calendar.session_close(day):
            continue
        bar = tuple(float(r[k]) for k in ("o", "h", "l", "c", "v", "vw"))
        o, h, low, c, v, vw = bar
        if not (0 < low <= min(o, c) and max(o, c) <= h and v > 0 and vw > 0):
            raise ValueError(f"bad minute bar {r}")
        s = _seconds(t)
        if s % MINUTE:
            raise ValueError(f"a bar that doesn't start on a minute: {r}")
        if s in kept and kept[s] != bar:
            raise ValueError(f"two different bars for one minute: {r}")
        kept[s] = bar
    start = np.array(sorted(kept), dtype=np.int64)
    data = np.array([kept[int(s)] for s in start], dtype=np.float64).reshape(-1, len(FIELDS))
    return Minutes(start, start + MINUTE, *(data[:, i] for i in range(len(FIELDS))))


def digest(m: Minutes) -> str:
    h = hashlib.sha256()
    for f in m.__dataclass_fields__:
        h.update(np.ascontiguousarray(getattr(m, f)).tobytes())
    return h.hexdigest()


class MinuteStore:
    def __init__(self, root: Path):
        self.root = root
        self._loaded: dict[tuple[str, int], Minutes] = {}

    def path(self, symbol: str, year: int) -> Path:
        return self.root / symbol / f"{year}.npz"

    def write(self, symbol: str, year: int, bars: Minutes) -> None:
        self._check_dates(symbol, year, bars.start)
        path = self.path(symbol, year)
        if path.exists():
            if digest(self.year(symbol, year)) != digest(bars):
                raise ValueError(f"{path} differs from this download and is not replaced")
            return
        buffer = io.BytesIO()
        np.savez_compressed(buffer, **{f: getattr(bars, f) for f in bars.__dataclass_fields__})
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        part.write_bytes(buffer.getvalue())
        part.replace(path)

    def year(self, symbol: str, year: int) -> Minutes:
        """A whole file, with no regard to the decision time: for checks and tests only."""
        holdout.check(date(year, 12, 31), symbol)
        key = (symbol, year)
        if key not in self._loaded:
            path = self.path(symbol, year)
            if not path.exists():
                raise MissingMinutesError(f"no minute bars for {symbol} in {year}")
            with np.load(path) as f:
                # Each array is read only when asked for: check the dates before any price.
                self._check_dates(symbol, year, f["start"])
                self._loaded[key] = Minutes(*(f[k] for k in Minutes.__dataclass_fields__))
        return self._loaded[key]

    @staticmethod
    def _check_dates(symbol: str, year: int, start: NDArray[np.int64]) -> None:
        for t in (start.min(), start.max()) if len(start) else ():
            day = datetime.fromtimestamp(int(t), UTC).astimezone(calendar.NEW_YORK).date()
            holdout.check(day, symbol)
            if day.year != year:
                raise ValueError(f"{symbol}: a bar of {day} in the file for {year}")

    def session(
        self,
        symbol: str,
        session: date,
        at: datetime,
        *,
        first: datetime | None = None,
        before: datetime | None = None,
    ) -> Minutes:
        """The session's bars whose minute starts in ``first <= start < before`` (by default
        the whole session), for a decision at ``at``. Raises if any part of that window ends
        after ``at``, whether or not a bar happens to be there."""
        holdout.check(session, symbol)
        opens, closes = calendar.session_open(session), calendar.session_close(session)
        first, before = first or opens, before or closes
        if not opens <= first <= before <= closes:
            raise ValueError(f"{first} to {before} is outside the session {session}")
        if before > require_utc(at):
            raise LookAheadError(f"{symbol} {session}: minutes up to {before} aren't known at {at}")
        got = self.year(symbol, session.year).between(first, before)
        if len(got) and int(got.available_at[-1]) > _seconds(at):
            raise LookAheadError(f"{symbol} {session}: a bar becomes known after {at}")
        return got


def signal_time(session: date) -> datetime:
    """Half an hour before the close: 15:30 in New York, 12:30 on an early-close day."""
    return calendar.session_close(session) - timedelta(minutes=30)
