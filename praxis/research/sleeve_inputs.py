"""The four P12a sleeves, built once from the stores, shared by the improvement round
(``jobs/p12a.py``) and the shadow books (``jobs/shadow.py``) so both run the same code."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from typing import Any

from praxis.backtest.costs import CostModel
from praxis.backtest.data import MemoryPrices
from praxis.backtest.pit import Fundamentals, PointInTime
from praxis.ingest.sec_events import Release
from praxis.quarters import Quarters, revisions
from praxis.signals.sleeves import (
    Drift,
    History,
    Quality,
    RevisionSleeve,
    RiskFactorStability,
    issuer_quarter_events,
)
from praxis.store.facts import FactStore
from praxis.text.finbert import MODEL, REVISION
from praxis.text.signals import TextHistory
from praxis.text.store import TextStore
from praxis.universe import CikMap, Universe

Sleeve = Callable[[PointInTime, Sequence[str]], dict[str, float]]

# The cost stress of P12a's rule C and the shadow books' rule 4: 10 bp one way, 100 bp a
# year borrow.
STRESS = CostModel(half_spread_bps=5.0, slippage_bps=5.0, borrow_bps_per_year=100.0)
EVERYTHING = datetime(2100, 1, 1, tzinfo=UTC)


class Cached:
    """A sleeve computed once per decision and stock list, shared by every configuration.
    Anything else (an event sleeve's ``changes_on``) is the sleeve's own."""

    def __init__(self, sleeve: Sleeve):
        self.sleeve = sleeve
        self.cache: dict[tuple[date, tuple[str, ...]], dict[str, float]] = {}

    def __call__(self, pit: PointInTime, tickers: Sequence[str]) -> dict[str, float]:
        key = (pit.session, tuple(sorted(tickers)))
        if key not in self.cache:
            self.cache[key] = self.sleeve(pit, tickers)
        return self.cache[key]

    def __getattr__(self, name: str) -> Any:
        return getattr(self.sleeve, name)


def build_sleeves(
    facts: FactStore,
    fundamentals: Fundamentals,
    releases: Sequence[Release],
    text: TextStore,
    universe: Universe,
    ciks: CikMap,
    market: MemoryPrices,
) -> tuple[dict[str, Sleeve], Drift]:
    """The sleeves by name, and the drift sleeve itself for its diagnostics. Every input
    is read later through ``available_at``, so loading all of it here looks at nothing
    early."""
    filings = {c: facts.filings(c) for c in fundamentals.facts}
    quarters = {c: Quarters.from_facts(f.facts) for c, f in fundamentals.facts.items()}
    events = {c: revisions(filings[c], fundamentals.facts[c].facts, q) for c, q in quarters.items()}
    texts = TextHistory({c: text.features(c, EVERYTHING, MODEL, REVISION) for c in text.ciks()})
    history = History(universe, ciks, fundamentals.sectors)
    drift = Drift(issuer_quarter_events(releases, filings), history, market)
    sleeves: dict[str, Sleeve] = {
        "quality": Cached(Quality(quarters, history)),
        "revision": Cached(RevisionSleeve(events, ciks)),
        "drift": Cached(drift),
        "risk_factor_stability": Cached(RiskFactorStability(texts, ciks)),
    }
    return sleeves, drift
