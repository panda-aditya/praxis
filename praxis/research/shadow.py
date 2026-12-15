"""Prospective shadow books: candidates and the rule for a switch, fixed on 2026-12-15.

Every year of the 2017-2025 backtest has been judged many times, so the next model is
chosen on sessions nobody has seen. Each candidate runs from :data:`START` as a simulated
book through the backtest engine, with the incumbent's costs, capital, constraints and
opening-auction fills, every input read point in time. A nightly job recomputes each book
from the start and appends each new session to ``journal/shadow.jsonl`` (hash-chained,
never edited); a recorded session that later recomputes differently is not rewritten, the
difference is appended.

Rule, fixed with the candidates. Judged on the sessions :data:`JUDGED_FROM` to
:data:`JUDGED_TO`, at the first run after the last of them. A challenger qualifies only if:

1. its cumulative net return beats the incumbent book's over the period (paired, on
   identical sessions);
2. its paired monthly return is positive in at least :data:`MIN_MONTHS_AHEAD` of 12;
3. its maximum drawdown is at most :data:`MAX_EXTRA_DRAWDOWN` deeper than the incumbent's;
4. its paired return stays positive under the cost stress (10 bp one-way, 100 bp a year
   borrow);
5. its record has no unresolved recomputation difference.

If more than one qualifies, the largest paired return is proposed. With three challengers
one can pass by luck, so a person decides any switch. Not allowed: adding, dropping or
changing a candidate after :data:`START`, or ending the test early.
"""

from __future__ import annotations

from datetime import date

from praxis.portfolio.strategy import INCUMBENT

START = date(2026, 12, 16)  # first decision at the 2026-12-31 close
JUDGED_FROM = date(2027, 1, 4)  # first fills, at that session's open
JUDGED_TO = date(2027, 12, 31)
MIN_MONTHS_AHEAD = 7
MAX_EXTRA_DRAWDOWN = 0.02

# Blends as registered by P12a (jobs/p12a.py), unchanged.
CANDIDATES: dict[str, dict[str, float]] = {
    "incumbent": {INCUMBENT: 1.0},
    "risk_factor_stability_alone": {"risk_factor_stability": 1.0},
    "risk_factor_stability_blend": {INCUMBENT: 0.75, "risk_factor_stability": 0.25},
    "fixed_blend": {
        INCUMBENT: 0.5,
        "quality": 0.125,
        "revision": 0.125,
        "drift": 0.125,
        "risk_factor_stability": 0.125,
    },
}
BASELINE = "incumbent"
