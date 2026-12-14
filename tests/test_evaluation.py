from __future__ import annotations

import json
import random
from datetime import date, timedelta
from pathlib import Path

import pytest

from praxis.evaluation.stats import deflated_sharpe, expected_max_sharpe, pbo
from praxis.evaluation.trials import Registry, RegistryError, extends
from praxis.evaluation.walkforward import overlaps, purged_kfold, walk_forward


def test_deflated_sharpe_matches_the_published_example() -> None:
    # Bailey and Lopez de Prado (2014): SR 2.5 a year over 1,250 days, 100 trials,
    # variance of trial Sharpes 0.5 a year, skewness -3, kurtosis 10 -> DSR 0.9004.
    sr, var = 2.5 / 250**0.5, 0.5 / 250
    assert expected_max_sharpe(100, var) == pytest.approx(0.1132, abs=1e-4)
    assert deflated_sharpe(sr, 1250, 100, var, -3.0, 10.0) == pytest.approx(0.9004, abs=1e-4)


def test_pbo_is_high_for_noise_and_low_for_a_real_edge() -> None:
    rng = random.Random(3)
    noise = [[rng.gauss(0, 0.01) for _ in range(10)] for _ in range(320)]
    assert 0.3 < pbo(noise, 8).pbo < 0.8
    edge = [[*row[:9], rng.gauss(0.004, 0.01)] for row in noise]
    assert pbo(edge, 8).pbo < 0.05


def _samples(n: int, horizon: int) -> tuple[list[date], list[date]]:
    times = [date(2020, 1, 1) + timedelta(days=7 * i) for i in range(n)]
    return times, [t + timedelta(days=7 * horizon) for t in times]


@pytest.mark.parametrize("horizon", [0, 1, 3, 8])
def test_splits_never_overlap_after_purging(horizon: int) -> None:
    times, ends = _samples(120, horizon)
    splits = walk_forward(times, ends, 40, 10) + purged_kfold(times, ends, 6, embargo=2)
    assert splits
    for s in splits:
        assert not overlaps(s, times, ends)
        assert not set(s.train) & set(s.test)


def test_walk_forward_purges_labels_reaching_into_the_test_block() -> None:
    times, ends = _samples(30, 3)
    first = walk_forward(times, ends, 20, 5)[0]
    assert first.train == tuple(range(17))  # samples 17..19 have labels past sample 20


def test_a_rerun_is_a_correction_with_a_reason(tmp_path: Path) -> None:
    reg = Registry(tmp_path / "trials.jsonl")
    first = reg.record_run("mom", {"lookback": 252}, {"sharpe": 0.05})
    assert first.corrects is None
    with pytest.raises(RegistryError, match="already trial 1"):
        reg.record_run("mom", {"lookback": 252}, {"sharpe": 0.07})
    fixed = reg.record_run("mom", {"lookback": 252}, {"sharpe": 0.01}, correcting="bad prices")
    assert (fixed.corrects, fixed.note) == (1, "bad prices")
    # A second correction replaces the first one, which is what now stands.
    again = reg.record_run("mom", {"lookback": 252}, {"sharpe": 0.02}, correcting="fix 2")
    assert again.corrects == fixed.seq
    reread = Registry(tmp_path / "trials.jsonl")
    assert [t.seq for t in reread.current()] == [again.seq]
    assert reread.distinct_configs() == 1
    assert len(reread.trials) == 3  # nothing is removed


def test_registry_counts_configs_and_rejects_edits(tmp_path: Path) -> None:
    path = tmp_path / "trials.jsonl"
    reg = Registry(path)
    reg.record("mom", {"lookback": 252}, {"sharpe": 0.05})
    reg.record("mom", {"lookback": 126}, {"sharpe": 0.03})
    reg.record("mom", {"lookback": 126}, {"sharpe": 0.02}, corrects=2, note="cost bug")
    with pytest.raises(RegistryError, match="keep the configuration"):
        reg.record("mom", {"lookback": 63}, {"sharpe": 0.9}, corrects=1)
    assert Registry(path).distinct_configs() == 2
    assert Registry(path).sharpe_variance() == pytest.approx(0.00045)

    lines = path.read_text(encoding="utf-8").splitlines()
    row = json.loads(lines[0])
    row["metrics"]["sharpe"] = 0.5
    path.write_text("\n".join([json.dumps(row), *lines[1:]]) + "\n", encoding="utf-8")
    with pytest.raises(RegistryError, match="edited"):
        Registry(path)
    with pytest.raises(RegistryError):
        reg.record("mom", {"lookback": 63}, {"sharpe": 0.01})

    path.write_text("\n".join(lines[1:]) + "\n", encoding="utf-8")  # first line removed
    with pytest.raises(RegistryError, match="chain broken"):
        Registry(path)


def test_dropping_the_last_trial_or_rehashing_fails_the_append_only_check(tmp_path: Path) -> None:
    path = tmp_path / "trials.jsonl"
    reg = Registry(path)
    reg.record("a", {"x": 1}, {"sharpe": 0.1})
    old = path.read_text(encoding="utf-8")
    reg.record("b", {"x": 2}, {"sharpe": -0.2})
    full = path.read_text(encoding="utf-8")
    assert extends(old, full)
    assert extends("", full)
    assert not extends(full, old)  # the losing trial was dropped: the chain still loads
    Registry(path.with_name("t2.jsonl"))
    path.write_text(old, encoding="utf-8")
    assert len(Registry(path).trials) == 1
    rewritten = tmp_path / "rewritten.jsonl"
    Registry(rewritten).record("a", {"x": 1}, {"sharpe": 0.5})
    assert not extends(old, rewritten.read_text(encoding="utf-8"))


def test_a_held_lock_blocks_a_second_writer(tmp_path: Path) -> None:
    path = tmp_path / "trials.jsonl"
    import praxis.evaluation.trials as T

    held = T._locked(path, 0.1)  # a first writer
    with held, pytest.raises(RegistryError, match="held by another writer"), T._locked(path, 0.1):
        pass
    # A lock file left behind by a crash is not a held lock.
    with T._locked(path, 0.1):
        pass


def test_the_embargo_starts_after_the_last_test_label() -> None:
    # Weekly samples with 3-week labels; fold 2 tests samples 10..19.
    times, ends = _samples(40, 3)
    split = purged_kfold(times, ends, 4, embargo=2)[1]
    hi = max(ends[i] for i in split.test)
    later = sorted(t for t in times if t > hi)[:2]
    assert not any(times[i] in later for i in split.train)
    assert any(times[i] > later[-1] for i in split.train)


def test_pbo_refuses_a_sample_that_does_not_split_evenly() -> None:
    rows = [[0.01 * i, -0.01 * i] for i in range(17)]
    with pytest.raises(ValueError, match="equal blocks"):
        pbo(rows, 8)


def test_code_version_marks_uncommitted_code(tmp_path: Path) -> None:
    import subprocess

    from praxis.evaluation.version import code_version

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "praxis").mkdir()
    (tmp_path / "praxis" / "a.py").write_text("x = 1\n")
    (tmp_path / "notes.md").write_text("n\n")
    git("add", ".")
    git("commit", "-q", "-m", "c")
    head = code_version(tmp_path)
    assert "+" not in head
    assert len(head) == 40
    (tmp_path / "notes.md").write_text("changed, but not code\n")
    assert code_version(tmp_path) == head
    (tmp_path / "praxis" / "a.py").write_text("x = 2\n")
    edited = code_version(tmp_path)
    assert edited.startswith(head + "+dirty.")
    (tmp_path / "praxis" / "b.py").write_text("y = 1\n")
    assert code_version(tmp_path) not in (head, edited)
    (tmp_path / "praxis" / "b.py").unlink()
    assert code_version(tmp_path) == edited
