"""P14's baseline classifiers and their scores, with settings fixed before any result.

Both are fitted per stock and horizon on the training days and scored on later days:

- **Logistic regression**: multinomial, L2 penalty with C = 1 (scikit-learn's alpha = 1),
  on features standardised with the training mean and standard deviation.
- **Gradient-boosted trees**: scikit-learn's histogram booster, 200 iterations, learning
  rate 0.05, at most 31 leaves, a fixed seed, no early stopping.

Training uses every ``SUBSAMPLE``-th labelled event of each training day (events next to
each other share most of their horizon, so this loses little), and the scores use every
labelled event of the days scored.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression

from praxis.lob.labels import DOWN, FLAT, UP

SUBSAMPLE = 10
SEED = 20261215
CLASSES = (DOWN, FLAT, UP)


@dataclass(frozen=True)
class Scores:
    n: int
    accuracy: float
    macro_f1: float
    confusion: list[list[int]]  # rows: true DOWN, FLAT, UP; columns: predicted

    def as_dict(self) -> dict[str, object]:
        return {
            "n": self.n,
            "accuracy": self.accuracy,
            "macro_f1": self.macro_f1,
            "confusion": self.confusion,
        }


def score(y: np.ndarray, pred: np.ndarray) -> Scores:
    m = np.zeros((3, 3), dtype=int)
    np.add.at(m, (y.astype(int), pred.astype(int)), 1)
    f1s = []
    for c in CLASSES:
        tp = m[c, c]
        prec = tp / m[:, c].sum() if m[:, c].sum() else 0.0
        rec = tp / m[c, :].sum() if m[c, :].sum() else 0.0
        f1s.append(2 * prec * rec / (prec + rec) if prec + rec else 0.0)
    n = int(m.sum())
    return Scores(n, float(np.trace(m) / n) if n else 0.0, float(np.mean(f1s)), m.tolist())


def stack(
    xs: Sequence[np.ndarray], ys: Sequence[np.ndarray], every: int = 1
) -> tuple[np.ndarray, np.ndarray]:
    """Labelled rows with finite features from each day, every ``every``-th one."""
    xa, ya = [], []
    for x, y in zip(xs, ys, strict=True):
        ok = (y >= 0) & np.isfinite(x).all(axis=1)
        idx = np.flatnonzero(ok)[::every]
        xa.append(x[idx])
        ya.append(y[idx])
    if not xa:
        return np.empty((0, 0)), np.empty(0, dtype=np.int8)
    return np.vstack(xa), np.concatenate(ya)


class Logistic:
    name = "logistic"

    def fit(self, x: np.ndarray, y: np.ndarray) -> Logistic:
        self.mean = x.mean(axis=0)
        sd = x.std(axis=0)
        self.scale = np.where(sd > 0, sd, 1.0)
        self.model = LogisticRegression(alpha=1.0, max_iter=1000)  # alpha = 1 / C, C = 1
        self.model.fit((x - self.mean) / self.scale, y)
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        return np.asarray(self.model.predict((x - self.mean) / self.scale))


class Boosted:
    name = "boosted_trees"

    def fit(self, x: np.ndarray, y: np.ndarray) -> Boosted:
        self.model = HistGradientBoostingClassifier(
            max_iter=200,
            learning_rate=0.05,
            max_leaf_nodes=31,
            early_stopping=False,
            random_state=SEED,
        )
        self.model.fit(x, y)
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        return np.asarray(self.model.predict(x))


def majority(y_train: np.ndarray) -> int:
    """The most common training class: the score any model has to beat."""
    return int(np.bincount(y_train.astype(int), minlength=3).argmax())
