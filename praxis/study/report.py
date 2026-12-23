"""Every regression of the study on a set of panels, and the tables that show them."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from datetime import date
from typing import Any

import numpy as np

from praxis import calendar
from praxis.flow import signal
from praxis.flow.facts import AFTERNOON, LAST, Facts
from praxis.study import spec
from praxis.study.panel import OUTCOMES, SOXX_FROM, Panel, build
from praxis.study.signal_test import Estimate, as_json, estimate, judge

LARGEST = 10  # days left out in the last side check


def panels(
    facts: Facts, first: date, last: date, *, from_day: date | None = None
) -> dict[str, Panel]:
    return {n: build(facts, s, first, last, from_day=from_day) for n, s in spec.SAMPLES.items()}


def coverage(
    samples: Mapping[str, Panel], history_from: date, first: date, last: date
) -> dict[str, Any]:
    """What each ETF is missing in ``first..last``: sessions without a row, and rows without
    an outcome. Sessions still inside the first full window aren't expected to have a row. The
    last session has no next one, so it can't miss an overnight outcome."""
    out: dict[str, Any] = {}
    for name, panel in samples.items():
        window = LAST if spec.SAMPLES[name].window == "last" else AFTERNOON
        wanted = OUTCOMES if window is LAST else ("to_close",)
        for i, symbol in enumerate(panel.symbols):
            begin, behind = history_from, signal.VOLUME_SESSIONS + signal.HISTORY
            if symbol == "SOXX" and history_from < SOXX_FROM:
                begin, behind = SOXX_FROM, signal.HISTORY
            open_days = [d for d in calendar.sessions(begin, last) if window.exists(d)]
            days = [d.toordinal() for d in open_days[behind:] if d >= first]
            mine = panel.keep(panel.symbol == i)
            have = {int(d) for d in mine.day}
            gaps = {"row": [d for d in days if d not in have]}
            for outcome in wanted:
                lost = mine.day[np.isnan(getattr(mine, outcome))]
                gaps[outcome] = [int(d) for d in lost
                                 if outcome == "to_close" or d != last.toordinal()]  # fmt: skip
            out[f"{name} {symbol}"] = {
                "sessions": len(days),
                "missing": {k: [date.fromordinal(d).isoformat() for d in v]
                            for k, v in gaps.items() if v},
            }  # fmt: skip
    return out


def uncovered(found: Mapping[str, Any], share: float) -> list[str]:
    """The ETFs and outcomes that miss more than this share of their sessions."""
    return [
        f"{name}: {len(days)} of {c['sessions']} sessions without {what} (from {days[0]})"
        for name, c in found.items()
        for what, days in c["missing"].items()
        if len(days) > share * c["sessions"]
    ]


def without_largest(panel: Panel) -> Panel:
    """Leave out the days with the ten largest pressures."""
    days: list[int] = []
    for i in np.argsort(-np.abs(panel.pressure), kind="stable"):
        if int(panel.day[i]) not in days:
            days.append(int(panel.day[i]))
        if len(days) == LARGEST:
            break
    return panel.keep(~np.isin(panel.day, days))


def evaluate(samples: Mapping[str, Panel]) -> dict[str, Any]:
    """Each hypothesis: the primary estimate, its placebos, the side checks and G1."""
    out: dict[str, Any] = {}
    primary = samples["primary"]
    for h in spec.HYPOTHESES:
        real = estimate(primary, h.outcome, h.sign)
        placebos = {n: estimate(samples[n], h.outcome, h.sign) for n in h.placebos}
        beside: dict[str, Estimate] = {
            "lag-1": estimate(samples["lag-1"], h.outcome, h.sign),
            "with-direxion": estimate(samples["with-direxion"], h.outcome, h.sign),
            "without-10-largest": estimate(without_largest(primary), h.outcome, h.sign),
        }
        out[h.name] = {
            "outcome": h.outcome,
            "predicted_sign": h.sign,
            "level": h.level,
            "real": as_json(real),
            "placebos": {n: as_json(e) for n, e in placebos.items()},
            "beside": {n: as_json(e) for n, e in beside.items()},
            "verdict": asdict(judge(h, real, placebos)),
        }
    return out


def table(h: Mapping[str, Any]) -> list[str]:
    lines = [
        "| Sample | Effect, bp | 95% interval | One-sided p | Years with the predicted sign | "
        "Rows |",
        "|---|---|---|---|---|---|",
    ]
    rows = {"**Primary**": h["real"]}
    rows |= {f"Placebo: {n}": e for n, e in h["placebos"].items()}
    rows |= {f"Beside: {n}": e for n, e in h["beside"].items()}
    for label, e in rows.items():
        half = 1.96 * e["effect_se_bp"]
        low, high = e["effect_bp"] - half, e["effect_bp"] + half
        agree = sum(h["predicted_sign"] * c > 0 for c in e["by_year"].values())
        lines.append(
            f"| {label} | {e['effect_bp']:+.2f} | {low:+.2f} to {high:+.2f} | {e['p']:.3f} | "
            f"{agree} of {len(e['by_year'])} | {e['rows']:,} |"
        )
    return lines
