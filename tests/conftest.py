from __future__ import annotations

from pathlib import Path

import pytest

from praxis import holdout
from praxis.evaluation.trials import Registry


@pytest.fixture(autouse=True)
def own_registry(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Every test starts with the holdout closed, whatever the real registry says."""
    path = tmp_path_factory.mktemp("registry") / "flow_trials.jsonl"
    monkeypatch.setattr(holdout, "REGISTRY", path)
    return path


@pytest.fixture
def open_holdout(own_registry: Path) -> None:
    config = {"holdout_start": holdout.START.isoformat()}
    Registry(own_registry).record(holdout.UNLOCK, config, {})
