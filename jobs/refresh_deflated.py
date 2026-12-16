"""Recompute the backtest report's deflated Sharpe against the trial registry as it is now.

Usage: python jobs/refresh_deflated.py [--check]

The deflated Sharpe depends on how many configurations have been tried, and that count
grows after the backtest is run. This job takes the backtest's own daily Sharpe, length,
skew and kurtosis from ``reports/portfolio.json`` and recomputes the expected best Sharpe
by luck and the deflated Sharpe with the registry's current count and Sharpe variance,
then rewrites those three figures in ``reports/portfolio.json`` and
``reports/portfolio.md``. Nothing else in either report changes. With ``--check`` it
writes nothing and exits 1 if the reports are out of date.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.evaluation.stats import deflated_sharpe, expected_max_sharpe  # noqa: E402
from praxis.evaluation.trials import Registry  # noqa: E402

JSON_PATH = REPO / "reports" / "portfolio.json"
MD_PATH = REPO / "reports" / "portfolio.md"


def refreshed(perf: dict[str, float], trials: int, variance: float) -> dict[str, float]:
    sr, n = perf["daily_sharpe"], int(perf["days"])
    return {
        "trials": trials,
        "expected_max_daily_sharpe": expected_max_sharpe(trials, variance),
        "deflated_sharpe": deflated_sharpe(sr, n, trials, variance, perf["skew"], perf["kurt"]),
    }


def rewrite_md(text: str, new: dict[str, float]) -> str:
    rules = [
        (r"(\| configurations tried \(trial registry\) \| )[^|]+(\|)", f"{new['trials']} "),
        (
            r"(\| Sharpe the best of them would show by luck \(daily\) \| )[^|]+(\|)",
            f"{new['expected_max_daily_sharpe']:.4f} ",
        ),
        (r"(\| deflated Sharpe \| )[^|]+(\|)", f"{new['deflated_sharpe']:.3f} "),
    ]
    for pattern, value in rules:
        text, count = re.subn(pattern, r"\g<1>" + value + r"\g<2>", text)
        if count != 1:
            raise SystemExit(f"reports/portfolio.md: expected one line matching {pattern!r}")
    return text


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="exit 1 if the reports are stale")
    args = ap.parse_args()

    registry = Registry(REPO / "registry" / "trials.jsonl")
    trials, variance = registry.distinct_configs(), registry.sharpe_variance()
    data = json.loads(JSON_PATH.read_text(encoding="utf-8"))
    perf = data["performance"]
    new = refreshed(perf, trials, variance)
    stale = any(abs(float(perf[k]) - float(v)) > 1e-12 for k, v in new.items())

    if args.check:
        if stale:
            print(
                f"reports/portfolio.json: deflated Sharpe {perf['deflated_sharpe']:.3f} over "
                f"{perf['trials']} configurations; the registry now gives "
                f"{new['deflated_sharpe']:.3f} over {trials}. Run jobs/refresh_deflated.py."
            )
            return 1
        print(f"reports/portfolio.json: deflated Sharpe current over {trials} configurations")
        return 0

    perf.update(new)
    JSON_PATH.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    MD_PATH.write_text(rewrite_md(MD_PATH.read_text(encoding="utf-8"), new), encoding="utf-8")
    print(f"deflated Sharpe {new['deflated_sharpe']:.3f} over {trials} configurations")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
