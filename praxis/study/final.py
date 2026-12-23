"""The one holdout run: what it covers and how it is read, fixed before it is opened.

It repeats the frozen regressions on 2 January 2024 to 22 December 2026, the last complete
session when this was written, with every placebo and side check. Trailing windows reach back
into the development period, so the first row is the first session. 2017 isn't in it, so 2024
is the reference year.

G1 failed for both hypotheses on the development period, so no strategy is run and nothing
here can become one. A hypothesis that failed can't be rescued by a good holdout. The run
answers one question: does the estimate of ``c`` look the same on data nobody had seen?

The order is fixed: register the unlock, download, check the data, run once. The unlock row
holds a fingerprint of all the code, and the run refuses any other code. Between the two only
``dividend_fixes.csv`` and ``dividends_confirmed.csv`` may change, each with its evidence. If
the new data shows a real bug, the changed code has to be registered as an amendment, with
the reason, and only while no holdout result exists.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

from praxis import holdout
from praxis.config import REPO_ROOT
from praxis.evaluation.trials import Registry, RegistryError, Trial
from praxis.study import spec

PERIOD = (holdout.START, date(2026, 12, 22))
# Enough sessions before the first row for 20 volumes and 252 intensities behind them.
HISTORY_FROM = date(2022, 6, 1)


AMENDMENT = "holdout-unlock-amended"
# How much of the period each ETF and outcome may miss before the run is refused.
MAX_MISSING = 0.01


def frozen_code(root: Path = REPO_ROOT) -> str:
    """A fingerprint of every Python file the run could use."""
    h = hashlib.sha256()
    for folder in ("praxis", "jobs"):
        for path in sorted((root / folder).rglob("*.py")):
            h.update(path.relative_to(root).as_posix().encode())
            h.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def unlock_config() -> dict[str, Any]:
    return {
        "kind": "unlock",
        "frozen_code": frozen_code(),
        "holdout_start": PERIOD[0].isoformat(),
        "holdout_end": PERIOD[1].isoformat(),
        "history_from": HISTORY_FROM.isoformat(),
        "specification": spec.fingerprint(),
        "strategies": [],
    }


def run_config(hypothesis: str) -> dict[str, Any]:
    return {
        "kind": "regression",
        "specification": spec.fingerprint(),
        "period": "holdout",
        "hypothesis": hypothesis,
    }


def development_config(hypothesis: str) -> dict[str, Any]:
    return run_config(hypothesis) | {"period": "development"}


def _unlocks(registry: Registry) -> list[Trial]:
    return [t for t in registry.trials if t.name in (holdout.UNLOCK, AMENDMENT)]


def results(registry: Registry) -> list[Trial]:
    """Every holdout result ever registered, whatever specification it was run with."""
    return [t for t in registry.trials if t.config.get("period") == "holdout"]


def unlock(registry: Registry, code: str) -> None:
    """Register the unlock, once, and only after every development result is registered."""
    if _unlocks(registry):
        raise RegistryError("the holdout has been unlocked already, and it is unlocked once")
    for h in spec.HYPOTHESES:
        got = registry.latest_for(development_config(h.name))
        if got is None:
            raise RegistryError(f"{h.name} has no development result yet")
        if got.metrics["passed"]:
            raise RegistryError(f"{h.name} passed G1: its strategies must be settled first")
    registry.record_run(holdout.UNLOCK, unlock_config(), {}, code_version=code)


def amend(registry: Registry, code: str, reason: str) -> None:
    """Freeze changed code again after the unlock, with the reason on record."""
    if not reason.strip():
        raise RegistryError("an amendment needs a reason")
    if not _unlocks(registry):
        raise RegistryError("the holdout isn't unlocked")
    if results(registry):
        raise RegistryError("a holdout result exists: nothing about the run can change now")
    config = unlock_config() | {"kind": "unlock-amendment", "reason": reason.strip()}
    registry.record_run(AMENDMENT, config, {}, code_version=code)


def ready(registry: Registry) -> None:
    """Raise unless this exact run, code included, is what was last frozen."""
    frozen = _unlocks(registry)
    if not frozen:
        raise RegistryError("the holdout isn't unlocked")
    now = unlock_config()
    if any(frozen[-1].config.get(k) != v for k, v in now.items() if k != "kind"):
        raise RegistryError("the code, specification or period changed after the unlock")


def development_estimates(registry: Registry, report: Mapping[str, Any]) -> dict[str, Any]:
    """The development estimates from their report, if they are the registered ones."""
    if report["specification"] != spec.fingerprint():
        raise RegistryError("the development report belongs to another specification")
    out: dict[str, Any] = {}
    for h in spec.HYPOTHESES:
        real = report["hypotheses"][h.name]["real"]
        got = registry.latest_for(development_config(h.name))
        if got is None or any(
            got.metrics[m] != real[k]
            for m, k in (("c", "c"), ("se", "se"), ("effect_bp", "effect_bp"),
                         ("p_one_sided", "p"))
        ):  # fmt: skip
            raise RegistryError(f"{h.name}: the development report isn't the registered result")
        out[h.name] = {k: real[k] for k in ("c", "se", "effect_bp", "effect_se_bp", "p")}
    return out
