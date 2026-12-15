"""P16: the market maker's quotes, its P&L split, and a hand-built day through Fulcrum."""

from __future__ import annotations

import gzip
from pathlib import Path

import numpy as np
import pytest

from praxis.lob.itch import OPEN_NS
from praxis.lob.market_maker import Params, quotes
from praxis.lob.sim import SCALE, DayResult, FillRecord, lobster_lines, pnl, simulate

T0 = OPEN_NS + 60_000_000_000  # 9:31
P = Params()


def head(kind: str, ts: int, locate: int = 7) -> bytes:
    return kind.encode() + locate.to_bytes(2, "big") + b"\0\0" + ts.to_bytes(6, "big")


def directory() -> bytes:
    return head("R", 0) + b"AAPL    " + b"\0" * 20


def add(ts: int, ref: int, side: str, shares: int, price: int) -> bytes:
    return (
        head("A", ts) + ref.to_bytes(8, "big") + side.encode() + shares.to_bytes(4, "big")
        + b"AAPL    " + price.to_bytes(4, "big")
    )  # fmt: skip


def executed(ts: int, ref: int, shares: int) -> bytes:
    return head("E", ts) + ref.to_bytes(8, "big") + shares.to_bytes(4, "big") + bytes(8)


def delete(ts: int, ref: int) -> bytes:
    return head("D", ts) + ref.to_bytes(8, "big")


def replace(ts: int, old: int, new: int, shares: int, price: int) -> bytes:
    return (
        head("U", ts) + old.to_bytes(8, "big") + new.to_bytes(8, "big")
        + shares.to_bytes(4, "big") + price.to_bytes(4, "big")
    )  # fmt: skip


def market(ts: int, code: str) -> bytes:
    return head("S", ts, locate=0) + code.encode()


def write(path: Path, msgs: list[bytes]) -> Path:
    with gzip.open(path, "wb") as f:
        for m in msgs:
            f.write(len(m).to_bytes(2, "big") + m)
    return path


# --- quotes -----------------------------------------------------------------------------------


def test_no_quotes_on_a_locked_crossed_or_one_sided_book() -> None:
    assert quotes(1_000_000, 1_000_000, 0, P) == (None, None)  # zero spread
    assert quotes(1_000_100, 1_000_000, 0, P) == (None, None)  # crossed
    assert quotes(None, 1_000_000, 0, P) == (None, None)
    assert quotes(1_000_000, None, 0, P) == (None, None)


def test_flat_inventory_joins_the_best_bid_and_ask() -> None:
    assert quotes(1_000_000, 1_000_500, 0, P) == (1_000_000, 1_000_500)


def test_inventory_skews_and_limits_the_quotes() -> None:
    # Long two lots: the bid moves two ticks back; the ask stays at the best ask.
    assert quotes(1_000_000, 1_000_500, 250, P) == (999_800, 1_000_500)
    # Short one lot: the ask moves one tick back.
    assert quotes(1_000_000, 1_000_500, -100, P) == (1_000_000, 1_000_600)
    # At the limit, the side that would add to the position is not quoted.
    assert quotes(1_000_000, 1_000_500, 500, P)[0] is None
    assert quotes(1_000_000, 1_000_500, -500, P)[1] is None


def test_the_signal_withdraws_the_side_it_predicts_will_be_run_over() -> None:
    assert quotes(1_000_000, 1_000_500, 0, P, signal=-1) == (None, 1_000_500)
    assert quotes(1_000_000, 1_000_500, 0, P, signal=1) == (1_000_000, None)


# --- P&L split --------------------------------------------------------------------------------


def _day(fills: list[FillRecord], times: list[int], mids: list[int], inventory: int) -> DayResult:
    d = DayResult("TEST", fills=fills, final_inventory=inventory, final_mid2=mids[-1])
    d.times = np.array(times, dtype=np.int64)
    d.mid2 = np.array(mids, dtype=np.int64)
    return d


def test_no_fills_is_zero_everywhere() -> None:
    p = pnl(_day([], [T0], [2_000_500], 0), P.horizon_ns)
    assert (p.spread, p.adverse, p.inventory, p.total) == (0, 0, 0, 0)


def test_the_pnl_split_adds_up_exactly() -> None:
    sec = 1_000_000_000
    fills = [
        FillRecord(T0, 1, 1_000_000, 100, 2_000_500, 300, T0 - 5),  # bought at the bid
        FillRecord(T0 + 20 * sec, -1, 1_000_400, 60, 2_000_300, 0, T0),  # sold above the mid
    ]
    times = [T0, T0 + 10 * sec, T0 + 30 * sec, T0 + 60 * sec]
    mids = [2_000_500, 2_000_100, 2_000_900, 2_000_700]
    p = pnl(_day(fills, times, mids, 40), 10 * sec)
    assert p.spread + p.adverse + p.inventory == p.total
    # bought 100 at 100.00 (mid 100.025), sold 60 at 100.04 (mid 100.015), 40 left at 100.035
    assert p.total == -100 * 2_000_000 + 60 * 2_000_800 + 40 * 2_000_700  # exact, 1/20,000 $
    assert p.dollars()["total"] == pytest.approx(-100 * 100.00 + 60 * 100.04 + 40 * 100.035)
    assert p.spread == 100 * 500 + 60 * (2 * 1_000_400 - 2_000_300)
    assert p.spread / SCALE == pytest.approx(100 * 0.025 + 60 * 0.025)


# --- a hand-built day through Fulcrum -------------------------------------------------------


def _file(tmp_path: Path) -> Path:
    msgs = [
        directory(),
        add(OPEN_NS - 2, 1, "B", 100, 1_000_000),  # before the open: the starting book
        add(OPEN_NS - 1, 2, "S", 100, 1_000_500),
        market(OPEN_NS, "Q"),
        add(T0, 3, "B", 100, 999_900),  # line 1: the strategy joins 100.00 and 100.05
        add(T0 + 1, 4, "B", 200, 1_000_000),  # behind the strategy's bid
        delete(T0 + 2, 1),  # the order ahead leaves: nothing ahead now
        executed(T0 + 3, 4, 150),  # an execution at 100.00 fills the strategy's 100 first
        add(T0 + 4, 5, "S", 100, 1_000_300),  # the ask improves to 100.03
        market(T0 + 5, "M"),  # end of market hours
        add(T0 + 6, 6, "S", 100, 1_000_200),  # after the close: left out
    ]
    return write(tmp_path / "AAPL.itch.gz", msgs)


def test_lobster_lines_keep_regular_hours_with_the_book(tmp_path: Path) -> None:
    lines = list(lobster_lines(_file(tmp_path)))
    assert len(lines) == 5
    msg, row = lines[0]
    assert msg == f"{T0 // 10**9}.{T0 % 10**9:09d},1,3,100,999900,1"
    cells = row.split(",")
    assert cells[:4] == ["1000500", "100", "1000000", "100"]  # ask, ask size, bid, bid size
    assert cells[6:8] == ["999900", "100"]  # the second bid level
    assert lines[3][0].split(",")[1:] == ["4", "4", "150", "1000000", "1"]


def test_a_queued_bid_fills_and_the_pnl_adds_up(tmp_path: Path) -> None:
    day = simulate(lobster_lines(_file(tmp_path)), "AAPL", P)
    assert day.messages == 5
    assert [(f.side, f.price, f.quantity) for f in day.fills] == [(1, 1_000_000, 100)]
    f = day.fills[0]
    assert f.ahead_at_place == 100
    assert f.mid2_before == 2_000_500
    assert day.final_inventory == 100
    assert day.final_mid2 == 1_000_000 + 1_000_300
    p = pnl(day, P.horizon_ns)
    assert p.dollars()["spread"] == 100 * 0.025
    assert p.dollars()["total"] == 100 * 0.015  # marked at the last mid, 100.015
    assert p.spread + p.adverse + p.inventory == p.total


def test_the_strategy_waits_for_both_halves_of_a_replace(tmp_path: Path) -> None:
    msgs = [
        directory(),
        add(OPEN_NS - 2, 1, "B", 100, 1_000_000),
        add(OPEN_NS - 1, 2, "S", 100, 1_000_500),
        market(OPEN_NS, "Q"),
        add(T0, 3, "B", 100, 999_900),  # the strategy joins 100.00 and 100.05
        # Order 1, the whole best bid, is replaced at the same price. Between the halves
        # the best bid would read 99.99; no participant saw that book.
        replace(T0 + 1, 1, 4, 100, 1_000_000),
        market(T0 + 2, "M"),
    ]
    lines = lobster_lines(write(tmp_path / "AAPL.itch.gz", msgs))
    day = simulate(lines, "AAPL", P)
    assert day.messages == 3  # the add, then the replace's delete and add
    assert day.placed == 2  # one bid and one ask, never cancelled and requoted
    assert 999_900 + 1_000_500 not in day.mid2.tolist()  # the half-replaced book
