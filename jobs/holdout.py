"""Open the holdout and run the frozen regressions on it, once.

Usage, in this order:
    python jobs/holdout.py unlock                        # registers the unlock
    python jobs/ingest_market.py --period holdout
    python jobs/check_prices.py --period holdout         # must have no failures
    python jobs/holdout.py run                           # evaluates once
    python jobs/holdout.py amend --reason "..."          # only for a bug the new data shows

What it covers and how it is read are fixed in ``praxis/study/final.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from signal_test import EFFECT, RESULT, committed_version, load

from praxis import chain, holdout
from praxis.evaluation.trials import Registry
from praxis.market.inputs import fingerprint
from praxis.market.minutes import MinuteStore
from praxis.store.schema import connect
from praxis.study import final, spec
from praxis.study.report import coverage, evaluate, panels, table, uncovered

OUT = Path("reports/holdout.json")
CHECKS = Path("reports/prices_holdout.json")


def run(db: Path, root: Path) -> None:
    """Evaluate once, save everything, then register. The saved file is what gets registered,
    so a crash in between loses nothing: running again registers the same numbers and never
    fits again."""
    with chain.locked(OUT.with_suffix(".lock"), 5.0):
        registry = Registry(holdout.REGISTRY)
        final.ready(registry)
        if OUT.exists():
            report = json.loads(OUT.read_text(encoding="utf-8"))
        elif final.results(registry):
            raise SystemExit(f"the holdout has been run: restore {OUT} from the repository")
        else:
            report = evaluated(registry, db, root)
            save(report)
        register(registry, report)
        OUT.with_suffix(".md").write_text(text(report), encoding="utf-8", newline="\n")
    print(text(report))


def evaluated(registry: Registry, db: Path, root: Path) -> dict[str, Any]:
    code = committed_version()
    before = final.development_estimates(registry, json.loads(RESULT.read_text(encoding="utf-8")))
    first, last = final.PERIOD
    period = [first.isoformat(), last.isoformat()]
    checks = json.loads(CHECKS.read_text(encoding="utf-8"))
    if checks["period"] != period or checks["failures"] or not checks["second_source"]:
        raise SystemExit(f"check the prices of {period} first: {checks['failures']}")
    inputs = fingerprint(connect(db), MinuteStore(root), final.HISTORY_FROM, last)
    if checks["inputs"] != inputs:
        raise SystemExit("the stored data isn't the data that was checked: check it again")
    samples = panels(load(db, root), final.HISTORY_FROM, last, from_day=first)
    if not all(
        first.toordinal() <= int(p.day.min()) and int(p.day.max()) <= last.toordinal()
        for p in samples.values()
    ):
        raise SystemExit("a row lies outside the holdout")
    covered = coverage(samples, final.HISTORY_FROM, first, last)
    if gaps := uncovered(covered, final.MAX_MISSING):
        raise SystemExit("too much is missing to run:\n" + "\n".join(gaps))
    found = evaluate(samples)
    for name, h in found.items():
        h["development"] = before[name]
        # G1 belongs to the development period, so its verdict isn't repeated here.
        del h["verdict"]
    return {
        "period": period,
        "specification": spec.fingerprint(),
        "frozen_code": final.frozen_code(),
        "code": code,
        "inputs": inputs,
        "panels": {n: p.digest() for n, p in samples.items()},
        "coverage": covered,
        "hypotheses": found,
    }


def save(report: dict[str, Any]) -> None:
    """All of the file or none of it."""
    part = OUT.with_suffix(".part")
    part.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(part, OUT)


def register(registry: Registry, report: dict[str, Any]) -> None:
    if (report["specification"], report["frozen_code"]) != (
        spec.fingerprint(),
        final.frozen_code(),
    ):
        raise SystemExit(f"{OUT} was made by other code")
    for name, h in report["hypotheses"].items():
        real, old = h["real"], h["development"]
        metrics = {
            "c": real["c"], "se": real["se"], "p_one_sided": real["p"],
            "effect_bp": real["effect_bp"], "same_sign": float((real["c"] > 0) == (old["c"] > 0)),
        }  # fmt: skip
        done = registry.latest_for(final.run_config(name))
        if done is None:
            registry.record_run(f"holdout {name}", final.run_config(name), metrics,
                                code_version=report["code"])  # fmt: skip
        elif done.metrics != metrics:
            raise SystemExit(f"{OUT} differs from the registered result for {name}")


def text(report: dict[str, Any]) -> str:
    lines = [
        "# The holdout",
        "",
        f"{report['period'][0]} to {report['period'][1]}, opened once. Specification "
        f"`{report['specification']}`, code `{report['code'][:7]}`. Neither hypothesis passed on "
        "the development period, so no strategy was run, and nothing here can change that. It "
        "only shows whether the estimates look the same on new data.",
        "",
        EFFECT,
        "",
    ]
    for name, h in report["hypotheses"].items():
        old, new = h["development"], h["real"]
        predicted = h["predicted_sign"] * new["c"] > 0
        same = (old["c"] > 0) == (new["c"] > 0)
        lines += [
            f"## {name}",
            "",
            f"Predicted: {'positive' if h['predicted_sign'] > 0 else 'negative'}. "
            f"Development {old['effect_bp']:+.2f} bp, holdout {new['effect_bp']:+.2f} bp: "
            f"{'the same sign' if same else 'opposite signs'}, and "
            f"{'the predicted one' if predicted else 'not the predicted one'} in the holdout.",
            "",
            *table(h),
            "",
        ]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Open and run the holdout.")
    ap.add_argument("step", choices=("unlock", "run", "amend"))
    ap.add_argument("--reason", default="")
    ap.add_argument("--db", type=Path, default=Path("data/praxis.sqlite"))
    ap.add_argument("--root", type=Path, default=Path("data/minutes"))
    args = ap.parse_args()
    if args.step == "unlock":
        final.unlock(Registry(holdout.REGISTRY), committed_version())
        print(f"the holdout is open: {final.unlock_config()}")
    elif args.step == "amend":
        final.amend(Registry(holdout.REGISTRY), committed_version(), args.reason)
        print("the changed code is frozen")
    else:
        run(args.db, args.root)


if __name__ == "__main__":
    main()
