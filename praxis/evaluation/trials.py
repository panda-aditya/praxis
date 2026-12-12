"""The trial registry: an append-only record of every configuration ever tested.

Each trial is one JSON line in ``registry/trials.jsonl``, committed to the repository.
Lines are chained: each stores the hash of the line before it and a hash of itself, so
editing, deleting or reordering any past line breaks the chain, and the registry refuses
to load or append. The chain alone cannot catch the last lines being dropped, or the whole
file being rewritten with fresh hashes, so CI also checks that the registry in each push
extends the one before it, byte for byte (``jobs/check_registry.py``). A mistake is
corrected by appending a new trial that names the one it corrects and keeps its
configuration; the old line stays.

The number of distinct configurations tested is what the deflated Sharpe ratio is
deflated by, so every research run registers its trials automatically.
"""

from __future__ import annotations

import hashlib
import json
import statistics
from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from praxis import chain
from praxis.timeutil import to_iso, utc_now

GENESIS = chain.GENESIS
_canonical = chain.canonical
_line_hash = chain.line_hash
extends = chain.extends


class RegistryError(chain.ChainError):
    pass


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


def _locked(path: Path, timeout: float = 30.0) -> AbstractContextManager[None]:
    return chain.locked(path, timeout, RegistryError)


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
        """Append one trial, holding the lock while the file is re-read and written."""
        with _locked(self.path):
            return self._record(name, config, metrics, code_version, corrects, note, now)

    def _record(
        self,
        name: str,
        config: Mapping[str, Any],
        metrics: Mapping[str, float],
        code_version: str,
        corrects: int | None,
        note: str,
        now: datetime | None,
    ) -> Trial:
        current = Registry(self.path)  # raises if the file was tampered with
        self.trials = current.trials
        if corrects is not None:
            if not 1 <= corrects <= len(self.trials):
                raise RegistryError(f"trial {corrects} does not exist")
            if self.trials[corrects - 1].config_hash != config_hash(config):
                raise RegistryError(
                    "a correction must keep the configuration of the trial it corrects; "
                    "a new configuration is a new trial"
                )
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

    def latest_for(self, config: Mapping[str, Any]) -> Trial | None:
        """The trial that currently stands for this configuration, if it was ever tried."""
        h = config_hash(config)
        found = [t for t in self.current() if t.config_hash == h]
        return found[-1] if found else None

    def record_run(
        self,
        name: str,
        config: Mapping[str, Any],
        metrics: Mapping[str, float],
        code_version: str = "",
        correcting: str | None = None,
        now: datetime | None = None,
    ) -> Trial:
        """Record a research run: a new trial for a new configuration, or, for one already
        tried, a correction of the trial that stands for it, with the reason given.

        Running a configuration again without saying why is refused, so a rerun can never
        quietly replace a result or pass as a fresh idea.
        """
        with _locked(self.path):
            self.trials = Registry(self.path).trials
            before = self.latest_for(config)
            if before is not None and not correcting:
                raise RegistryError(
                    f"{name}: this configuration is already trial {before.seq}; a rerun is "
                    "recorded as a correction, with the reason for it"
                )
            corrects = None if before is None else before.seq
            return self._record(
                name, config, metrics, code_version, corrects, correcting or "", now
            )

    def current(self) -> list[Trial]:
        """Trials as they stand after corrections: a corrected trial is replaced by the
        latest trial that corrects it."""
        replaced = {t.corrects for t in self.trials if t.corrects is not None}
        return [t for t in self.trials if t.seq not in replaced]

    def distinct_configs(self) -> int:
        """Every configuration ever tried, corrected or not: a correction fixes a
        measurement, it does not un-try a configuration."""
        return len({t.config_hash for t in self.trials})

    def sharpe_variance(self, metric: str = "sharpe") -> float:
        """Variance of a per-period Sharpe metric across the distinct configurations."""
        latest: dict[str, float] = {}
        for t in self.current():
            if metric in t.metrics:
                latest[t.config_hash] = t.metrics[metric]
        values = list(latest.values())
        return statistics.variance(values) if len(values) >= 2 else 0.0
