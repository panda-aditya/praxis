"""Rebuild the order books from a recording and report how complete and sound it is.

It replays the ``depth`` and ``snapshot`` files in the order they were received, through
the same ``L2Book`` the recorder used: a ``connect`` mark resets every book, a snapshot
starts one, and an event that does not join the one before it is a gap. For each symbol
it reports the share of depth events that landed in a synced book, the gaps and resyncs,
any moment the best bid reached the best ask, and the last top of book.

    python -m praxis.crypto.check --root /var/lib/praxis/crypto

``--root`` takes several folders, such as the recorder's own and the archive that
praxis.crypto.archive moves finished days to; their files are read as one recording.
"""

from __future__ import annotations

import argparse
import heapq
import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from praxis.crypto.l2book import Gap, L2Book
from praxis.crypto.recorder import read_rows


@dataclass
class SymbolReport:
    events: int = 0
    applied: int = 0  # events received while the book was synced
    snapshots: int = 0
    gaps: int = 0
    crossed: int = 0
    trades: int = 0
    trade_id_jumps: int = 0
    best: tuple[Decimal | None, Decimal | None] = (None, None)
    update_id: int | None = None


@dataclass
class Report:
    symbols: dict[str, SymbolReport] = field(default_factory=dict)
    connects: int = 0
    disconnects: int = 0
    first_ns: int | None = None
    last_ns: int | None = None

    def symbol(self, s: str) -> SymbolReport:
        return self.symbols.setdefault(s, SymbolReport())


def _files(roots: list[Path], stream: str) -> list[Path]:
    """Every file of a stream across the roots, in recording order; a file in two roots is
    read once."""
    found: dict[str, Path] = {}
    for root in roots:
        for path in (root / stream).rglob("*.tsv.gz"):
            found.setdefault(path.relative_to(root / stream).as_posix(), path)
    return [found[k] for k in sorted(found)]


def _rows(roots: list[Path], stream: str) -> Iterator[tuple[int, str, str]]:
    for path in _files(roots, stream):
        for ns, text in read_rows(path):
            yield ns, stream, text


def check(root: Path | list[Path]) -> Report:
    roots = [root] if isinstance(root, Path) else root
    report = Report()
    books: dict[str, L2Book] = {}
    merged = heapq.merge(
        _rows(roots, "depth"), _rows(roots, "snapshot"), _rows(roots, "trade"),
        key=lambda r: r[0],
    )  # fmt: skip
    for ns, stream, text in merged:
        report.first_ns = ns if report.first_ns is None else report.first_ns
        report.last_ns = ns
        message = json.loads(text)
        mark = message.get("recorder")
        if mark is not None:
            if stream == "depth" and mark == "connect":
                report.connects += 1
                for book in books.values():
                    book.reset()
            elif stream == "depth" and mark == "disconnect":
                report.disconnects += 1
            elif mark == "trade_id_jump":
                report.symbol(message["symbol"]).trade_id_jumps += 1
            continue
        if stream == "snapshot":
            symbol = message["symbol"]
            book = books.setdefault(symbol, L2Book(symbol))
            r = report.symbol(symbol)
            r.snapshots += 1
            try:
                book.load_snapshot(message["snapshot"])
            except Gap:
                r.gaps += 1
            continue
        data = message.get("data", {})
        if stream == "trade":
            report.symbol(data["s"]).trades += 1
            continue
        if data.get("e") != "depthUpdate":
            continue
        symbol = data["s"]
        book = books.setdefault(symbol, L2Book(symbol))
        r = report.symbol(symbol)
        r.events += 1
        was_synced = book.synced
        try:
            book.on_event(data)
        except Gap:
            r.gaps += 1
            continue
        if was_synced:
            r.applied += 1
            if book.crossed():
                r.crossed += 1
    for symbol, book in books.items():
        r = report.symbol(symbol)
        r.best = book.best()
        r.update_id = book.update_id
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a recording of Binance books.")
    parser.add_argument("--root", nargs="+", default=["data/crypto"])
    args = parser.parse_args(argv)
    report = check([Path(r) for r in args.root])
    if report.first_ns is None:
        print("nothing recorded")
        return 1
    hours = (report.last_ns - report.first_ns) / 3.6e12 if report.last_ns else 0.0
    print(f"{hours:.2f} hours, {report.connects} connects, {report.disconnects} disconnects")
    bad = False
    for symbol, r in sorted(report.symbols.items()):
        share = r.applied / r.events if r.events else 0.0
        bid, ask = r.best
        print(
            f"{symbol}: {r.events} depth events, {share:.2%} applied to a synced book, "
            f"{r.snapshots} snapshots, {r.gaps} gaps, {r.crossed} crossed, "
            f"{r.trades} trades, {r.trade_id_jumps} trade id jumps; last {bid} / {ask}"
        )
        bad = bad or r.crossed > 0
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
