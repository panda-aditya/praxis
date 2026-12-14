"""The Binance price-level book, the recorder and the recording checker (praxis.crypto)."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from praxis.crypto import binance
from praxis.crypto.archive import ArchiveConflict, archive
from praxis.crypto.check import check
from praxis.crypto.l2book import Gap, L2Book
from praxis.crypto.recorder import HourlyWriter, Writers, read_rows, run_feed


def depth(
    U: int,
    u: int,
    bids: list[list[str]] | None = None,
    asks: list[list[str]] | None = None,
    symbol: str = "BTCUSDT",
) -> dict[str, Any]:
    return {"e": "depthUpdate", "E": 0, "s": symbol, "U": U, "u": u,
            "b": bids or [], "a": asks or []}  # fmt: skip


def snapshot(last: int) -> dict[str, Any]:
    return {
        "lastUpdateId": last,
        "bids": [["100.00", "1.0"], ["99.00", "2.0"]],
        "asks": [["101.00", "1.5"], ["102.00", "3.0"]],
    }


def test_stream_names_and_url() -> None:
    assert binance.stream_names(["BTCUSDT"]) == ["btcusdt@depth@100ms", "btcusdt@trade"]
    assert binance.combined_url(["BTCUSDT", "ETHUSDT"]) == (
        "wss://data-stream.binance.vision/stream?streams="
        "btcusdt@depth@100ms/btcusdt@trade/ethusdt@depth@100ms/ethusdt@trade"
    )


def test_the_book_syncs_from_a_snapshot_as_binance_documents() -> None:
    book = L2Book("BTCUSDT")
    book.on_event(depth(100, 105, bids=[["100.00", "9"]]))  # before the snapshot: dropped
    book.on_event(depth(106, 110, bids=[["100.00", "0"]], asks=[["101.00", "0.5"]]))
    assert not book.synced
    assert book.load_snapshot(snapshot(107))  # 107 falls inside 106..110: applies
    assert book.update_id == 110
    assert Decimal("100") not in book.bids  # a zero quantity removes the level
    assert book.asks[Decimal("101")] == Decimal("0.5")
    assert book.best() == (Decimal("99"), Decimal("101"))
    book.on_event(depth(108, 110))  # already applied: ignored
    book.on_event(depth(111, 112, bids=[["100.50", "1"]]))
    assert book.best() == (Decimal("100.5"), Decimal("101"))
    assert not book.crossed()


def test_a_snapshot_older_than_the_buffer_is_refused() -> None:
    book = L2Book("BTCUSDT")
    book.on_event(depth(200, 205))
    assert not book.load_snapshot(snapshot(150))
    assert not book.synced
    assert len(book.buffer) == 1  # kept for the next snapshot


def test_a_missed_update_resets_the_book_and_keeps_the_newer_event() -> None:
    book = L2Book("BTCUSDT")
    assert book.load_snapshot(snapshot(10))
    book.on_event(depth(11, 12))
    with pytest.raises(Gap, match="next update 13 expected, event starts at 15"):
        book.on_event(depth(15, 16))
    assert not book.synced
    assert [e["U"] for e in book.buffer] == [15]
    # A buffer that does not join the snapshot is a gap too, and is kept from there on.
    book.reset()
    for e in (depth(20, 21), depth(25, 26)):
        book.on_event(e)
    with pytest.raises(Gap):
        book.load_snapshot(snapshot(20))
    assert [e["U"] for e in book.buffer] == [25]


def test_a_crossed_book_is_detected() -> None:
    book = L2Book("BTCUSDT")
    book.load_snapshot(snapshot(1))
    book.on_event(depth(2, 2, bids=[["101.00", "1"]]))
    assert book.crossed()


def test_writer_rotates_each_hour_and_each_run_has_its_own_files(tmp_path: Path) -> None:
    hour = 3_600 * 10**9
    t0 = int(dt.datetime(2026, 12, 14, 8, 40, tzinfo=dt.UTC).timestamp()) * 10**9
    w = HourlyWriter(tmp_path, "trade", start_ns=1)
    w.write(t0, '{"a": 1}')
    w.write(t0 + hour, '{"b": 2}')
    w.close()
    again = HourlyWriter(tmp_path, "trade", start_ns=2)  # a restart in the same hour
    again.write(t0 + 1, '{"c": 3}')
    again.close()
    first, second = w.path_for(t0), w.path_for(t0 + hour)
    assert first.parts[-3:] == ("trade", "2026-12-14", "08.1.tsv.gz")
    assert second.name == "09.1.tsv.gz"
    assert read_rows(first) == [(t0, '{"a": 1}')]
    assert read_rows(second) == [(t0 + hour, '{"b": 2}')]
    assert read_rows(again.path_for(t0)) == [(t0 + 1, '{"c": 3}')]


def test_a_file_cut_off_by_a_crash_is_read_to_its_last_full_row(tmp_path: Path) -> None:
    w = HourlyWriter(tmp_path, "depth", start_ns=1)
    t0 = 1_800_000_000 * 10**9
    for i in range(3):
        w.write(t0 + i, f'{{"row": {i}}}')
    w.flush()  # what reached the disk before the crash
    w.write(t0 + 3, '{"row": 3, "lost": true}')
    path = w.path_for(t0)
    data = path.read_bytes()
    path.write_bytes(data[: len(data) - 3])  # cut, as a power failure would leave it
    assert [text for _, text in read_rows(path)] == ['{"row": 0}', '{"row": 1}', '{"row": 2}']


# --- The recording loop, against a fake exchange -----------------------------------------


class FakeSocket:
    def __init__(self, script: list[dict[str, Any]]) -> None:
        self.script = list(script)

    async def send(self, message: str) -> None:
        raise AssertionError("the combined stream needs no subscribe message")

    async def recv(self) -> str:
        await asyncio.sleep(0)  # let snapshot fetches run between messages
        if not self.script:
            await asyncio.sleep(3600)  # goes quiet
        data = self.script.pop(0)
        stream = "btcusdt@trade" if data["e"] == "trade" else "btcusdt@depth@100ms"
        return json.dumps({"stream": stream, "data": data})


def trade(t: int) -> dict[str, Any]:
    return {"e": "trade", "E": 0, "s": "BTCUSDT", "t": t, "p": "100.5", "q": "0.1",
            "T": 0, "m": True, "M": True}  # fmt: skip


def test_the_recorder_resyncs_after_a_gap_and_the_check_rebuilds_it(tmp_path: Path) -> None:
    sessions = [
        FakeSocket([
            depth(100, 105), trade(7), depth(106, 110, asks=[["101.00", "0.5"]]),
            trade(8), trade(10),  # trade 9 never arrived
            depth(111, 112), depth(115, 116),  # 113..114 were lost
            depth(117, 118, bids=[["99.50", "4"]]),
        ]),
        FakeSocket([depth(300, 301)]),
    ]  # fmt: skip
    snapshots = iter([105, 116, 300])
    fetched: list[str] = []
    used: list[FakeSocket] = []

    @contextlib.asynccontextmanager
    async def connect(url: str) -> AsyncIterator[FakeSocket]:
        used.append(sessions[len(used)])
        yield used[-1]

    async def fetch(symbol: str) -> str:
        fetched.append(symbol)
        return json.dumps(snapshot(next(snapshots)))

    stop = asyncio.Event()

    async def no_sleep(_: float) -> None:
        if len(used) == len(sessions):
            stop.set()

    writers = Writers(tmp_path)

    async def go() -> None:
        await run_feed(
            ["BTCUSDT"], "wss://example", writers, connect, fetch, stop,
            silence=0.2, poll=0.01, snapshot_retry=0.0, sleep=no_sleep,
        )  # fmt: skip

    asyncio.run(go())
    writers.close()
    assert fetched == ["BTCUSDT"] * 3

    def marks(stream: str) -> list[str]:
        rows = [t for p in sorted((tmp_path / stream).rglob("*.gz")) for _, t in read_rows(p)]
        return [json.loads(t)["recorder"] for t in rows if t.startswith('{"recorder"')]

    assert marks("depth") == [
        "connect", "synced", "gap", "synced", "disconnect", "connect", "synced", "disconnect",
    ]  # fmt: skip
    assert marks("trade") == ["connect", "trade_id_jump", "disconnect", "connect", "disconnect"]

    report = check(tmp_path)
    r = report.symbols["BTCUSDT"]
    assert (report.connects, report.disconnects) == (2, 2)
    assert (r.snapshots, r.gaps, r.crossed, r.trades, r.trade_id_jumps) == (3, 1, 0, 3, 1)
    assert r.update_id == 301  # the second session's book synced from its own snapshot


def test_failing_snapshots_end_the_session_after_five(tmp_path: Path) -> None:
    @contextlib.asynccontextmanager
    async def connect(url: str) -> AsyncIterator[FakeSocket]:
        yield FakeSocket([depth(100, 105)])

    calls: list[str] = []

    async def fetch(symbol: str) -> str:
        calls.append(symbol)
        raise OSError("HTTP Error 429: Too Many Requests")

    stop = asyncio.Event()

    async def stop_now(_: float) -> None:
        stop.set()

    writers = Writers(tmp_path)
    feed = run_feed(
        ["BTCUSDT"], "wss://example", writers, connect, fetch, stop,
        silence=5.0, poll=0.01, snapshot_retry=0.0, sleep=stop_now,
    )  # fmt: skip
    asyncio.run(feed)
    writers.close()
    rows = [t for p in sorted((tmp_path / "depth").rglob("*.gz")) for _, t in read_rows(p)]
    marks = [json.loads(t) for t in rows if t.startswith('{"recorder"')]
    assert len(calls) == 5
    assert [m["recorder"] for m in marks] == ["connect"] + ["snapshot_failed"] * 5 + ["disconnect"]
    assert "5 snapshots failed in a row" in marks[-1]["error"]


def _day(root: Path, stream: str, day: str, name: str, body: bytes) -> Path:
    p = root / stream / day / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(body)
    return p


def test_archive_moves_only_finished_days_and_verifies_each_copy(tmp_path: Path) -> None:
    root, to = tmp_path / "rec", tmp_path / "drive"
    old = _day(root, "depth", "2026-11-01", "05.1.tsv.gz", b"old")
    _day(root, "trade", "2026-11-01", "05.1.tsv.gz", b"t")
    recent = _day(root, "depth", "2026-12-13", "05.1.tsv.gz", b"new")
    m = archive(root, to, keep_days=30, today=dt.date(2026, 12, 14))
    assert (m.days, m.files, m.bytes) == (2, 2, 4)
    assert not old.exists()
    assert not old.parent.exists()
    assert (to / "depth" / "2026-11-01" / "05.1.tsv.gz").read_bytes() == b"old"
    assert recent.exists()  # inside the 30 days kept
    assert not list(to.rglob("*.part"))


def test_archive_never_overwrites_a_different_file(tmp_path: Path) -> None:
    root, to = tmp_path / "rec", tmp_path / "drive"
    src = _day(root, "depth", "2026-11-01", "05.1.tsv.gz", b"ours")
    _day(to, "depth", "2026-11-01", "05.1.tsv.gz", b"theirs")
    with pytest.raises(ArchiveConflict):
        archive(root, to, keep_days=30, today=dt.date(2026, 12, 14))
    assert src.read_bytes() == b"ours"
    assert (to / "depth" / "2026-11-01" / "05.1.tsv.gz").read_bytes() == b"theirs"


def test_archive_dry_run_and_minimum_keep(tmp_path: Path) -> None:
    root, to = tmp_path / "rec", tmp_path / "drive"
    src = _day(root, "depth", "2026-11-01", "05.1.tsv.gz", b"x")
    assert archive(root, to, keep_days=30, today=dt.date(2026, 12, 14), dry_run=True).files == 1
    assert src.exists()
    assert not to.exists()
    with pytest.raises(ValueError, match="at least"):
        archive(root, to, keep_days=1)


def test_check_reads_the_recorder_folder_and_the_archive_as_one(tmp_path: Path) -> None:
    rec, drive = tmp_path / "rec", tmp_path / "drive"
    hour = 3_600 * 10**9
    t0 = int(dt.datetime(2026, 11, 1, 5, tzinfo=dt.UTC).timestamp()) * 10**9
    old = HourlyWriter(rec, "trade", start_ns=1)
    old.write(t0, json.dumps({"stream": "btcusdt@trade", "data": trade(1)}))
    old.close()
    # the old day now lives only in the archive
    archive(rec, drive, keep_days=30, today=dt.date(2026, 12, 14))
    new = HourlyWriter(rec, "trade", start_ns=2)
    new.write(t0 + 40 * 24 * hour, json.dumps({"stream": "btcusdt@trade", "data": trade(2)}))
    new.close()
    assert list((drive / "trade").iterdir())
    assert not (rec / "trade" / "2026-11-01").exists()
    r = check([rec, drive])
    assert r.symbols["BTCUSDT"].trades == 2
    assert r.first_ns == t0
