"""Run the signal test on the development period, 2017-2023.

Usage:
    python jobs/signal_test.py power     # step A: could the test find an effect? No result.
    python jobs/signal_test.py result    # step B: the regressions, placebos and G1
    python jobs/signal_test.py earlier   # a description: the same regression half an hour before

A result that turns out to rest on a mistake is run again with ``--correcting "the reason"``.
The registry keeps the first one, and the report shows both.

Step B refuses to run until step A has been reported for the same data and the same frozen
specification, and until the code is committed. It registers every hypothesis it tests in
``registry/flow_trials.jsonl`` before printing anything.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from praxis import holdout, market
from praxis.config import REPO_ROOT
from praxis.evaluation.trials import Registry
from praxis.flow.facts import EARLIER, Facts
from praxis.market.closing import ClosingStore
from praxis.market.minutes import MinuteStore
from praxis.store.funds import FundStore
from praxis.store.prices import PriceStore
from praxis.store.schema import connect
from praxis.study import spec
from praxis.study.final import development_config
from praxis.study.panel import build, half_hour_earlier
from praxis.study.report import coverage, evaluate, panels, table
from praxis.study.signal_test import as_json, describe, estimate, power

POWER = Path("reports/power.json")
RESULT = Path("reports/signal_test.json")
EARLIER_OUT = Path("reports/earlier.json")

EFFECT = (
    "The effect is `c` times the average size of the day's return: how much more a trade in "
    "the day's direction earns when flow intensity is one standard deviation higher. It leaves "
    "out `e`, what intensity adds whichever way the day went. Flow counts ProShares funds "
    "only, because Direxion publishes no daily history. The row with Direxion uses estimates "
    "from its quarterly filings."
)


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
    samples = {n: build(facts, spec.SAMPLES[n], *market.DEVELOPMENT) for n in needed}
    panel = samples["primary"]
    found = {h.name: power(samples, h, spec.EFFECTS_BP) for h in spec.HYPOTHESES}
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


def run_result(facts: Facts, correcting: str | None = None) -> None:
    code = committed_version()
    if not POWER.exists():
        raise SystemExit("run step A first")
    before = json.loads(POWER.read_text(encoding="utf-8"))
    samples = panels(facts, *market.DEVELOPMENT)
    primary = samples["primary"]
    if before["specification"] != spec.fingerprint():
        raise SystemExit("step A was run on another specification: run it again")
    # Step A counts because it came before any result, so a correction doesn't repeat it.
    if before["panel"] != primary.digest() and not correcting:
        raise SystemExit("step A was run on other data: run it again")
    first = json.loads(RESULT.read_text(encoding="utf-8")) if correcting else None
    assert max(int(p.day.max()) for p in samples.values()) < holdout.START.toordinal()

    registry = Registry(REPO_ROOT / "registry" / "flow_trials.jsonl")
    hypotheses = evaluate(samples)
    for name, found in hypotheses.items():
        real, verdict = found["real"], found["verdict"]
        registry.record_run(
            f"signal {name}",
            development_config(name),
            {"c": real["c"], "se": real["se"], "p_one_sided": real["p"],
             "effect_bp": real["effect_bp"], "years_agreeing": verdict["years_agreeing"],
             "passed": float(verdict["passed"])},
            code_version=code,
            correcting=correcting,
        )  # fmt: skip
    report = {
        "period": "development, 2017-2023",
        "specification": spec.fingerprint(),
        "code": code,
        "panels": {n: p.digest() for n, p in samples.items()},
        "coverage": coverage(samples, market.DEVELOPMENT[0], *market.DEVELOPMENT),
        "hypotheses": hypotheses,
    }
    if first is not None:
        report["corrects"] = {
            "code": first["code"],
            "reason": correcting,
            "effect_bp": {n: h["real"]["effect_bp"] for n, h in first["hypotheses"].items()},
            "passed": {n: h["verdict"]["passed"] for n, h in first["hypotheses"].items()},
        }
    write(RESULT, report, result_text(report))
    print(result_text(report))


# --- a description ---------------------------------------------------------------------


def run_earlier(facts: Facts) -> None:
    """The plan asks for this one number after the result, as a description. It has no pass
    mark, and the entry time doesn't move because of it."""
    code = committed_version()
    if not RESULT.exists():
        raise SystemExit("run step B first")
    panel = half_hour_earlier(facts, build(facts, spec.SAMPLES["primary"], *market.DEVELOPMENT))
    e = as_json(estimate(panel, "to_close", +1))
    Registry(holdout.REGISTRY).record_run(
        "description 15:00 to 15:30",
        {"kind": "description", "specification": spec.fingerprint(), "period": "development",
         "window": EARLIER.name},
        {"c": e["c"], "se": e["se"], "p_one_sided": e["p"], "effect_bp": e["effect_bp"]},
        code_version=code,
    )  # fmt: skip
    report = {"period": "development, 2017-2023", "specification": spec.fingerprint(),
              "code": code, "panel": panel.digest(), "estimate": e}  # fmt: skip
    half = 1.96 * e["effect_se_bp"]
    text = (
        "# The half hour before the last one\n\n"
        "A description, not a test. The frozen regression with everything moved half an hour "
        "back: the day's return up to 15:00 against the return from 15:01 to 15:30. A clear "
        "positive effect here would suggest that others trade the flow before 15:30.\n\n"
        f"Effect: {e['effect_bp']:+.2f} bp (95% interval {e['effect_bp'] - half:+.2f} to "
        f"{e['effect_bp'] + half:+.2f}), {e['rows']:,} rows on {e['days']:,} days.\n"
    )
    write(EARLIER_OUT, report, text)
    print(text)


def result_text(report: dict[str, Any]) -> str:
    lines = [
        "# The signal test",
        "",
        f"Period: {report['period']}. Specification `{report['specification']}`, code "
        f"`{report['code'][:7]}`.",
        "",
        EFFECT,
        "",
    ]
    if old := report.get("corrects"):
        was = ", ".join(f"{n} {x:+.2f} bp" for n, x in old["effect_bp"].items())
        verdict = "not all" if any(old["passed"].values()) else "none"
        lines += [
            f"This corrects the first run (code `{old['code'][:7]}`): {old['reason']} The first "
            f"run gave {was}, and {verdict} passed.",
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
            *table(h),
        ]
        marks = {"Significant": v["significant"], "Stable across years": v["stable"],
                 "Placebos clean": v["placebos_clean"]}  # fmt: skip
        verdicts = [f"{k}: {'yes' if ok else 'no'}." for k, ok in marks.items()]
        lines += ["", " ".join(verdicts), ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Run the signal test.")
    ap.add_argument("step", choices=("power", "result", "earlier"))
    ap.add_argument("--db", type=Path, default=Path("data/praxis.sqlite"))
    ap.add_argument("--root", type=Path, default=Path("data/minutes"))
    ap.add_argument("--correcting", help="why an earlier result has to be replaced")
    args = ap.parse_args()
    facts = load(args.db, args.root)
    if args.step == "result":
        run_result(facts, args.correcting)
    else:
        {"power": run_power, "earlier": run_earlier}[args.step](facts)


if __name__ == "__main__":
    main()
