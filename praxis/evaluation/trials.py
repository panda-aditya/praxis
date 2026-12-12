"""The trial registry: an append-only record of every configuration ever tested.

Each trial is one JSON line in ``registry/trials.jsonl``, committed to the repository.
Lines are chained: each stores the hash of the line before it and a hash of itself, so
editing, deleting or reordering any past line breaks the chain, and the registry refuses
to load or append. A mistake is corrected by appending a new trial that names the one it
corrects; the old line stays.

The number of distinct configurations tested is what the deflated Sharpe ratio is
deflated by, so every research run registers its trials automatically.
"""

from __future__ import annotations

import hashlib
import json
import statistics
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from praxis.timeutil import to_iso, utc_now

GENESIS = "0" * 64


class RegistryError(RuntimeError):
    pass


def _canonical(x: Any) -> str:
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def config_hash(config: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical(config).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Trial:
    seq: int
    recorded_at: str
    name: str
    config: dict[str, Any]
    config_hash: str
    metrics: dict[str, float]
    code_version: str
    corrects: int | None
    note: str
    prev_hash: str
    hash: str

    def body(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "recorded_at": self.recorded_at,
            "name": self.name,
            "config": self.config,
            "config_hash": self.config_hash,
            "metrics": self.metrics,
            "code_version": self.code_version,
            "corrects": self.corrects,
            "note": self.note,
            "prev_hash": self.prev_hash,
        }


def _line_hash(body: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical(body).encode()).hexdigest()


class Registry:
    def __init__(self, path: Path):
        self.path = path
        self.trials: list[Trial] = []
        if path.exists():
            self._load()

    def _load(self) -> None:
        prev = GENESIS
        for n, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                raise RegistryError(f"line {n} is blank")
            row = json.loads(line)
            stored = row.pop("hash", None)
            if row.get("prev_hash") != prev:
                raise RegistryError(f"line {n}: chain broken (a past line was changed or removed)")
            if _line_hash(row) != stored:
                raise RegistryError(f"line {n}: contents do not match their hash (edited)")
            if row.get("seq") != n:
                raise RegistryError(f"line {n}: out of sequence")
            self.trials.append(Trial(**row, hash=stored))
            prev = stored

    def record(
        self,
        name: str,
        config: Mapping[str, Any],
        metrics: Mapping[str, float],
        code_version: str = "",
        corrects: int | None = None,
        note: str = "",
        now: datetime | None = None,
    ) -> Trial:
        """Append one trial. Re-reads the file first so a concurrent edit is caught."""
        current = Registry(self.path)  # raises if the file was tampered with
        self.trials = current.trials
        if corrects is not None and not 1 <= corrects <= len(self.trials):
            raise RegistryError(f"trial {corrects} does not exist")
        body = {
            "seq": len(self.trials) + 1,
            "recorded_at": to_iso(now or utc_now()),
            "name": name,
            "config": json.loads(_canonical(config)),
            "config_hash": config_hash(config),
            "metrics": {k: float(v) for k, v in sorted(metrics.items())},
            "code_version": code_version,
            "corrects": corrects,
            "note": note,
            "prev_hash": self.trials[-1].hash if self.trials else GENESIS,
        }
        trial = Trial(**body, hash=_line_hash(body))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(_canonical({**body, "hash": trial.hash}) + "\n")
        self.trials.append(trial)
        return trial

    def current(self) -> list[Trial]:
        """Trials as they stand after corrections: a corrected trial is replaced by the
        latest trial that corrects it."""
        replaced = {t.corrects for t in self.trials if t.corrects is not None}
        return [t for t in self.trials if t.seq not in replaced]

    def distinct_configs(self) -> int:
        return len({t.config_hash for t in self.current()})

    def sharpe_variance(self, metric: str = "sharpe") -> float:
        """Variance of a per-period Sharpe metric across the distinct configurations."""
        latest: dict[str, float] = {}
        for t in self.current():
            if metric in t.metrics:
                latest[t.config_hash] = t.metrics[metric]
        values = list(latest.values())
        return statistics.variance(values) if len(values) >= 2 else 0.0
