"""The order-book days on disk and their fixed split (P14 to P16).

Days are split whole, fixed before any result: the 2019 and 2020 days train, the 2021 days
validate, and the 2025 and 2026 days test. The stocks are LOBSTER's five.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from praxis.lob import features as F

SYMBOLS = ("AAPL", "AMZN", "GOOG", "INTC", "MSFT")


def split_of(day: date) -> str:
    if day.year <= 2020:
        return "train"
    if day.year == 2021:
        return "validation"
    return "test"


def days(itch: Path) -> list[date]:
    """Every processed day (one with a manifest)."""
    if not itch.exists():
        return []
    return sorted(
        date.fromisoformat(d.name) for d in itch.iterdir() if (d / "manifest.json").exists()
    )


# Bumped whenever ``features.states`` changes what it records, so an old cache is never read.
# 2: market hours from each file's own system events (a half day ends at its early close).
STATES_VERSION = 2


def cached_states(itch: Path, cache: Path, day: date, symbol: str) -> F.States:
    """The stock-day's event clock, built once and kept as
    ``<cache>/v<STATES_VERSION>/<day>/<stock>.npz``."""
    path = cache / f"v{STATES_VERSION}" / str(day) / f"{symbol}.npz"
    if not path.exists():
        F.save(F.states(itch / str(day) / f"{symbol}.itch.gz"), path)
    return F.load(path)
