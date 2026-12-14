"""P15: a DeepLOB-style model (convolutions, an inception module and an LSTM) on the
order-book event clock of P14.

Architecture after Zhang, Zohren and Roberts (2019), "DeepLOB": the input is the last
``WINDOW`` events of the top ten levels, 40 numbers each (ask price, ask size, bid price,
bid size per level); three convolution blocks reduce each event to one vector, an
inception module mixes time scales, and an LSTM with 64 units feeds a three-class output.

Inputs are normalised inside each window, so nothing outside it is used and stocks and
years share one scale (two of the five stocks split 20 for 1 between the training and test
days): prices as their distance from the window's last mid in basis points, sizes as
log(1 + shares) minus the window's mean over its non-empty levels. An empty level is 0.

Training, fixed before any result: one model per horizon on all five stocks' training
days, every ``SUBSAMPLE``-th labelled event as an anchor (``praxis.lob.baselines``), Adam
with learning rate 1e-3, batch 256, at most ``EPOCHS`` epochs, keeping the epoch with the
lowest validation loss and stopping after ``PATIENCE`` epochs without improvement. Seeded.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from praxis.lob.features import LEVELS, States

WINDOW = 100
EPOCHS = 10
PATIENCE = 2
BATCH = 256
LR = 1e-3
SEED = 20261215


@dataclass(frozen=True)
class Day:
    """One stock-day ready for windows: prices relative to each event's own mid (bps, so a
    window can re-anchor them exactly), log sizes, mids, and labels (-1 for none)."""

    rel: np.ndarray  # float16 (n, 2 * LEVELS): ask prices then bid prices, bps from own mid
    logsz: np.ndarray  # float16 (n, 2 * LEVELS): log1p sizes, ask then bid
    filled: np.ndarray  # bool (n, 2 * LEVELS): the level exists
    mid: np.ndarray  # float64 (n,)
    y: np.ndarray  # int8 (n,)


def prepare(s: States, y: np.ndarray) -> Day:
    px = np.concatenate([s.ask_px, s.bid_px], axis=1).astype(np.float64)
    sz = np.concatenate([s.ask_sz, s.bid_sz], axis=1).astype(np.float64)
    mid = (s.bid_px[:, 0] + s.ask_px[:, 0]) / 2.0
    filled = px > 0
    with np.errstate(divide="ignore", invalid="ignore"):
        rel = np.where(filled, (px - mid[:, None]) / mid[:, None] * 1e4, 0.0)
    rel = np.nan_to_num(rel, nan=0.0, posinf=0.0, neginf=0.0)
    return Day(
        rel.astype(np.float16),
        np.log1p(sz).astype(np.float16),
        filled,
        mid,
        y.astype(np.int8),
    )


def anchors(day: Day, every: int = 1) -> np.ndarray:
    """Labelled events with a full window behind them, every ``every``-th one."""
    idx = np.flatnonzero(day.y >= 0)
    return idx[idx >= WINDOW - 1][::every]


def windows(day: Day, idx: np.ndarray) -> np.ndarray:
    """The model input for each anchor: (len(idx), 1, WINDOW, 4 * LEVELS), float32."""
    rows = idx[:, None] - np.arange(WINDOW - 1, -1, -1)[None, :]  # (b, WINDOW), oldest first
    rel = day.rel[rows].astype(np.float64)  # (b, W, 2L)
    filled = day.filled[rows]
    mid = day.mid[rows]
    last = mid[:, -1:]
    # bps from the window's last mid: own-mid bps scaled, plus the mid's own move
    shift = ((mid - last) / last * 1e4)[:, :, None]
    price = np.where(filled, rel * (mid / last)[:, :, None] + shift, 0.0)
    logsz = day.logsz[rows].astype(np.float64)
    n = np.maximum(filled.sum(axis=(1, 2)), 1)
    mean = (logsz * filled).sum(axis=(1, 2)) / n
    size = np.where(filled, logsz - mean[:, None, None], 0.0)
    out = np.empty((len(idx), WINDOW, 4 * LEVELS), dtype=np.float32)
    out[:, :, 0::4] = price[:, :, :LEVELS]  # ask price
    out[:, :, 1::4] = size[:, :, :LEVELS]  # ask size
    out[:, :, 2::4] = price[:, :, LEVELS:]  # bid price
    out[:, :, 3::4] = size[:, :, LEVELS:]  # bid size
    return out[:, None]


def batches(
    days: Sequence[Day], idx: Sequence[np.ndarray], size: int, rng: np.random.Generator | None
) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """Batches of (inputs, labels) over every anchor, shuffled when ``rng`` is given."""
    pairs = np.concatenate(
        [np.column_stack([np.full(len(ix), d), ix]) for d, ix in enumerate(idx) if len(ix)]
    )
    if rng is not None:
        pairs = pairs[rng.permutation(len(pairs))]
    for i in range(0, len(pairs), size):
        chunk = pairs[i : i + size]
        xs, ys = [], []
        for d in np.unique(chunk[:, 0]):
            ix = chunk[chunk[:, 0] == d, 1]
            xs.append(windows(days[d], ix))
            ys.append(days[d].y[ix])
        yield np.concatenate(xs), np.concatenate(ys).astype(np.int64)


def model() -> Any:
    """The network (imported lazily: torch is an optional dependency)."""
    import torch
    from torch import nn

    def conv(cin: int, cout: int, k: tuple[int, int], stride: tuple[int, int] = (1, 1)) -> Any:
        """A convolution and LeakyReLU; a kernel over time keeps the length (padded as
        Keras's "same": the extra row goes after)."""
        t = k[0] - 1
        return nn.Sequential(
            nn.ZeroPad2d((0, 0, t // 2, t - t // 2)),
            nn.Conv2d(cin, cout, k, stride=stride),
            nn.LeakyReLU(0.01),
        )

    class DeepLob(nn.Module):  # type: ignore[misc]
        def __init__(self) -> None:
            super().__init__()
            self.block1 = nn.Sequential(
                conv(1, 32, (1, 2), (1, 2)), conv(32, 32, (4, 1)), conv(32, 32, (4, 1))
            )
            self.block2 = nn.Sequential(
                conv(32, 32, (1, 2), (1, 2)), conv(32, 32, (4, 1)), conv(32, 32, (4, 1))
            )
            self.block3 = nn.Sequential(
                conv(32, 32, (1, LEVELS)), conv(32, 32, (4, 1)), conv(32, 32, (4, 1))
            )
            self.inc1 = nn.Sequential(conv(32, 64, (1, 1)), conv(64, 64, (3, 1)))
            self.inc2 = nn.Sequential(conv(32, 64, (1, 1)), conv(64, 64, (5, 1)))
            self.inc3 = nn.Sequential(
                nn.MaxPool2d((3, 1), stride=(1, 1), padding=(1, 0)), conv(32, 64, (1, 1))
            )
            self.lstm = nn.LSTM(192, 64, batch_first=True)
            self.out = nn.Linear(64, 3)

        def forward(self, x: Any) -> Any:
            x = self.block3(self.block2(self.block1(x)))  # (b, 32, W, 1)
            x = torch.cat([self.inc1(x), self.inc2(x), self.inc3(x)], dim=1)  # (b, 192, W, 1)
            x = x.squeeze(-1).transpose(1, 2)  # (b, W, 192)
            _, (h, _) = self.lstm(x)
            return self.out(h[-1])

    return DeepLob()
