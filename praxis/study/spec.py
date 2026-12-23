"""Everything about the signal test that was fixed before its result was read.

The commit that adds this file comes before the run that reads a result, and
``fingerprint`` of these values is stored with every registered result.

Hypotheses
    H1, pressure: ``c > 0`` for the return from 15:31 to the close.
    H2, reversal: ``c < 0`` for the return from the close to the next open, or to the next
    close. Two chances to pass, so each needs half the significance level.

G1 passes for a hypothesis when all of these hold:
    1. ``c`` has the predicted sign and its one-sided p-value is below ``LEVEL``;
    2. ``c`` has that sign in at least ``YEARS_NEEDED`` of the seven years 2017-2023;
    3. no placebo's ``c`` is significant at ``PLACEBO_LEVEL`` in the predicted direction, and
       the real ``c`` is larger in that direction than every placebo's.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass

from praxis.flow.signal import ASSET_LAG, HISTORY, VOLUME_SESSIONS

PRIMARY = ("QQQ", "SPY", "IWM", "DIA")
YEARS = tuple(range(2017, 2024))
REFERENCE_YEAR = 2017
YEARS_NEEDED = 5
PLACEBO_LEVEL = 0.05


@dataclass(frozen=True)
class Hypothesis:
    name: str
    outcome: str
    sign: int  # the predicted sign of c
    level: float
    placebos: tuple[str, ...]


HYPOTHESES = (
    Hypothesis("H1", "to_close", +1, 0.05, ("afternoon", "unrelated", "midcap")),
    Hypothesis("H2-open", "next_open", -1, 0.025, ("unrelated", "midcap")),
    Hypothesis("H2-close", "next_close", -1, 0.025, ("unrelated", "midcap")),
)


@dataclass(frozen=True)
class Sample:
    """Which rows go into one regression. ``borrow`` takes another ETF's flow intensity."""

    name: str
    symbols: tuple[str, ...]
    window: str = "last"
    lag: int = ASSET_LAG
    direxion: bool = False
    borrow: str | None = None


SAMPLES = {
    s.name: s
    for s in (
        Sample("primary", PRIMARY),
        # Placebos: the same regression where forced flow shouldn't matter.
        Sample("afternoon", PRIMARY, window="afternoon"),
        Sample("unrelated", ("XLP", "VIG", "USMV"), borrow="QQQ"),
        Sample("midcap", ("MDY",)),
        # Reported next to the result. Neither can change whether G1 passes.
        Sample("lag-1", PRIMARY, lag=1),
        Sample("with-direxion", ("QQQ", "SPY", "IWM", "DIA", "SOXX"), direxion=True),
    )
}

TIMING = (
    "the signal is read 30 minutes before the close (12:30 on early closes); entry is the open "
    "of the first bar from one minute later, at most five minutes later still; exit is the "
    "listing exchange's closing auction. The afternoon placebo follows the same steps from "
    "14:00 and ends with the last trade before 14:30, so it also starts one minute in"
)

MODEL = (
    "outcome = a_etf + b_etf * r_day + d_year * r_day + e * z(I) + c * z(I) * r_day; "
    "z over the previous 252 sessions of the same ETF; ordinary least squares, standard "
    "errors clustered by day, normal p-values; c by year from the same regression with "
    "one c for each year"
)

# Step A judges every simulation by all of G1, placebos included. An effect of X bp means a
# trade earns X bp more when flow intensity is one standard deviation above usual, on a day
# with the average absolute return.
EFFECTS_BP = (0.0, 1.0, 2.0, 3.0, 5.0)
SIMULATIONS = 1000
POWER_SEED = 20261223


def frozen() -> dict[str, object]:
    return {
        "model": MODEL,
        "timing": TIMING,
        "hypotheses": [asdict(h) for h in HYPOTHESES],
        "samples": [asdict(s) for s in SAMPLES.values()],
        "years": YEARS,
        "reference_year": REFERENCE_YEAR,
        "years_needed": YEARS_NEEDED,
        "placebo_level": PLACEBO_LEVEL,
        "asset_lag": ASSET_LAG,
        "history": HISTORY,
        "volume_sessions": VOLUME_SESSIONS,
        "simulations": SIMULATIONS,
        "seed": POWER_SEED,
    }


def fingerprint() -> str:
    text = json.dumps(frozen(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]
