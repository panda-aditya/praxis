"""Three-class mid-price labels over k events (P14), and day-wise splits.

For event ``n`` and horizon ``k`` the move is the mean mid over events ``n+1..n+k``
against the mid at ``n``, in relative terms: ``(mean - mid_n) / mid_n``. It is "up" above
``+threshold``, "down" below ``-threshold``, and "flat" between. Every event and its whole
horizon lie inside one stock-day's regular hours: the last ``k`` events of a day get no
label, so no label reaches across a session (or a split, since splits are whole days). An
event whose horizon includes a one-sided book gets no label either.

The threshold for each stock and horizon is fixed from the training days alone: the
median absolute move there, so that "flat" is about half of the training labels and
"up" and "down" a quarter each. Test days never touch it.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

DOWN, FLAT, UP = 0, 1, 2
HORIZONS = (10, 50, 100)


def moves(mid: np.ndarray, valid: np.ndarray, k: int) -> np.ndarray:
    """Relative move of the mean of the next ``k`` mids; NaN where undefined."""
    n = len(mid)
    out = np.full(n, np.nan)
    if n <= k:
        return out
    m = np.where(valid, mid, np.nan)
    c = np.concatenate([[0.0], np.cumsum(np.nan_to_num(m))])
    bad = np.concatenate([[0], np.cumsum(~valid)])
    i = np.arange(n - k)
    ahead = (c[i + k + 1] - c[i + 1]) / k
    clean = (bad[i + k + 1] - bad[i + 1] == 0) & valid[i]
    out[i] = np.where(clean, (ahead - m[i]) / m[i], np.nan)
    return out


def threshold(train_moves: Sequence[np.ndarray]) -> float:
    """The median absolute move over the training days."""
    x = np.concatenate([np.abs(m[~np.isnan(m)]) for m in train_moves])
    if not len(x):
        raise ValueError("no training labels")
    return float(np.median(x))


def classes(move: np.ndarray, thr: float) -> np.ndarray:
    """DOWN, FLAT or UP; -1 where the move is undefined."""
    out = np.full(len(move), -1, dtype=np.int8)
    ok = ~np.isnan(move)
    out[ok & (move > thr)] = UP
    out[ok & (move < -thr)] = DOWN
    out[ok & (np.abs(move) <= thr)] = FLAT
    return out
