"""The filing-text features as cross-sectional signals, read point in time.

Each signal is a ``Factor`` (``praxis.signals.factors``): given a ``PointInTime`` view and
the members to score, it returns a raw value per ticker. A ticker's value comes from its
company's most recent filing whose ``available_at`` is at or before the decision time and
whose feature is defined, provided that filing is not older than the signal's ``max_age``.

The direction of each signal is fixed here, before any result is seen, from the literature:

- ``mdna_tone``: higher MD&A tone, higher expected return.
- ``mdna_tone_change``: tone rising since the previous filing of the same form, higher.
- ``risk_factor_stability``: minus how much Risk Factors changed ("Lazy Prices": firms that
  change their filings go on to do worse), so a stable filing scores higher.
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from praxis.backtest.pit import PointInTime
from praxis.signals.factors import Factor
from praxis.text.features import TextFeatures
from praxis.universe import CikMap


@dataclass(frozen=True)
class TextSignal:
    feature: str  # a TextFeatures field
    sign: float  # +1 or -1: which direction counts as better
    max_age: timedelta  # how old the filing it comes from may be


SIGNALS: dict[str, TextSignal] = {
    "mdna_tone": TextSignal("tone", +1.0, timedelta(days=200)),
    "mdna_tone_change": TextSignal("tone_change", +1.0, timedelta(days=200)),
    # Risk Factors change mostly in the annual 10-K; most 10-Qs only say nothing changed.
    "risk_factor_stability": TextSignal("risk_change", -1.0, timedelta(days=400)),
}


class TextHistory:
    """Every company's text features, kept in order of ``available_at``."""

    def __init__(self, by_cik: Mapping[str, Iterable[TextFeatures]]):
        self._rows: dict[str, list[TextFeatures]] = {}
        self._times: dict[str, list[datetime]] = {}
        for cik, rows in by_cik.items():
            ordered = sorted(rows, key=lambda f: (f.available_at, f.accn))
            self._rows[cik] = ordered
            self._times[cik] = [f.available_at for f in ordered]

    def value(self, cik: str, feature: str, at: datetime, max_age: timedelta) -> float | None:
        """The feature from the newest filing available at ``at`` that defines it, if that
        filing became available within ``max_age`` of ``at``."""
        rows = self._rows.get(cik)
        if not rows:
            return None
        i = bisect.bisect_right(self._times[cik], at)
        for f in reversed(rows[:i]):
            if at - f.available_at > max_age:
                return None
            v = getattr(f, feature)
            if v is not None:
                return float(v)
        return None


def text_factor(history: TextHistory, ciks: CikMap, signal: TextSignal) -> Factor:
    def factor(pit: PointInTime, tickers: Iterable[str]) -> dict[str, float]:
        at = pit.decision_time
        out: dict[str, float] = {}
        for t in tickers:
            cik = ciks.cik(t, pit.session)
            if cik is None:
                continue
            v = history.value(cik, signal.feature, at, signal.max_age)
            if v is not None:
                out[t] = signal.sign * v
        return out

    return factor


def text_factors(history: TextHistory, ciks: CikMap) -> dict[str, Factor]:
    return {name: text_factor(history, ciks, s) for name, s in SIGNALS.items()}
