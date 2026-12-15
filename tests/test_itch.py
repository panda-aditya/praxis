from __future__ import annotations

import gzip
import io
from pathlib import Path

import pytest

from praxis.lob.itch import OPEN_NS, Book, ItchError, frames, replay, split

T0 = OPEN_NS + 60_000_000_000  # 9:31 am


def head(kind: str, locate: int, ts: int = T0) -> bytes:
    return kind.encode() + locate.to_bytes(2, "big") + b"\0\0" + ts.to_bytes(6, "big")


def u32(v: int) -> bytes:
    return v.to_bytes(4, "big")


def u64(v: int) -> bytes:
    return v.to_bytes(8, "big")


def stock(name: str) -> bytes:
    return name.encode().ljust(8)


def system(code: str = "O") -> bytes:
    return head("S", 0) + code.encode()


def directory(locate: int, name: str) -> bytes:
    return head("R", locate) + stock(name) + b"\0" * 20


def add(locate: int, ref: int, side: str, shares: int, price: int, name: str = "AAPL") -> bytes:
    return head("A", locate) + u64(ref) + side.encode() + u32(shares) + stock(name) + u32(price)


def add_mpid(locate: int, ref: int, side: str, shares: int, price: int) -> bytes:
    return add(locate, ref, side, shares, price).replace(b"A", b"F", 1) + b"NSDQ"


def executed(locate: int, ref: int, shares: int) -> bytes:
    return head("E", locate) + u64(ref) + u32(shares) + u64(1)


def executed_at(locate: int, ref: int, shares: int, price: int) -> bytes:
    return head("C", locate) + u64(ref) + u32(shares) + u64(2) + b"Y" + u32(price)


def cancel(locate: int, ref: int, shares: int) -> bytes:
    return head("X", locate) + u64(ref) + u32(shares)


def delete(locate: int, ref: int) -> bytes:
    return head("D", locate) + u64(ref)


def replace(locate: int, old: int, new: int, shares: int, price: int) -> bytes:
    return head("U", locate) + u64(old) + u64(new) + u32(shares) + u32(price)


def hidden_trade(locate: int) -> bytes:
    return head("P", locate) + u64(0) + b"B" + u32(10) + stock("AAPL") + u32(1) + u64(3)


def framed(*msgs: bytes) -> bytes:
    return b"".join(len(m).to_bytes(2, "big") + m for m in msgs)


def day() -> bytes:
    return framed(
        system("O"),
        system("Q"),
        directory(1, "AAPL"),
        directory(2, "MSFT"),
        add(1, 10, "B", 100, 1_500_000),
        add(2, 11, "S", 50, 990_000, "MSFT"),
        add_mpid(1, 12, "S", 200, 1_501_000),
        executed(1, 10, 30),
        executed_at(1, 12, 50, 1_500_500),
        cancel(1, 12, 25),
        replace(1, 10, 13, 70, 1_500_100),
        hidden_trade(1),
        add(1, 14, "B", 40, 1_499_000),
        delete(1, 14),
        system("M"),
        system("C"),
    )


def test_frames_survive_any_chunk_size() -> None:
    data = day()
    whole = list(frames(io.BytesIO(data)))
    assert len(whole) == 16
    for chunk in (1, 3, 7, 64):
        assert list(frames(io.BytesIO(data), chunk)) == whole


def test_a_cut_file_is_refused() -> None:
    with pytest.raises(ItchError, match="ends inside"):
        list(frames(io.BytesIO(day()[:-3])))


def test_split_keeps_each_stock_and_the_market_wide_messages(tmp_path: Path) -> None:
    out = split(io.BytesIO(day()), ["AAPL", "MSFT"], tmp_path, chunk=5)
    assert out.messages == 16
    assert out.locates == {"AAPL": 1, "MSFT": 2}
    assert out.kept == {"AAPL": 10, "MSFT": 2}
    with gzip.open(tmp_path / "MSFT.itch.gz", "rb") as f:
        msft = list(frames(f))
    assert [chr(m[0]) for m in msft] == ["S", "S", "R", "A", "S", "S"]
    assert not list(tmp_path.glob("*.part"))


def test_split_refuses_a_stock_missing_from_the_directory(tmp_path: Path) -> None:
    with pytest.raises(ItchError, match="no directory entry for GOOG"):
        split(io.BytesIO(day()), ["AAPL", "GOOG"], tmp_path)


def test_replay_rebuilds_the_book(tmp_path: Path) -> None:
    split(io.BytesIO(day()), ["AAPL"], tmp_path)
    r = replay(tmp_path / "AAPL.itch.gz", check_every=1)
    assert r.symbol == "AAPL"
    assert r.messages == {"A": 2, "F": 1, "E": 1, "C": 1, "X": 1, "U": 1, "P": 1, "D": 1}
    # 10 (B 100) -> 70 left after 30 executed -> replaced by 13 (B 70 @ 150.01);
    # 12 (S 200 @ 150.10) -> 125 left after 50 executed and 25 cancelled
    assert (r.last_bid, r.last_ask) == (1_500_100, 1_501_000)
    assert r.open_orders == 2
    assert r.checks == 8
    assert r.crossed == 0


def test_a_crossed_book_is_counted(tmp_path: Path) -> None:
    data = framed(
        system("Q"), directory(1, "AAPL"), add(1, 1, "B", 10, 101), add(1, 2, "S", 10, 100),
        system("M"),
    )  # fmt: skip
    (tmp_path / "AAPL.itch.gz").write_bytes(gzip.compress(data))
    r = replay(tmp_path / "AAPL.itch.gz", check_every=1)
    assert r.checks == 2
    assert r.crossed == 1


def test_messages_that_do_not_fit_the_book_raise() -> None:
    book = Book()
    book.add(1, "B", 100, 10)
    with pytest.raises(ItchError, match="not in the book"):
        book.take(2, 1)
    with pytest.raises(ItchError, match="has 10 shares"):
        book.take(1, 11)
    with pytest.raises(ItchError, match="added twice"):
        book.add(1, "S", 100, 10)
    book.take(1, 10)
    assert book.orders == {}
    assert book.levels == {"B": {}, "S": {}}


@pytest.mark.parametrize("events", [("O",), ("O", "Q"), ("O", "M", "Q")])
def test_replay_refuses_a_day_without_ordered_market_hours(
    tmp_path: Path, events: tuple[str, ...]
) -> None:
    data = framed(*[system(e) for e in events[:1]], directory(1, "AAPL"),
                  add(1, 1, "B", 10, 100), *[system(e) for e in events[1:]])  # fmt: skip
    (tmp_path / "AAPL.itch.gz").write_bytes(gzip.compress(data))
    with pytest.raises(ItchError, match="market-hours"):
        replay(tmp_path / "AAPL.itch.gz")
