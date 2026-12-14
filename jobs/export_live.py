"""Write the live paper-trading record for the site: ``reports/live.json``.

Usage: python jobs/export_live.py [--journal journal/live.jsonl] [--out reports/live.json]
                                  [--no-broker]

Reads the journal and the paper account's daily equity, and the dated model changes in
``reports/model_changes.json``. Needs the Alpaca paper keys, except with ``--no-broker``,
which leaves the equity out (for a build that has no keys, such as a pull request's).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis import calendar  # noqa: E402
from praxis.config import alpaca_keys, load_dotenv  # noqa: E402
from praxis.live.broker import AlpacaPaperBroker  # noqa: E402
from praxis.live.journal import Journal  # noqa: E402
from praxis.live.record import first_session, live_record  # noqa: E402
from praxis.timeutil import utc_now  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--journal", type=Path, default=REPO / "journal" / "live.jsonl")
    ap.add_argument("--changes", type=Path, default=REPO / "reports" / "model_changes.json")
    ap.add_argument("--out", type=Path, default=REPO / "reports" / "live.json")
    ap.add_argument("--no-broker", action="store_true", help="leave the account's equity out")
    args = ap.parse_args()
    load_dotenv()
    events = Journal(args.journal).events()
    now = utc_now()
    through = calendar.session_on_or_before(now.astimezone(calendar.NEW_YORK).date())
    if calendar.session_close(through) > now:
        through = calendar.previous_session(through)
    start = first_session(events)
    equity = []
    if not args.no_broker:
        broker = AlpacaPaperBroker(alpaca_keys())
        equity = broker.daily_equity((start or now.date()) - timedelta(days=10), now.date())
    changes = []
    if args.changes.exists():
        changes = json.loads(args.changes.read_text(encoding="utf-8"))
    record = live_record(events, equity, changes, through=None if args.no_broker else through)
    args.out.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {args.out}: from {record['start']}, {len(record['equity'])} closes, "
          f"{len(record['sessions'])} sessions")  # fmt: skip


if __name__ == "__main__":
    main()
