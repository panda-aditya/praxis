"""Walk-forward and purged k-fold splits for samples whose labels span time.

A sample observed at ``t`` with a label that runs to ``label_end`` (for example a 21-day
forward return) overlaps any test sample whose own window it touches. Training on it would
leak test-period information, so such samples are *purged* from the training set. After a
test block, samples starting within the *embargo* are dropped from training as well, since
serially correlated features can carry test information forward.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Split:
    train: tuple[int, ...]
    test: tuple[int, ...]


def _check(times: Sequence[date], label_end: Sequence[date]) -> None:
    if len(times) != len(label_end):
        raise ValueError("times and label_end differ in length")
    if any(b < a for a, b in itertools.pairwise(times)):
        raise ValueError("times must be sorted")
    if any(e < t for t, e in zip(times, label_end, strict=True)):
        raise ValueError("a label ends before its sample")


def _purge(
    candidates: Sequence[int],
    test: Sequence[int],
    times: Sequence[date],
    label_end: Sequence[date],
    embargo: int,
) -> tuple[int, ...]:
    lo = times[test[0]]
    hi = max(label_end[i] for i in test)
    # The embargo covers the next ``embargo`` distinct sample times after the last test
    # label ends, so a long label horizon cannot use it up.
    later = sorted({t for t in times if t > hi})
    cutoff = later[min(embargo, len(later)) - 1] if embargo and later else hi
    return tuple(i for i in candidates if label_end[i] < lo or times[i] > cutoff)


def walk_forward(
    times: Sequence[date],
    label_end: Sequence[date],
    train_size: int,
    test_size: int,
    expanding: bool = True,
) -> list[Split]:
    """Train on the past, test on the next ``test_size`` samples, then roll forward.
    Training samples whose labels reach into the test block are purged."""
    _check(times, label_end)
    out = []
    start = train_size
    while start + test_size <= len(times):
        test = list(range(start, start + test_size))
        first = 0 if expanding else start - train_size
        train = _purge(range(first, start), test, times, label_end, embargo=0)
        out.append(Split(train, tuple(test)))
        start += test_size
    return out


def purged_kfold(
    times: Sequence[date], label_end: Sequence[date], folds: int, embargo: int = 0
) -> list[Split]:
    """K contiguous test folds; training uses every other sample not purged or embargoed."""
    _check(times, label_end)
    n = len(times)
    if folds < 2 or folds > n:
        raise ValueError("bad number of folds")
    bounds = [n * k // folds for k in range(folds + 1)]
    out = []
    for k in range(folds):
        test = list(range(bounds[k], bounds[k + 1]))
        rest = [i for i in range(n) if i < bounds[k] or i >= bounds[k + 1]]
        out.append(Split(_purge(rest, test, times, label_end, embargo), tuple(test)))
    return out


def overlaps(split: Split, times: Sequence[date], label_end: Sequence[date]) -> bool:
    """Whether any training label window intersects the test period."""
    lo = times[split.test[0]]
    hi = max(label_end[i] for i in split.test)
    return any(not (label_end[i] < lo or times[i] > hi) for i in split.train)
