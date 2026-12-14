"""Replay a LOBSTER message file and its orderbook file through Fulcrum, two ways.

Fulcrum's own one-shot replay (read in C++) and praxis.lob's message-at-a-time replay must
give the same hash: the second is what strategies run on, so any difference means the
stepping changed the replay. Prints both hashes and how much of the file agreed.

    uv run python jobs/replay_lobster.py MESSAGE_FILE ORDERBOOK_FILE [--expect HASH]
"""

from __future__ import annotations

import argparse
import sys
import time

from praxis._fulcrum import replay_fully_agreed, replay_lobster_files
from praxis.lob.engine import LobsterReplay


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("messages")
    parser.add_argument("orderbook")
    parser.add_argument("--expect", help="a pinned hash, in hex, both replays must give")
    args = parser.parse_args(argv)

    started = time.perf_counter()
    report = replay_lobster_files(args.messages, args.orderbook)
    one_shot = time.perf_counter() - started

    started = time.perf_counter()
    stepped = LobsterReplay(args.messages, args.orderbook)
    stepped.run()
    stepped_hash = stepped.finish()
    stepping = time.perf_counter() - started

    s = report.stats
    print(f"messages        {s.messages} ({report.levels} levels)")
    print(f"rows agreeing   {s.rows_agreed} / {s.rows_scored}")
    print(f"executions      {s.executions_agreed} agreed, {s.executions_wrong} wrong")
    print(f"fully agreed    {replay_fully_agreed(s)}")
    print(f"one-shot hash   {report.hash:016x}  ({one_shot:.1f}s)")
    print(f"stepped hash    {stepped_hash:016x}  ({stepping:.1f}s)")

    ok = stepped_hash == report.hash
    if args.expect is not None:
        ok = ok and report.hash == int(args.expect, 16)
    print("ok" if ok else "MISMATCH")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
