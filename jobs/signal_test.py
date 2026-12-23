"""Run the signal test on the development period, 2017-2023.

Usage:
    python jobs/signal_test.py power     # step A: could the test find an effect? No result.
    python jobs/signal_test.py result    # step B: the regressions, placebos and G1

Step B refuses to run until step A has been reported for the same data and the same frozen
specification, and until the code is committed. It registers every hypothesis it tests in
``registry/flow_trials.jsonl`` before printing anything.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from praxis import holdout, market
from praxis.config import REPO_ROOT
from praxis.evaluation.trials import Registry
from praxis.flow.facts import Facts
from praxis.market.closing import ClosingStore
from praxis.market.minutes import MinuteStore
from praxis.store.funds import FundStore
from praxis.store.prices import PriceStore
from praxis.store.schema import connect
from praxis.study import spec
from praxis.study.panel import Panel, build
from praxis.study.signal_test import (
    Estimate,
    as_json,
    describe,
    estimate,
    judge,
    power,
)

POWER = Path("reports/power.json")
RESULT = Path("reports/signal_test.json")
LARGEST = 10  # days left out in the last sensitivity check


def load(db: Path, root: Path) -> Facts:
    conn = connect(db)
    return Facts(MinuteStore(root), ClosingStore(conn), PriceStore(conn), FundStore(conn))


def write(path: Path, report: dict[str, Any], text: str) -> None:
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    path.with_suffix(".md").write_text(text, encoding="utf-8", newline="\n")


def committed_version() -> str:
    """The commit of the code, which must be exactly what is on disk."""
    changed = subprocess.run(
        ["git", "status", "--porcelain", "--", "praxis", "jobs", "bindings", "pyproject.toml"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    if changed:
        raise SystemExit(f"commit the code before reading a result:\n{changed}")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True,
                          text=True, check=True)  # fmt: skip
    return head.stdout.strip()


# --- step A ----------------------------------------------------------------------------


def run_power(facts: Facts) -> None:
    needed = ["primary", *sorted({n for h in spec.HYPOTHESES for n in h.placebos})]
    panels = {n: build(facts, spec.SAMPLES[n], *market.DEVELOPMENT) for n in needed}
    panel = panels["primary"]
    found = {h.name: power(panels, h, spec.EFFECTS_BP) for h in spec.HYPOTHESES}
    report = {
        "specification": spec.fingerprint(),
        "panel": panel.digest(),
        "rows": len(panel),
        "days": len(np.unique(panel.day)),
        "mean_abs_r_day_bp": float(np.mean(np.abs(panel.r_day))) * 1e4,
        "regressors": describe(panel),
        "power": found,
    }
    write(POWER, report, power_text(report))
    print(power_text(report))


def power_text(r: dict[str, Any]) -> str:
    lines = [
        "# Step A: could the test find an effect?",
        "",
        "Written before any result was read. Each day's outcomes had their direction drawn at "
        f"random, {spec.SIMULATIONS:,} times, and an effect of a known size was added. An "
        "effect of X bp means a trade earns X bp more when flow intensity is one standard "
        "deviation above usual.",
        "",
        f"{r['rows']:,} rows on {r['days']:,} days.",
        "",
        "Share of simulations that pass all of G1 (in brackets: the significance mark alone):",
        "",
        "| Effect | " + " | ".join(r["power"]) + " |",
        "|---|" + "---|" * len(r["power"]),
    ]
    for i, x in enumerate(spec.EFFECTS_BP):
        cells = " | ".join(
            f"{v[i]['g1']:.0%} ({v[i]['significant']:.0%})" for v in r["power"].values()
        )
        lines.append(f"| {x:g} bp | {cells} |")
    at_two = {n: next(x["g1"] for x in v if x["effect_bp"] == 2) for n, v in r["power"].items()}
    weak = [n for n, share in at_two.items() if share < 0.5]
    lines += ["", "The plan asks whether an effect of about 2 bp could be found. "
              + (f"For {', '.join(weak)} it mostly could not, so a failure there is "
                 "inconclusive and doesn't show that there is no effect." if weak
                 else "It mostly could.")]  # fmt: skip
    lines += [
        "",
        "How much flow intensity varies, and how closely the signal follows the day's return:",
        "",
        "| ETF | Rows | Intensity, spread relative to its mean | Correlation of day's return "
        "and pressure |",
        "|---|---|---|---|",
    ]
    for s, v in r["regressors"].items():
        if isinstance(v, dict):
            lines.append(f"| {s} | {v['rows']:,} | {v['intensity_cv']:.2f} | "
                         f"{v['corr_r_and_pressure']:.2f} |")  # fmt: skip
    left = r["regressors"]["share_of_z_r_left_after_other_regressors"]
    lines += ["", f"The other regressors leave {left:.0%} of `z(I) * r_day` unexplained."]
    return "\n".join(lines) + "\n"


# --- step B ----------------------------------------------------------------------------


def without_largest(panel: Panel) -> Panel:
    """Leave out the days with the ten largest pressures."""
    days: list[int] = []
    for i in np.argsort(-np.abs(panel.pressure), kind="stable"):
        if int(panel.day[i]) not in days:
            days.append(int(panel.day[i]))
        if len(days) == LARGEST:
            break
    return panel.keep(~np.isin(panel.day, days))


def run_result(facts: Facts) -> None:
    code = committed_version()
    if not POWER.exists():
        raise SystemExit("run step A first")
    before = json.loads(POWER.read_text(encoding="utf-8"))
    panels = {n: build(facts, s, *market.DEVELOPMENT) for n, s in spec.SAMPLES.items()}
    primary = panels["primary"]
    if before["specification"] != spec.fingerprint() or before["panel"] != primary.digest():
        raise SystemExit("step A was run on other data or another specification: run it again")
    assert max(int(p.day.max()) for p in panels.values()) < holdout.START.toordinal()

    registry = Registry(REPO_ROOT / "registry" / "flow_trials.jsonl")
    hypotheses: dict[str, Any] = {}
    for h in spec.HYPOTHESES:
        real = estimate(primary, h.outcome, h.sign)
        placebos = {n: estimate(panels[n], h.outcome, h.sign) for n in h.placebos}
        verdict = judge(h, real, placebos)
        beside: dict[str, Estimate] = {
            "lag-1": estimate(panels["lag-1"], h.outcome, h.sign),
            "with-direxion": estimate(panels["with-direxion"], h.outcome, h.sign),
            "without-10-largest": estimate(without_largest(primary), h.outcome, h.sign),
        }
        registry.record_run(
            f"signal {h.name}",
            {"kind": "regression", "specification": spec.fingerprint(), "period": "development",
             "hypothesis": h.name},
            {"c": real.c, "se": real.se, "p_one_sided": real.p, "effect_bp": real.effect_bp,
             "years_agreeing": verdict.years_agreeing, "passed": float(verdict.passed)},
            code_version=code,
        )  # fmt: skip
        hypotheses[h.name] = {
            "outcome": h.outcome,
            "predicted_sign": h.sign,
            "level": h.level,
            "real": as_json(real),
            "placebos": {n: as_json(e) for n, e in placebos.items()},
            "beside": {n: as_json(e) for n, e in beside.items()},
            "verdict": asdict(verdict),
        }
    report = {
        "period": "development, 2017-2023",
        "specification": spec.fingerprint(),
        "code": code,
        "panels": {n: p.digest() for n, p in panels.items()},
        "hypotheses": hypotheses,
    }
    write(RESULT, report, result_text(report))
    print(result_text(report))


def result_text(report: dict[str, Any]) -> str:
    lines = [
        "# The signal test",
        "",
        f"Period: {report['period']}. Specification `{report['specification']}`, code "
        f"`{report['code'][:7]}`. The effect is what one standard deviation more flow "
        "intensity adds to a trade in the day's direction, on an average day.",
        "",
    ]
    for name, h in report["hypotheses"].items():
        v = h["verdict"]
        direction = "positive" if h["predicted_sign"] > 0 else "negative"
        lines += [
            f"## {name}: {'passes' if v['passed'] else 'does not pass'}",
            "",
            f"Predicted: {direction}. Needs p below {h['level']}.",
            "",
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
        marks = {"Significant": v["significant"], "Stable across years": v["stable"],
                 "Placebos clean": v["placebos_clean"]}  # fmt: skip
        verdicts = [f"{k}: {'yes' if ok else 'no'}." for k, ok in marks.items()]
        lines += ["", " ".join(verdicts), ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Run the signal test.")
    ap.add_argument("step", choices=("power", "result"))
    ap.add_argument("--db", type=Path, default=Path("data/praxis.sqlite"))
    ap.add_argument("--root", type=Path, default=Path("data/minutes"))
    args = ap.parse_args()
    facts = load(args.db, args.root)
    if args.step == "power":
        run_power(facts)
    else:
        run_result(facts)


if __name__ == "__main__":
    main()
