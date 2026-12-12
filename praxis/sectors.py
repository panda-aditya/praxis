"""Point-in-time sectors from SEC SIC codes.

A company's sector at a decision time comes from the SIC code in the header of its latest
filing available by then, so a company that changes industry moves sector on the day the
filing that shows it becomes usable. Today's classification is never applied to the past.

Sectors follow the Fama-French 12-industry scheme (Kenneth R. French data library,
``Siccodes12``), a fixed public mapping from SIC ranges. SIC codes outside every range fall
in "Other", as in the original definition.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable
from datetime import datetime

from praxis.timeutil import require_utc

# (code, name, inclusive SIC ranges)
FF12: tuple[tuple[str, str, tuple[tuple[int, int], ...]], ...] = (
    ("NoDur", "Consumer non-durables",
     ((100, 999), (2000, 2399), (2700, 2749), (2770, 2799), (3100, 3199), (3940, 3989))),
    ("Durbl", "Consumer durables",
     ((2500, 2519), (2590, 2599), (3630, 3659), (3710, 3711), (3714, 3714), (3716, 3716),
      (3750, 3751), (3792, 3792), (3900, 3939), (3990, 3999))),
    ("Manuf", "Manufacturing",
     ((2520, 2589), (2600, 2699), (2750, 2769), (3000, 3099), (3200, 3569), (3580, 3629),
      (3700, 3709), (3712, 3713), (3715, 3715), (3717, 3749), (3752, 3791), (3793, 3799),
      (3830, 3839), (3860, 3899))),
    ("Enrgy", "Energy", ((1200, 1399), (2900, 2999))),
    ("Chems", "Chemicals", ((2800, 2829), (2840, 2899))),
    ("BusEq", "Business equipment",
     ((3570, 3579), (3660, 3692), (3694, 3699), (3810, 3829), (7370, 7379))),
    ("Telcm", "Telecom", ((4800, 4899),)),
    ("Utils", "Utilities", ((4900, 4949),)),
    ("Shops", "Wholesale and retail", ((5000, 5999), (7200, 7299), (7600, 7699))),
    ("Hlth", "Healthcare", ((2830, 2839), (3693, 3693), (3840, 3859), (8000, 8099))),
    ("Money", "Finance", ((6000, 6999),)),
)  # fmt: skip
OTHER = "Other"
SECTORS: tuple[str, ...] = (*(code for code, _, _ in FF12), OTHER)


def sector_of_sic(sic: int) -> str:
    for code, _, ranges in FF12:
        if any(lo <= sic <= hi for lo, hi in ranges):
            return code
    return OTHER


class SectorHistory:
    """One company's SIC codes over time, from (available_at, SIC) pairs in the order the
    filings became usable. Of filings usable at the same time, the last one given wins."""

    def __init__(self, history: Iterable[tuple[datetime, int]]):
        pairs = sorted(((require_utc(t), sic) for t, sic in history), key=lambda p: p[0])
        self._times = [t for t, _ in pairs]
        self._sics = [sic for _, sic in pairs]

    def sic(self, as_of: datetime) -> int | None:
        """The SIC code known at ``as_of``, or None before the first filing."""
        i = bisect_right(self._times, require_utc(as_of))
        return self._sics[i - 1] if i else None

    def sector(self, as_of: datetime) -> str | None:
        sic = self.sic(as_of)
        return sector_of_sic(sic) if sic is not None else None
