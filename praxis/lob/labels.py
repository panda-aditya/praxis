"""Three-class mid-price labels over k events (P14), and day-wise splits.

For event ``n`` and horizon ``k`` the move is the mean mid over events ``n+1..n+k``
against the mid at ``n``, in relative terms: ``(mean - mid_n) / mid_n``, computed from
integer prices so that an unchanged mean is exactly zero. It is "up" above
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


def moves(mid2: np.ndarray, valid: np.ndarray, k: int) -> np.ndarray:
    """Relative move of the mean of the next ``k`` mids; NaN where undefined.

    ``mid2`` is best bid plus best ask in integer price units (twice the mid), so the
    difference ``sum(next k) - k * now`` is computed exactly and an unchanged price is a
    move of exactly zero; only the final ratio is floating point."""
    mid2 = np.asarray(mid2)
    if not np.issubdtype(mid2.dtype, np.integer):
        raise TypeError("moves needs integer prices (best bid plus best ask)")
    n = len(mid2)
    out = np.full(n, np.nan)
    if n <= k:
        return out
    m = np.where(valid, mid2, 0).astype(np.int64)
    c = np.concatenate([[0], np.cumsum(m)])
    bad = np.concatenate([[0], np.cumsum(~valid)])
    i = np.arange(n - k)
    diff = (c[i + k + 1] - c[i + 1]) - k * m[i]
    clean = (bad[i + k + 1] - bad[i + 1] == 0) & valid[i]
    with np.errstate(divide="ignore", invalid="ignore"):
        out[i] = np.where(clean, diff / (k * m[i].astype(float)), np.nan)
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
