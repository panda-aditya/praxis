"""P14: order-book features, labels and baselines."""

from __future__ import annotations

import gzip
from pathlib import Path

import numpy as np
import pytest

from praxis.lob.baselines import Boosted, Logistic, majority, score, stack
from praxis.lob.features import FEATURES, LEVELS, States, features, mid, ofi, states, two_sided
from praxis.lob.itch import OPEN_NS, ItchError
from praxis.lob.labels import DOWN, FLAT, UP, classes, moves, threshold

T0 = OPEN_NS + 60_000_000_000  # 9:31


def head(kind: str, locate: int, ts: int = T0) -> bytes:
    return kind.encode() + locate.to_bytes(2, "big") + b"\0\0" + ts.to_bytes(6, "big")


def system(code: str = "O") -> bytes:
    return head("S", 0) + code.encode()


def directory(locate: int, name: str) -> bytes:
    return head("R", locate) + name.encode().ljust(8) + b"\0" * 20


def add(locate: int, ref: int, side: str, shares: int, price: int) -> bytes:
    return (
        head("A", locate) + ref.to_bytes(8, "big") + side.encode() + shares.to_bytes(4, "big")
        + b"AAPL    " + price.to_bytes(4, "big")
    )  # fmt: skip


def executed(locate: int, ref: int, shares: int) -> bytes:
    return head("E", locate) + ref.to_bytes(8, "big") + shares.to_bytes(4, "big") + bytes(8)


def delete(locate: int, ref: int) -> bytes:
    return head("D", locate) + ref.to_bytes(8, "big")


def at(msg: bytes, ts: int) -> bytes:
    return msg[:5] + ts.to_bytes(6, "big") + msg[11:]


def write(path: Path, msgs: list[bytes]) -> Path:
    with gzip.open(path, "wb") as f:
        for m in msgs:
            f.write(len(m).to_bytes(2, "big") + m)
    return path


def test_states_follow_the_top_of_a_hand_built_book(tmp_path: Path) -> None:
    msgs = [
        system(),
        directory(7, "AAPL"),
        at(add(7, 1, "B", 100, 1_000_000), OPEN_NS - 1),  # before the open: not recorded
        at(system("Q"), OPEN_NS),  # start of market hours
        at(add(7, 2, "S", 300, 1_000_500), T0),
        at(add(7, 3, "B", 200, 1_000_000), T0 + 1),
        at(add(7, 4, "S", 50, 1_002_000), T0 + 2),
        at(executed(7, 2, 300), T0 + 3),  # the best ask is taken out
        at(delete(7, 4), T0 + 4),
        at(system("M"), T0 + 5),  # end of market hours, here an early close
        at(add(7, 5, "S", 10, 1_000_100), T0 + 6),  # after the close: not recorded
    ]
    s = states(write(tmp_path / "AAPL.itch.gz", msgs))
    assert s.symbol == "AAPL"
    assert s.ts.tolist() == [T0, T0 + 1, T0 + 2, T0 + 3, T0 + 4]
    assert s.bid_px.shape == (5, LEVELS)
    assert s.bid_px[1, 0] == 1_000_000
    assert s.bid_sz[1, 0] == 300
    assert s.ask_px[2, :2].tolist() == [1_000_500, 1_002_000]
    assert s.ask_px[3, 0] == 1_002_000
    assert s.ask_px[4, 0] == 0  # no ask left
    assert two_sided(s).tolist() == [True, True, True, True, False]


def _states(rows: list[tuple[int, int, int, int]]) -> States:
    n = len(rows)
    z = np.zeros((n, LEVELS), dtype=np.int64)
    bp, bs, ap, as_ = (z.copy() for _ in range(4))
    for i, (b, q, a, r) in enumerate(rows):
        bp[i, 0], bs[i, 0], ap[i, 0], as_[i, 0] = b, q, a, r
    return States("T", np.arange(n, dtype=np.int64), bp, bs, ap, as_)


def test_features_on_a_hand_built_book() -> None:
    s = _states([(1_000_000, 100, 1_000_100, 300), (1_000_000, 200, 1_000_100, 300)])
    f = features(s)
    col = {n: i for i, n in enumerate(FEATURES)}
    assert f[0, col["spread_cents"]] == pytest.approx(1.0)
    assert f[0, col["queue_imbalance"]] == pytest.approx((100 - 300) / 400)
    # a thin bid (100) against a deep ask (300) puts the microprice nearer the bid
    micro = (1_000_000 * 300 + 1_000_100 * 100) / 400
    assert f[0, col["micro_minus_mid_cents"]] == pytest.approx((micro - 1_000_050) / 100)
    # the bid queue grew by 100 at the same price: +100 of order flow
    assert ofi(s).tolist() == [0.0, 100.0]
    assert f[1, col["ofi_10"]] == pytest.approx(100 / ((400 / 2 + 500 / 2) / 2))
    assert mid(s)[0] == pytest.approx(100.005)


def test_order_flow_imbalance_signs() -> None:
    s = _states(
        [
            (100, 10, 200, 10),
            (110, 5, 200, 10),  # bid price up: +5 (new bid queue)
            (110, 5, 190, 7),  # ask price down: -7
            (100, 4, 190, 7),  # bid price down: -5 (old bid queue)
        ]
    )
    assert ofi(s).tolist() == [0.0, 5.0, -7.0, -5.0]


def test_labels_never_reach_past_the_day_or_a_one_sided_book() -> None:
    m = np.array([100, 100, 110, 120, 120, 90])
    valid = np.array([True, True, True, True, False, True])
    mv = moves(m, valid, 2)
    assert mv[0] == pytest.approx((10.5 - 10) / 10)
    assert mv[1] == pytest.approx((11.5 - 10) / 10)
    assert np.isnan(mv[2])  # its horizon reaches the one-sided event
    assert np.isnan(mv[3:]).all()
    c = classes(mv, 0.06)
    assert c.tolist() == [FLAT, UP, -1, -1, -1, -1]
    assert classes(np.array([-0.1]), 0.05).tolist() == [DOWN]


def test_an_unchanged_price_is_exactly_flat() -> None:
    # Large prices whose float cumulative sums would leave a tiny residue.
    rng = np.random.default_rng(3)
    m = 36_000_000 + rng.integers(-50, 51, 20_000).astype(np.int64)
    m[5_000:6_000] = 36_000_123  # a flat stretch far into the day
    mv = moves(m, np.ones(len(m), dtype=bool), 10)
    flat = mv[5_000:5_990]
    assert (flat == 0.0).all()
    assert classes(flat, 0.0).tolist() == [FLAT] * len(flat)
    with pytest.raises(TypeError):
        moves(m.astype(float), np.ones(len(m), dtype=bool), 10)


def test_test_days_never_change_training_labels() -> None:
    rng = np.random.default_rng(1)

    def day(seed_shift: int) -> np.ndarray:
        return 2_000_000 + np.cumsum(rng.integers(-2, 3, 500)) + seed_shift

    train = [day(0), day(1000)]
    test = day(2000)
    ok = np.ones(500, dtype=bool)
    thr = threshold([moves(m, ok, 10) for m in train])
    before = [classes(moves(m, ok, 10), thr) for m in train]
    test[:] = test * 3  # change every price in the test period
    thr2 = threshold([moves(m, ok, 10) for m in train])
    after = [classes(moves(m, ok, 10), thr2) for m in train]
    assert thr == thr2
    assert all(np.array_equal(a, b) for a, b in zip(before, after, strict=True))


def test_scores_and_baselines() -> None:
    y = np.array([0, 1, 2, 2, 1])
    s = score(y, np.array([0, 1, 1, 2, 1]))
    assert s.accuracy == pytest.approx(0.8)
    assert s.confusion == [[1, 0, 0], [0, 2, 0], [0, 1, 1]]
    assert s.macro_f1 == pytest.approx(np.mean([1.0, 0.8, 2 / 3]))
    rng = np.random.default_rng(2)
    x = rng.normal(size=(3000, 2))
    yy = np.where(x[:, 0] > 0.5, UP, np.where(x[:, 0] < -0.5, DOWN, FLAT)).astype(np.int8)
    xs, ys = stack([x], [yy], every=2)
    assert len(ys) == 1500
    for model in (Logistic(), Boosted()):
        fitted = model.fit(xs, ys)
        assert score(yy, fitted.predict(x)).accuracy > 0.85
    assert majority(yy) == FLAT


def test_deeplob_windows_are_causal_and_normalised_inside_the_window() -> None:
    from praxis.lob.deeplob import WINDOW, anchors, prepare, windows

    n = WINDOW + 20
    rows = [(1_000_000 + 100 * (i % 3), 100 + i, 1_000_100 + 100 * (i % 3), 200) for i in range(n)]
    s = _states(rows)
    y = np.full(n, FLAT, dtype=np.int8)
    day = prepare(s, y)
    idx = anchors(day)
    assert idx[0] == WINDOW - 1
    x = windows(day, idx[:1])
    assert x.shape == (1, 1, WINDOW, 4 * LEVELS)
    last_mid = (rows[WINDOW - 1][0] + rows[WINDOW - 1][2]) / 2
    # the last event's best ask, in bps from its own mid
    assert x[0, 0, -1, 0] == pytest.approx(
        (rows[WINDOW - 1][2] - last_mid) / last_mid * 1e4, abs=0.01
    )
    # an earlier event's ask, measured from the window's last mid
    assert x[0, 0, 0, 0] == pytest.approx((rows[0][2] - last_mid) / last_mid * 1e4, abs=0.01)
    # empty levels stay 0
    assert x[0, 0, :, 4:8].tolist() == np.zeros((WINDOW, 4)).tolist()
    # sizes are centred on the window's mean log size
    sizes = x[0, 0, :, [1, 3]]
    assert float(sizes.mean()) == pytest.approx(0.0, abs=1e-2)
    # later events never change a window
    later = _states(rows[:WINDOW] + [(1, 1, 2, 1)] * 20)
    assert np.array_equal(windows(prepare(later, y), idx[:1]), x)


def test_the_deeplob_network_runs() -> None:
    torch = pytest.importorskip("torch")
    from praxis.lob.deeplob import WINDOW, model

    out = model()(torch.zeros(2, 1, WINDOW, 4 * LEVELS))
    assert tuple(out.shape) == (2, 3)


def test_a_file_without_market_hours_is_refused(tmp_path: Path) -> None:
    msgs = [system(), directory(7, "AAPL"), at(add(7, 1, "B", 100, 1_000_000), T0)]
    with pytest.raises(ItchError, match="start-of-market-hours"):
        states(write(tmp_path / "AAPL.itch.gz", msgs))


def test_a_file_that_never_closes_is_refused(tmp_path: Path) -> None:
    msgs = [system(), directory(7, "AAPL"), system(code="Q"),
            at(add(7, 1, "B", 100, 1_000_000), T0)]  # fmt: skip
    with pytest.raises(ItchError, match="end-of-market-hours"):
        states(write(tmp_path / "AAPL.itch.gz", msgs))
