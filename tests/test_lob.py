"""Order-book bindings and the strategy-order queue rule (praxis.lob)."""

from __future__ import annotations

from pathlib import Path

import pytest

from praxis._fulcrum import (
    EventType,
    MatchingEngine,
    OrderType,
    ReplayConfig,
    Side,
    parse_lobster_message,
    replay_fully_agreed,
    replay_lobster_files,
)
from praxis.lob.engine import Fill, LobsterReplay

FIXTURES = Path(__file__).parent / "fixtures" / "lobster"

# Fulcrum v1.0.0's own pinned hashes for its LOBSTER fixtures (tests/lobster_replay_test.cpp).
PINNED = {
    ("synthetic", "5"): 0x59665B4750CC5F43,
    ("synthetic", "5_windowed"): 0x226924E5571D68C1,
}


def files(name: str, levels: str) -> tuple[Path, Path]:
    return FIXTURES / f"{name}_message_{levels}.csv", FIXTURES / f"{name}_orderbook_{levels}.csv"


@pytest.mark.parametrize(("name", "levels"), sorted(PINNED))
def test_replay_gives_fulcrums_pinned_hash(name: str, levels: str) -> None:
    messages, book = files(name, levels)
    report = replay_lobster_files(str(messages), str(book))
    assert report.hash == PINNED[name, levels]
    assert replay_fully_agreed(report.stats)

    stepped = LobsterReplay(messages, book)
    stepped.run()
    assert stepped.finish() == PINNED[name, levels]
    assert stepped.stats.messages == report.stats.messages
    assert stepped.fills == []


# LOBSTER's free AAPL sample (2012-06-21, 10 levels, the full day). Not in the repository:
# it is downloaded from lobsterdata.com into data/lobster/, and this test is skipped
# without it. Fulcrum's own fulcrum_replay (v1.0.0) gives this hash on it.
AAPL_SAMPLE = Path(__file__).parent.parent / "data" / "lobster"
AAPL_NAME = "AAPL_2012-06-21_34200000_57600000"
AAPL_HASH = 0x4793D80153A3FBD8


@pytest.mark.skipif(
    not (AAPL_SAMPLE / f"{AAPL_NAME}_message_10.csv").exists(),
    reason="LOBSTER's AAPL sample is not downloaded",
)
def test_the_aapl_sample_replays_to_fulcrums_own_hash() -> None:
    messages = AAPL_SAMPLE / f"{AAPL_NAME}_message_10.csv"
    book = AAPL_SAMPLE / f"{AAPL_NAME}_orderbook_10.csv"
    report = replay_lobster_files(str(messages), str(book))
    assert report.hash == AAPL_HASH
    assert report.stats.messages == 400_391
    stepped = LobsterReplay(messages, book)
    stepped.run()
    assert stepped.finish() == AAPL_HASH
    assert stepped.fills == []


def test_stepped_replay_matches_the_one_shot_replay_on_the_handwritten_file() -> None:
    messages, book = files("handwritten", "2")
    stepped = LobsterReplay(messages, book)
    stepped.run()
    assert stepped.finish() == replay_lobster_files(str(messages), str(book)).hash


def test_repair_config_reaches_the_replay() -> None:
    messages, book = files("synthetic", "5_windowed")
    plain = replay_lobster_files(str(messages), str(book))
    repaired = replay_lobster_files(str(messages), str(book), ReplayConfig(repair=True))
    assert repaired.stats.messages == plain.stats.messages


# --- The queue rule, worked by hand ---------------------------------------------------
#
# tests/fixtures/lobster/queue_*_1.csv, one level, bids at $10.00 (100000). The strategy
# buys 60 at 100000 after line 2, behind 200 (50 resting before the file, order 1's 100,
# order 2's 50):
#
#   line  message                              ahead  left  why
#      3  submit 3, 40 @ 100000                  200    60  behind it (rule 2)
#      4  delete 1, 100                          100    60  cancel ahead (rule 3)
#      5  cancel 10 of 3                         100    60  3 is behind (rule 3)
#      6  submit 4 @ 100100: 100000 out of view  100    60  no messages for it
#      7  delete 4: back in view, row shows 70    70    60  resync trims the back (rule 7)
#      8  execute 50 resting before the file      20    60  queue ahead first (rule 4)
#      9  execute 20 of 2                          0    60  queue ahead first (rule 4)
#     10  submit 5, 30 @ 100000                    0    60  behind it (rule 2)
#     11  execute 30 of 5                          0    30  fills 30 (rule 4)
#     12  submit 6, 40 @ 99900                     0    30
#     13  execute 5 of 6 at 99900                  0    25  traded through: fills 5, the
#                                                             execution's size (rule 5)
QUEUE_STEPS = {
    3: (200, 60),
    4: (100, 60),
    5: (100, 60),
    6: (100, 60),
    7: (70, 60),
    8: (20, 60),
    9: (0, 60),
    10: (0, 60),
    11: (0, 30),
    12: (0, 30),
    13: (0, 25),
}


def queue_replay() -> LobsterReplay:
    return LobsterReplay(*files("queue", "1"))


def test_hand_computed_queue() -> None:
    replay = queue_replay()
    replay.step()
    replay.step()
    order = replay.place(Side.Buy, 100000, 60)
    assert order.ahead == 200

    seen = {}
    while replay.step() is not None:
        seen[replay.line] = (order.ahead, order.remaining)
        if replay.line == 7:  # the resync: Fulcrum trimmed order 3 off the back
            assert replay.book.depth_at(Side.Buy, 100000) == 70
    assert seen == QUEUE_STEPS
    assert replay.fills == [
        Fill(order.id, 11, 34200_000000011, 100000, 30, 4),
        Fill(order.id, 13, 34200_000000013, 100000, 5, 5),
    ]

    replay.finish()
    stats = replay.stats
    # The hand-written rows are consistent: Fulcrum's replay agrees with every one, and
    # line 7 really was a resync that trimmed one known order.
    assert stats.rows_agreed == stats.rows_scored == 12
    assert stats.levels_resynced == 1
    assert stats.resync_trimmed == 60
    assert stats.orders_trimmed == 1
    assert stats.inconsistent == 0


def test_strategy_orders_do_not_change_the_replay() -> None:
    plain = queue_replay()
    plain.run()
    with_order = queue_replay()
    with_order.step()
    with_order.place(Side.Buy, 100000, 60)
    with_order.run()
    assert with_order.finish() == plain.finish()


def test_two_orders_at_one_price_share_the_volume() -> None:
    replay = queue_replay()
    replay.step()
    replay.step()
    first = replay.place(Side.Buy, 100000, 60)
    replay.step()
    second = replay.place(Side.Buy, 100000, 10)  # behind the first, and behind order 3
    assert second.ahead == 240
    replay.run()
    # Line 11's 30 shares all went to the first order. Line 13 traded 5 shares through
    # their price: the first order takes them, and nothing is left for the second.
    assert [(f.order_id, f.line, f.quantity, f.rule) for f in replay.fills] == [
        (first.id, 11, 30, 4),
        (first.id, 13, 5, 5),
    ]
    assert sum(f.quantity for f in replay.fills if f.line == 13) <= 5


def write_files(tmp_path: Path, messages: list[str], rows: list[str]) -> tuple[Path, Path]:
    m, b = tmp_path / "m.csv", tmp_path / "b.csv"
    m.write_text("\n".join(messages) + "\n", encoding="ascii")
    b.write_text("\n".join(rows) + "\n", encoding="ascii")
    return m, b


def test_a_crossing_submit_fills_orders_in_price_priority(tmp_path: Path) -> None:
    replay = LobsterReplay(
        *write_files(
            tmp_path,
            ["34200.000000001,1,1,100,100000,1", "34200.000000002,1,2,40,100100,-1"],
            ["100300,50,100000,100", "100100,40,100000,100"],
        )
    )
    replay.step()
    inside = replay.place(Side.Buy, 100200, 30)
    lower = replay.place(Side.Buy, 100100, 20)
    assert (inside.ahead, lower.ahead) == (0, 0)
    replay.run()
    # The sell at 100100 would have traded 30 with the better bid, then 10 with the next.
    assert [(f.order_id, f.price, f.quantity, f.rule) for f in replay.fills] == [
        (inside.id, 100200, 30, 6),
        (lower.id, 100100, 10, 6),
    ]
    assert lower.remaining == 10


def test_hidden_executions_fill_nothing(tmp_path: Path) -> None:
    replay = LobsterReplay(
        *write_files(
            tmp_path,
            ["34200.000000001,1,1,100,100000,1", "34200.000000002,5,0,500,100000,1"],
            ["100300,50,100000,100", "100300,50,100000,100"],
        )
    )
    replay.step()
    order = replay.place(Side.Buy, 100000, 10)
    replay.run()
    assert replay.fills == []
    assert order.ahead == 100


def test_cancelled_orders_fill_nothing() -> None:
    replay = queue_replay()
    replay.step()
    replay.step()
    order = replay.place(Side.Buy, 100000, 60)
    assert replay.cancel(order.id) == 60
    replay.run()
    assert replay.fills == []
    assert replay.cancel(order.id) == 0


def test_place_refuses_bad_orders() -> None:
    with queue_replay() as replay:
        with pytest.raises(RuntimeError, match="step"):
            replay.place(Side.Buy, 100000, 1)
        replay.step()
        with pytest.raises(ValueError, match="cross the best ask"):
            replay.place(Side.Buy, 100300, 1)
        with pytest.raises(ValueError, match="cross the best bid"):
            replay.place(Side.Sell, 100000, 1)
        with pytest.raises(ValueError, match="positive"):
            replay.place(Side.Sell, 100400, 0)


def test_finish_before_the_end_is_refused() -> None:
    with queue_replay() as replay:
        replay.step()
        with pytest.raises(RuntimeError, match="before the end"):
            replay.finish()


# --- The plain bindings ---------------------------------------------------------------


def test_parse_message() -> None:
    m = parse_lobster_message("34200.017459617,1,16113575,18,5853300,1", 1)
    assert (m.time, m.type, m.order_id, m.size, m.price, m.side) == (
        34200_017459617,
        EventType.Submit,
        16113575,
        18,
        5853300,
        Side.Buy,
    )


def test_matching_engine_fills_in_price_time_priority() -> None:
    engine = MatchingEngine("TEST")
    for order_id, price in ((1, 101), (2, 100), (3, 100)):
        engine.submit(
            id=order_id, account=1, side=Side.Sell, type=OrderType.Limit, price=price, quantity=5
        )
    result = engine.submit(
        id=4, account=2, side=Side.Buy, type=OrderType.Limit, price=101, quantity=12
    )
    assert [(t.sell_order_id, t.price, t.quantity) for t in result.trades] == [
        (2, 100, 5),
        (3, 100, 5),
        (1, 101, 2),
    ]
    assert engine.book.depth_at(Side.Sell, 101) == 3
    assert engine.book.best_bid() is None
