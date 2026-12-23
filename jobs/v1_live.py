"""Save version 1's live paper-trading record for the site: ``reports/v1_live.json``.

Usage: uv run python jobs/v1_live.py

The archived journal holds every order, but the account's equity at each close was only ever read
from the broker. This reads it once, from the start to the close-out on 22 December 2026, so the
page no longer depends on the account. It reads the paper account and sends nothing.
"""

from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.config import alpaca_keys, load_dotenv  # noqa: E402
from praxis.live.broker import AlpacaPaperBroker  # noqa: E402
from praxis.live.journal import Journal  # noqa: E402
from praxis.live.record import first_session, live_record  # noqa: E402

ARCHIVE = REPO / "archive" / "v1"
OUT = REPO / "reports" / "v1_live.json"
END = date(2026, 12, 22)


def main() -> None:
    load_dotenv()
    events = Journal(ARCHIVE / "journal" / "live.jsonl").events()
    start = first_session(events)
    if start is None:
        raise SystemExit("the archived journal has no orders")
    broker = AlpacaPaperBroker(alpaca_keys())
    # the broker leaves the end date out, so ask for one more day
    points = broker.daily_equity(start - timedelta(days=10), END + timedelta(days=1))
    equity = [p for p in points if p[0] <= END]
    changes = json.loads((ARCHIVE / "reports" / "model_changes.json").read_text(encoding="utf-8"))
    record = live_record(events, equity, changes, through=END)
    if record["missing_equity"]:
        raise SystemExit(f"no equity for {record['missing_equity']}")
    record["ended"] = END.isoformat()
    OUT.write_text(
        json.dumps(record, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"wrote {OUT.name}: {record['start']} to {END}, {len(record['equity'])} closes")


if __name__ == "__main__":
    main()
