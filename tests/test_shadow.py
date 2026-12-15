from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from praxis.research import shadow


def _p12a() -> ModuleType:
    path = Path(__file__).resolve().parent.parent / "jobs" / "p12a.py"
    spec = importlib.util.spec_from_file_location("p12a_job", path)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["p12a_job"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_the_challengers_are_exactly_as_p12a_registered_them() -> None:
    registered = _p12a().configurations()
    for name, blend in shadow.CANDIDATES.items():
        if name == shadow.BASELINE:
            continue
        assert registered[name] == blend


def test_the_test_period_is_twelve_months_after_the_start() -> None:
    assert shadow.START < shadow.JUDGED_FROM < shadow.JUDGED_TO
    assert (shadow.JUDGED_TO.year, shadow.JUDGED_TO.month) == (2027, 12)
    assert len(shadow.CANDIDATES) == 4
