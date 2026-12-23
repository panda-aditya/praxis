"""The date lock on the holdout period.

Prices and returns from 2 January 2024 on stay closed until everything about the study is
frozen and one unlock is registered. The lock is checked where prices enter, not where they
are used, so no caller can forget it:

- every market-data request must name an end before the holdout, or it isn't sent;
- the price stores refuse to write or read a holdout session, and refuse to open a file that
  already holds one.

The unlock is a row named ``holdout-unlock`` in ``registry/flow_trials.jsonl``. That file is
hash-chained and append-only, so opening the holdout leaves a record that can't be removed.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from praxis import chain
from praxis.calendar import NEW_YORK
from praxis.config import REPO_ROOT

START = date(2024, 1, 2)
UNLOCK = "holdout-unlock"
REGISTRY = REPO_ROOT / "registry" / "flow_trials.jsonl"


class HoldoutError(RuntimeError):
    pass


def is_open() -> bool:
    """Whether the registered unlock exists. A registry with a broken chain raises."""
    if not REGISTRY.exists():
        return False
    stat = REGISTRY.stat()
    return _unlocked(REGISTRY, stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=8)
def _unlocked(path: Path, mtime: int, size: int) -> bool:
    return any(
        r["name"] == UNLOCK and r["config"].get("holdout_start") == START.isoformat()
        for r in chain.read(path)
    )


def check(day: date, what: str = "prices") -> None:
    """Raise if ``day`` is in the holdout and the holdout is closed. A time counts as its
    date in New York."""
    if isinstance(day, datetime):
        if day.tzinfo is None:
            raise ValueError(f"naive datetime {day!r}")
        day = day.astimezone(NEW_YORK).date()
    if day >= START and not is_open():
        raise HoldoutError(f"{what} for {day}: the holdout from {START} on is closed")


def last_open_day() -> date:
    """The last date that may be read now."""
    return date.max if is_open() else START - timedelta(days=1)


def check_request(path: str, params: Mapping[str, str]) -> None:
    """Raise unless a market-data request stays before the holdout. A request without an end
    means "up to now", so it is refused too, as are prices adjusted for later events."""
    if is_open():
        return
    for key in ("start", "end"):
        text = params.get(key)
        if not text:
            raise HoldoutError(f"{path} without {key!r}: the holdout from {START} on is closed")
        moment = datetime.fromisoformat(text) if "T" in text else date.fromisoformat(text)
        check(moment, path)
    if params.get("adjustment", "raw") != "raw":
        raise HoldoutError(f"{path}: adjusted prices carry events from the holdout")
