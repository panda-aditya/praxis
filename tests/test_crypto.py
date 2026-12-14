"""The Kraken level 3 book, request signing and the recorder (praxis.crypto)."""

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

from praxis.crypto import kraken
from praxis.crypto.l3book import ChecksumMismatch, L3Book, apply_message, digits
from praxis.crypto.recorder import HourlyWriter, read_rows, run_stream

# Kraken's worked example (docs.kraken.com, "L3 checksum v2"): BTC/USD, expected 1063832831.
EXAMPLE_BIDS = [
    ("44939.4", "0.88968699"), ("44939.4", "0.45210000"), ("44939.4", "0.10000000"),
    ("44939.4", "0.14296323"), ("44939.4", "0.25000000"), ("44939.4", "0.10292988"),
    ("44939.4", "0.33880000"), ("44939.4", "1.28140860"), ("44937.1", "0.03346877"),
    ("44934.7", "0.35630000"), ("44930.2", "0.22734299"), ("44930.2", "0.01000000"),
    ("44930.2", "0.05550000"), ("44930.2", "0.70000000"), ("44930.2", "0.15000000"),
    ("44928.0", "0.00105240"), ("44919.6", "0.33870000"), ("44919.5", "0.07610000"),
    ("44912.0", "0.35630000"), ("44909.7", "0.06690000"), ("44901.9", "0.00088982"),
]  # fmt: skip
EXAMPLE_ASKS = [
    ("44939.5", "4.52308393"), ("44939.5", "0.00111261"), ("44939.5", "0.00100000"),
    ("44939.5", "0.01000000"), ("44950.0", "0.10334926"), ("44953.0", "0.00064537"),
    ("44955.0", "0.00250000"), ("44959.6", "0.35630000"), ("44959.6", "0.35630000"),
    ("44960.1", "0.00338072"), ("44960.2", "0.88967575"), ("44967.0", "3.14392283"),
    ("44978.5", "0.06778960"), ("44979.2", "0.35630000"),
]  # fmt: skip


def orders(rows: list[tuple[str, str]], prefix: str) -> list[dict[str, Any]]:
    return [
        {"order_id": f"{prefix}{i}", "limit_price": Decimal(p), "order_qty": Decimal(q)}
        for i, (p, q) in enumerate(rows)
    ]


def example_book(depth: int = 100) -> L3Book:
    book = L3Book("BTC/USD", depth)
    book.snapshot({"bids": orders(EXAMPLE_BIDS, "B"), "asks": orders(EXAMPLE_ASKS, "A")})
    return book


def test_checksum_matches_krakens_worked_example() -> None:
    assert example_book().checksum() == 1063832831
    assert digits(Decimal("0.00100000")) == "100000"
    assert digits(Decimal("44928.0")) == "449280"


def test_parsing_keeps_trailing_zeros() -> None:
    entry = json.loads('{"limit_price": 44928.0, "order_qty": 0.45210000}', parse_float=Decimal)
    assert digits(entry["limit_price"]) + digits(entry["order_qty"]) == "44928045210000"


def test_updates_add_modify_delete_and_amend() -> None:
    book = example_book()
    book.update(
        {
            "bids": [
                {"event": "modify", "order_id": "B0", "limit_price": "44939.4", "order_qty": "0.5"},
                {"event": "delete", "order_id": "B8", "limit_price": "44937.1", "order_qty": "0"},
                {"event": "add", "order_id": "N1", "limit_price": "44939.4", "order_qty": "1"},
                # A price amend: delete at the old price, add at the new, same id.
                {"event": "delete", "order_id": "B9", "limit_price": "44934.7", "order_qty": "0"},
                {"event": "add", "order_id": "B9", "limit_price": "44939.9", "order_qty": "0.3"},
            ]
        }
    )
    levels = dict(book.levels("bids"))
    best = levels[Decimal("44939.4")]
    assert best[0] == ("B0", Decimal("0.5"))  # modified in place, kept its queue spot
    assert best[-1] == ("N1", Decimal(1))  # added at the back
    assert Decimal("44937.1") not in levels  # the emptied level is gone
    assert Decimal("44934.7") not in levels
    assert book.levels("bids")[0] == (Decimal("44939.9"), [("B9", Decimal("0.3"))])
    with pytest.raises(ValueError, match="unknown level3 event"):
        book.update({"asks": [{"event": "trade", "order_id": "x"}]})


def test_book_is_cut_to_the_subscribed_depth() -> None:
    book = example_book(depth=3)
    assert [p for p, _ in book.levels("bids")] == [
        Decimal("44939.4"), Decimal("44937.1"), Decimal("44934.7")
    ]  # fmt: skip
    assert len(book.levels("asks")) == 3
    # An order below the depth is dropped; a later delete of it is harmless.
    book.update({"bids": [{"event": "delete", "order_id": "B20"}]})


def test_apply_message_checks_every_checksum() -> None:
    books = {"BTC/USD": L3Book("BTC/USD", 100)}
    snapshot = {
        "channel": "level3",
        "type": "snapshot",
        "data": [
            {
                "symbol": "BTC/USD",
                "checksum": 1063832831,
                "bids": orders(EXAMPLE_BIDS, "B"),
                "asks": orders(EXAMPLE_ASKS, "A"),
            }
        ],
    }
    assert apply_message(books, snapshot) == 1
    update = {
        "channel": "level3",
        "type": "update",
        "data": [{"symbol": "BTC/USD", "checksum": 1063832831, "bids": [], "asks": []}],
    }
    assert apply_message(books, update) == 1
    update["data"][0]["checksum"] = 1  # type: ignore[index]
    with pytest.raises(ChecksumMismatch):
        apply_message(books, update)
    assert apply_message(books, {"channel": "heartbeat"}) == 0


def test_signature_matches_krakens_example() -> None:
    # docs.kraken.com, "Spot REST authentication", examples table.
    secret = (
        "kQH5HW/8p1uGOVjbgWA7FunAmGO8lsSUXNsu3eow76sz84Q18fWxnyRzBHCd3pd5nE9qa99HAZtuZuj6F1huXg=="
    )
    data = "nonce=1616492376594&ordertype=limit&pair=XBTUSD&price=37500&type=buy&volume=1.25"
    assert kraken.sign("/0/private/AddOrder", "1616492376594", data, secret) == (
        "4/dpxb3iT4tp/ZCVEwSnEsLxx0bqyhLpdfOpc6fn7OR8+UClSV5n9E6aSS8MPtnRfp32bAb0nmbRn6H8ndwLUQ=="
    )


def test_writer_rotates_each_hour_and_appends(tmp_path: Path) -> None:
    hour = 3_600 * 10**9
    t0 = int(dt.datetime(2026, 12, 14, 8, 40, tzinfo=dt.UTC).timestamp()) * 10**9
    w = HourlyWriter(tmp_path, "trade")
    w.write(t0, '{"a": 1}')
    w.write(t0 + hour, '{"b": 2}')
    w.close()
    again = HourlyWriter(tmp_path, "trade")  # a restart in the same hour appends
    again.write(t0 + 1, '{"c": 3}')
    again.close()
    first, second = w.path_for(t0), w.path_for(t0 + hour)
    assert first.parts[-3:] == ("trade", "2026-12-14", "08.tsv.gz")
    assert second.name == "09.tsv.gz"
    assert read_rows(first) == [(t0, '{"a": 1}'), (t0 + 1, '{"c": 3}')]
    assert read_rows(second) == [(t0 + hour, '{"b": 2}')]


# --- The recording loop, against a fake exchange -----------------------------------------


class FakeSocket:
    def __init__(self, script: list[str]) -> None:
        self.script = list(script)
        self.sent: list[str] = []

    async def send(self, message: str) -> None:
        self.sent.append(message)

    async def recv(self) -> str:
        if not self.script:
            await asyncio.sleep(3600)  # goes quiet
        return self.script.pop(0)


def snapshot_message(checksum: int) -> str:
    """The example book as Kraken would send it: numbers with all their digits."""

    def side(rows: list[tuple[str, str]], prefix: str) -> str:
        return ",".join(
            f'{{"order_id":"{prefix}{i}","limit_price":{p},"order_qty":{q}}}'
            for i, (p, q) in enumerate(rows)
        )

    entry = (
        f'{{"symbol":"BTC/USD","checksum":{checksum},'
        f'"bids":[{side(EXAMPLE_BIDS, "B")}],"asks":[{side(EXAMPLE_ASKS, "A")}]}}'
    )
    return f'{{"channel":"level3","type":"snapshot","data":[{entry}]}}'


def test_a_bad_checksum_resubscribes_and_gaps_are_marked(tmp_path: Path) -> None:
    result = {"channel": "level3", "symbol": "BTC/USD"}
    ack = json.dumps({"method": "subscribe", "success": True, "result": result})
    sessions = [
        FakeSocket([ack, '{"channel":"heartbeat"}', snapshot_message(1063832831)]),
        FakeSocket([ack, snapshot_message(42)]),  # a checksum Kraken would not send
        FakeSocket([ack, snapshot_message(1063832831)]),
    ]
    used: list[FakeSocket] = []

    @contextlib.asynccontextmanager
    async def connect(url: str) -> AsyncIterator[FakeSocket]:
        used.append(sessions[len(used)])
        yield used[-1]

    stop = asyncio.Event()
    tokens = iter(range(100))

    async def no_sleep(_: float) -> None:
        if len(used) == len(sessions):
            stop.set()

    writer = HourlyWriter(tmp_path, "level3")

    async def go() -> None:
        books = {"BTC/USD": L3Book("BTC/USD", 100)}
        await run_stream(
            "level3", "wss://example", lambda: f"sub {next(tokens)}", writer, connect,
            stop, books, silence=0.05, sleep=no_sleep,
        )  # fmt: skip

    asyncio.run(go())
    writer.close()
    assert [s.sent for s in used] == [["sub 0"], ["sub 1"], ["sub 2"]]  # a fresh token each
    rows = [text for path in sorted(tmp_path.rglob("*.gz")) for _, text in read_rows(path)]
    events = [json.loads(t).get("recorder") for t in rows if t.startswith('{"recorder"')]
    assert events == [
        "connect", "subscribed", "disconnect",  # went quiet after the snapshot
        "connect", "subscribed", "checksum_mismatch",
        "connect", "subscribed", "disconnect",
    ]  # fmt: skip
    assert not any("heartbeat" in t for t in rows)
    assert sum('"type":"snapshot"' in t for t in rows) == 3  # every message kept as sent
