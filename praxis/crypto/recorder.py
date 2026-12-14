"""Record Binance's public order-book updates and trades to disk, for the market-making
research.

One WebSocket connection carries two streams per symbol, with no account or key:

* ``<symbol>@depth@100ms``: every change to the book's price levels, batched each 100 ms.
  Each event carries the update ids it covers, so a lost update is detected exactly. The
  recorder keeps the book (``praxis.crypto.l2book``) only to check that: it starts from a
  REST snapshot, which is recorded too, and a gap throws the book away and takes a new
  snapshot, without dropping the connection.
* ``<symbol>@trade``: each trade's id, price, size, time and which side was resting.

Every message is written exactly as received, behind the nanosecond time it arrived:
``<receive_ns>\\t<message>``, one per line, in gzip files rotated each UTC hour at
``<root>/<stream>/<YYYY-MM-DD>/<HH>.<start>.tsv.gz``, for the streams ``depth``, ``trade`` and
``snapshot``. The recorder's own events (connect, synced, gap, disconnect, trade id jumps)
are written in the same files as ``{"recorder": ...}`` lines, so every gap is marked where
it happened. ``praxis.crypto.check`` rebuilds the books from a recording.

Binance ends every connection after 24 hours; the recorder reconnects and resyncs. Run it
on a machine that stays on, under a service manager that restarts it:

    python -m praxis.crypto.recorder --root /data/crypto --symbols BTCUSDT ETHUSDT
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import gzip
import json
import logging
import shutil
import signal
import sys
import time
import zlib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import IO, Any, Protocol

from praxis.crypto import binance
from praxis.crypto.l2book import Gap, L2Book

log = logging.getLogger("praxis.recorder")

SILENCE_SECONDS = 60.0  # no message at all for this long ends the session
POLL_SECONDS = 0.25  # how often finished snapshot fetches are picked up between messages
FLUSH_SECONDS = 5.0
MAX_BACKOFF = 60.0
SNAPSHOT_RETRY_SECONDS = 2.0
MAX_SNAPSHOT_FAILURES = 5  # in a row for one symbol, then the session reconnects


class Connection(Protocol):
    async def send(self, message: str) -> None: ...
    async def recv(self) -> str | bytes: ...


Connect = Callable[[str], contextlib.AbstractAsyncContextManager[Connection]]
FetchSnapshot = Callable[[str], Awaitable[str]]


class HourlyWriter:
    """Writes ``<ns>\\t<line>`` rows to one gzip file per stream per UTC hour.

    Each writer has its own files, named by the time it started, so a run that died
    without closing its file (a crash, a power cut) never has a later run appended behind
    the cut. Data is flushed every few seconds; a cut-off file is read up to its last
    complete row (``read_rows``)."""

    def __init__(self, root: Path, stream: str, start_ns: int | None = None) -> None:
        self.root = root
        self.stream = stream
        self.start_ns = time.time_ns() if start_ns is None else start_ns
        self._hour: str | None = None
        self._file: IO[str] | None = None
        self.lines = 0

    def path_for(self, ns: int) -> Path:
        t = dt.datetime.fromtimestamp(ns / 1e9, tz=dt.UTC)
        return self.root / self.stream / t.strftime("%Y-%m-%d") / f"{t:%H}.{self.start_ns}.tsv.gz"

    def write(self, ns: int, line: str) -> None:
        path = self.path_for(ns)
        hour = str(path)
        if hour != self._hour:
            self.close()
            path.parent.mkdir(parents=True, exist_ok=True)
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
    """The rows of one recorded file: (receive time in ns, message text). A file cut off
    by a crash is read up to its last complete row."""
    rows = []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        try:
            for line in f:
                if not line.endswith("\n"):
                    break  # the row being written when the file was cut
                ns, _, text = line[:-1].partition("\t")
                rows.append((int(ns), text))
        except (EOFError, zlib.error):
            pass
    return rows


class SessionEnded(Exception):
    """The connection must be reopened: it went quiet, or snapshots keep failing."""


class Writers:
    def __init__(self, root: Path) -> None:
        start = time.time_ns()
        self.depth = HourlyWriter(root, "depth", start)
        self.trade = HourlyWriter(root, "trade", start)
        self.snapshot = HourlyWriter(root, "snapshot", start)
        self.all = [self.depth, self.trade, self.snapshot]

    def mark_all(self, event: str, **fields: object) -> None:
        """A connection event: it affects every stream, so it is marked in each."""
        for w in (self.depth, self.trade):
            w.mark(event, **fields)

    def flush(self) -> None:
        for w in self.all:
            w.flush()

    def close(self) -> None:
        for w in self.all:
            w.close()


async def run_feed(
    symbols: list[str],
    url: str,
    writers: Writers,
    connect: Connect,
    fetch: FetchSnapshot,
    stop: asyncio.Event,
    silence: float = SILENCE_SECONDS,
    poll: float = POLL_SECONDS,
    snapshot_retry: float = SNAPSHOT_RETRY_SECONDS,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> None:
    """Record every stream of ``symbols`` until ``stop`` is set, reconnecting with backoff."""
    backoff = 1.0
    while not stop.is_set():
        session = _Session(symbols, writers, fetch, snapshot_retry)
        try:
            async with connect(url) as ws:
                writers.mark_all("connect", url=url)
                quiet_since = time.monotonic()
                while not stop.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=poll)
                    except TimeoutError:
                        if time.monotonic() - quiet_since > silence:
                            raise SessionEnded(f"no message for {silence:.0f}s") from None
                    else:
                        quiet_since = time.monotonic()
                        session.on_message(time.time_ns(), raw)
                        backoff = 1.0
                    session.collect_snapshots()
        except (SessionEnded, OSError, ValueError, RuntimeError, KeyError) as e:
            log.warning("feed: %s: %s", type(e).__name__, e)
            writers.mark_all("disconnect", error=f"{type(e).__name__}: {e}"[:300])
        except Exception as e:  # the library's own connection-closed errors, among others
            log.warning("feed: %s: %s", type(e).__name__, e)
            writers.mark_all("disconnect", error=f"{type(e).__name__}: {e}"[:300])
        finally:
            session.cancel()
        writers.flush()
        if stop.is_set():
            break
        await sleep(backoff)
        backoff = min(backoff * 2, MAX_BACKOFF)


class _Session:
    """One connection's books, snapshot fetches and trade-id checks."""

    def __init__(
        self, symbols: list[str], writers: Writers, fetch: FetchSnapshot, retry: float
    ) -> None:
        self.books = {s.upper(): L2Book(s.upper()) for s in symbols}
        self.writers = writers
        self.fetch = fetch
        self.retry = retry
        self.fetching: dict[str, asyncio.Task[str]] = {}
        self.failures = dict.fromkeys(self.books, 0)
        self.last_trade: dict[str, int] = {}

    def on_message(self, ns: int, raw: str | bytes) -> None:
        text = raw.decode() if isinstance(raw, bytes) else raw
        message = json.loads(text)
        data = message.get("data") if isinstance(message, dict) else None
        kind = data.get("e") if isinstance(data, dict) else None
        if kind == "depthUpdate":
            assert isinstance(data, dict)
            self.writers.depth.write(ns, text)
            self._depth(data)
        elif kind == "trade":
            assert isinstance(data, dict)
            self.writers.trade.write(ns, text)
            self._trade(data)
        else:  # anything else, a shutdown notice included, is kept where it is seen
            self.writers.depth.write(ns, text)

    def _depth(self, event: dict[str, Any]) -> None:
        symbol = event["s"]
        book = self.books[symbol]
        try:
            book.on_event(event)
        except Gap as e:
            log.warning("%s", e)
            self.writers.depth.mark("gap", symbol=symbol, expected=e.expected, got=e.got)
        if not book.synced and symbol not in self.fetching:
            self._fetch(symbol, delay=0.0)

    def _trade(self, trade: dict[str, Any]) -> None:
        symbol, tid = trade["s"], int(trade["t"])
        prev = self.last_trade.get(symbol)
        if prev is not None and tid != prev + 1:
            self.writers.trade.mark("trade_id_jump", symbol=symbol, after=prev, next=tid)
        self.last_trade[symbol] = tid

    def _fetch(self, symbol: str, delay: float) -> None:
        async def fetch() -> str:
            if delay:
                await asyncio.sleep(delay)
            return await self.fetch(symbol)

        self.fetching[symbol] = asyncio.create_task(fetch())

    def collect_snapshots(self) -> None:
        for symbol, task in list(self.fetching.items()):
            if not task.done():
                continue
            del self.fetching[symbol]
            book = self.books[symbol]
            try:
                raw = task.result()
            except Exception as e:  # a refused or failed request: try again shortly
                self._failed(symbol, f"{type(e).__name__}: {e}")
                continue
            ns = time.time_ns()
            self.writers.snapshot.write(ns, f'{{"symbol":"{symbol}","snapshot":{raw.strip()}}}')
            snapshot = json.loads(raw)
            try:
                loaded = book.load_snapshot(snapshot)
            except Gap as e:
                self.writers.depth.mark("gap", symbol=symbol, expected=e.expected, got=e.got)
                self._fetch(symbol, delay=0.0)
                continue
            if not loaded:
                self._failed(symbol, "snapshot older than the first buffered event")
                continue
            self.failures[symbol] = 0
            self.writers.depth.mark(
                "synced", symbol=symbol, snapshot=int(snapshot["lastUpdateId"]),
                update_id=book.update_id,
            )  # fmt: skip

    def _failed(self, symbol: str, why: str) -> None:
        self.failures[symbol] += 1
        self.writers.depth.mark("snapshot_failed", symbol=symbol, error=why[:300])
        if self.failures[symbol] >= MAX_SNAPSHOT_FAILURES:
            raise SessionEnded(f"{symbol}: {self.failures[symbol]} snapshots failed in a row")
        self._fetch(symbol, delay=self.retry)

    def cancel(self) -> None:
        for task in self.fetching.values():
            task.cancel()
        self.fetching.clear()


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


async def _fetch_snapshot(symbol: str) -> str:
    return await asyncio.to_thread(binance.fetch_snapshot, symbol)


async def record(args: argparse.Namespace) -> int:
    """Record until stopped. Returns the exit code: 0, or 3 if the disk filled up."""
    root = Path(args.root)
    root.mkdir(parents=True, exist_ok=True)
    stop = asyncio.Event()
    with contextlib.suppress(NotImplementedError):  # no signal handlers on Windows
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)

    writers = Writers(root)
    symbols = [s.upper() for s in args.symbols]
    url = binance.combined_url(symbols)
    tasks = [
        asyncio.create_task(
            run_feed(symbols, url, writers, _websocket_connect, _fetch_snapshot, stop)
        ),
        asyncio.create_task(flush_often(writers.all, stop)),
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
        writers.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record Binance's public book updates and trades.")
    parser.add_argument("--root", default="data/crypto")
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    parser.add_argument("--min-free-gb", type=float, default=5.0)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return asyncio.run(record(args))


if __name__ == "__main__":
    sys.exit(main())
