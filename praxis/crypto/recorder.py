"""Record Kraken's order-by-order book and trades to disk, for the market-making research.

Two WebSocket streams run side by side:

* ``level3`` (authenticated, ``ws-l3.kraken.com``): every add, modify and delete of every
  order within the subscribed depth, after a snapshot. Kraken's checksum is checked after
  every message against a book kept here (``praxis.crypto.l3book``); a mismatch, a gap or
  a silent connection ends the session and resubscribes, which starts with a new snapshot.
* ``trade`` (public, ``ws.kraken.com``): each trade's side, price, size and trade id. The
  level 3 feed does not say whether a delete was a fill or a cancel; the trades do.

Every message is written exactly as received, behind the nanosecond time it arrived:
``<receive_ns>\\t<message>``, one per line, in gzip files rotated each UTC hour at
``<root>/<stream>/<YYYY-MM-DD>/<HH>.tsv.gz``. Heartbeats are not written. The recorder's
own events (connect, subscribed, disconnect, checksum mismatch) are written in the same
files as ``{"recorder": ...}`` lines, so every gap in the data is marked where it happened.
Parsing the recording into replayable sessions is a separate, later step.

Run it on a machine that stays on, under a service manager that restarts it:

    KRAKEN_API_KEY=... KRAKEN_API_SECRET=... python -m praxis.crypto.recorder --root /data/crypto
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import gzip
import json
import logging
import os
import shutil
import signal
import sys
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import IO, Any, Protocol

from praxis.crypto import kraken
from praxis.crypto.l3book import ChecksumMismatch, L3Book, apply_message

log = logging.getLogger("praxis.recorder")

DEPTHS = (10, 100, 1000)
SILENCE_SECONDS = 60.0  # no message at all for this long ends the session
FLUSH_SECONDS = 5.0
MAX_BACKOFF = 60.0


class Connection(Protocol):
    async def send(self, message: str) -> None: ...
    async def recv(self) -> str | bytes: ...


Connect = Callable[[str], contextlib.AbstractAsyncContextManager[Connection]]


class HourlyWriter:
    """Appends ``<ns>\\t<line>`` rows to one gzip file per stream per UTC hour."""

    def __init__(self, root: Path, stream: str) -> None:
        self.root = root
        self.stream = stream
        self._hour: str | None = None
        self._file: IO[str] | None = None
        self.lines = 0

    def path_for(self, ns: int) -> Path:
        t = dt.datetime.fromtimestamp(ns / 1e9, tz=dt.UTC)
        return self.root / self.stream / t.strftime("%Y-%m-%d") / f"{t:%H}.tsv.gz"

    def write(self, ns: int, line: str) -> None:
        path = self.path_for(ns)
        hour = str(path)
        if hour != self._hour:
            self.close()
            path.parent.mkdir(parents=True, exist_ok=True)
            # Append: a restart within the hour adds a new gzip member, which gzip
            # readers read straight on from the last one.
            self._file = gzip.open(path, "at", encoding="utf-8", compresslevel=6)  # noqa: SIM115
            self._hour = hour
        assert self._file is not None
        self._file.write(f"{ns}\t{line.replace(chr(10), ' ')}\n")
        self.lines += 1

    def mark(self, event: str, **fields: object) -> None:
        self.write(time.time_ns(), json.dumps({"recorder": event, **fields}))

    def flush(self) -> None:
        if self._file is not None:
            self._file.flush()

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
            self._hour = None


def read_rows(path: Path) -> list[tuple[int, str]]:
    """The rows of one recorded file: (receive time in ns, message text)."""
    rows = []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            ns, _, text = line.rstrip("\n").partition("\t")
            rows.append((int(ns), text))
    return rows


class SessionEnded(Exception):
    """The stream must reconnect: the server rejected a subscription, a checksum failed,
    or the connection went quiet."""


def _is_heartbeat(message: dict[str, Any]) -> bool:
    return message.get("channel") == "heartbeat"


async def run_stream(
    name: str,
    url: str,
    make_subscribe: Callable[[], str],
    writer: HourlyWriter,
    connect: Connect,
    stop: asyncio.Event,
    books: dict[str, L3Book] | None = None,
    silence: float = SILENCE_SECONDS,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> None:
    """Record one stream until ``stop`` is set, reconnecting with backoff."""
    backoff = 1.0
    while not stop.is_set():
        try:
            subscription = make_subscribe()  # a fresh token for each session
            async with connect(url) as ws:
                writer.mark("connect", stream=name)
                await ws.send(subscription)
                while not stop.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=silence)
                    except TimeoutError as e:
                        raise SessionEnded(f"no message for {silence:.0f}s") from e
                    ns = time.time_ns()
                    text = raw.decode() if isinstance(raw, bytes) else raw
                    message = json.loads(text, parse_float=Decimal)
                    if not isinstance(message, dict) or _is_heartbeat(message):
                        continue
                    writer.write(ns, text)
                    if message.get("method") == "subscribe":
                        if not message.get("success"):
                            raise SessionEnded(f"subscribe refused: {message.get('error')}")
                        writer.mark("subscribed", stream=name, result=_plain(message))
                        backoff = 1.0
                    if books is not None:
                        apply_message(books, message)
        except ChecksumMismatch as e:
            log.warning("%s: %s; resubscribing", name, e)
            writer.mark("checksum_mismatch", stream=name, symbol=e.symbol)
        except (SessionEnded, OSError, ValueError, RuntimeError) as e:
            log.warning("%s: %s", name, e)
            writer.mark("disconnect", stream=name, error=str(e)[:300])
        except Exception as e:  # the library's own connection-closed errors, among others
            log.warning("%s: %s: %s", name, type(e).__name__, e)
            writer.mark("disconnect", stream=name, error=f"{type(e).__name__}: {e}"[:300])
        writer.flush()
        if stop.is_set():
            break
        await sleep(backoff)
        backoff = min(backoff * 2, MAX_BACKOFF)


def _plain(message: dict[str, Any]) -> object:
    return json.loads(json.dumps(message.get("result"), default=str))


async def watch_disk(root: Path, min_free_bytes: int, stop: asyncio.Event) -> bool:
    """Stop everything when the disk is nearly full. Returns True if it did."""
    while not stop.is_set():
        free = shutil.disk_usage(root).free
        if free < min_free_bytes:
            log.error("only %.1f GB free under %s; stopping", free / 1e9, root)
            stop.set()
            return True
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=60)
    return False


async def flush_often(writers: list[HourlyWriter], stop: asyncio.Event) -> None:
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=FLUSH_SECONDS)
        for w in writers:
            w.flush()


def _websocket_connect(url: str) -> contextlib.AbstractAsyncContextManager[Connection]:
    from websockets.asyncio.client import connect

    return connect(url, ping_interval=20, ping_timeout=20, max_size=2**24, open_timeout=30)


async def record(args: argparse.Namespace, key: str, secret: str) -> int:
    """Record until stopped. Returns the exit code: 0, or 3 if the disk filled up."""
    root = Path(args.root)
    root.mkdir(parents=True, exist_ok=True)
    stop = asyncio.Event()
    with contextlib.suppress(NotImplementedError):  # no signal handlers on Windows
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)

    l3 = HourlyWriter(root, "level3")
    trades = HourlyWriter(root, "trade")
    books = {s: L3Book(s, args.depth) for s in args.symbols}

    def l3_subscribe() -> str:
        token = kraken.websocket_token(key, secret)
        return kraken.subscribe(
            "level3", args.symbols, depth=args.depth, snapshot=True, token=token
        )

    def trade_subscribe() -> str:
        return kraken.subscribe("trade", args.symbols, snapshot=False)

    tasks = [
        asyncio.create_task(
            run_stream("level3", kraken.L3_URL, l3_subscribe, l3, _websocket_connect, stop, books)
        ),
        asyncio.create_task(
            run_stream(
                "trade", kraken.PUBLIC_URL, trade_subscribe, trades, _websocket_connect, stop
            )
        ),
        asyncio.create_task(flush_often([l3, trades], stop)),
    ]
    disk = asyncio.create_task(watch_disk(root, int(args.min_free_gb * 1e9), stop))
    try:
        disk_full = await disk
        await asyncio.gather(*tasks)
        return 3 if disk_full else 0
    finally:
        stop.set()
        for t in tasks:
            t.cancel()
        l3.close()
        trades.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record Kraken's level 3 book and trades.")
    parser.add_argument("--root", default="data/crypto")
    parser.add_argument("--symbols", nargs="+", default=["BTC/USD", "ETH/USD"])
    parser.add_argument("--depth", type=int, choices=DEPTHS, default=100)
    parser.add_argument("--min-free-gb", type=float, default=5.0)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    key = os.environ.get("KRAKEN_API_KEY", "")
    secret = os.environ.get("KRAKEN_API_SECRET", "")
    if not key or not secret:
        log.error("KRAKEN_API_KEY and KRAKEN_API_SECRET must be set")
        return 2
    return asyncio.run(record(args, key, secret))


if __name__ == "__main__":
    sys.exit(main())
