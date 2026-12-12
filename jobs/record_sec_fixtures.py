"""Record trimmed EDGAR documents for the fundamentals tests.

For each CIK this writes ``tests/fixtures/sec/CIK##########.json.gz`` holding the periodic
filings from the submissions index, the companyfacts rows Praxis reads, and the SGML
headers of the annual reports, all from ``--since`` on. Re-run it when Praxis starts reading
a new tag, then check the expected values in the tests against the companies' 10-Ks.

Usage: python jobs/record_sec_fixtures.py 0000320193 0000789019 0001045810
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.config import sec_user_agent  # noqa: E402
from praxis.fundamentals import PERIODIC_FORMS, WANTED_TAGS  # noqa: E402
from praxis.ingest.sec_facts import (  # noqa: E402
    SecData,
    cik10,
    header_url,
    http_fetch,
    sic_filings,
)

FIXTURES = REPO / "tests" / "fixtures" / "sec"
HEADER_LINES = 20  # the acceptance time and the filer's SIC are near the top


def trim_facts(doc: dict[str, Any], since: str) -> dict[str, Any]:
    out: dict[str, Any] = {"cik": doc.get("cik"), "entityName": doc.get("entityName"), "facts": {}}
    for namespace, wanted in WANTED_TAGS.items():
        for tag, body in (doc.get("facts", {}).get(namespace) or {}).items():
            if tag not in wanted:
                continue
            units = {
                unit: kept
                for unit, rows in body.get("units", {}).items()
                if (
                    kept := [
                        r
                        for r in rows
                        if r.get("form") in PERIODIC_FORMS and r.get("filed", "") >= since
                    ]
                )
            }
            if units:
                out["facts"].setdefault(namespace, {})[tag] = {"units": units}
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("ciks", nargs="+")
    ap.add_argument("--since", type=date.fromisoformat, default=date(2019, 1, 1))
    args = ap.parse_args()
    fetch = http_fetch(sec_user_agent())
    sec = SecData(fetch)
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for raw in args.ciks:
        cik = cik10(raw)
        filings = sec.submissions(cik, args.since)
        submissions = {
            "cik": cik,
            "filings": {
                "recent": {
                    "accessionNumber": [f.accn for f in filings],
                    "filingDate": [f.filed.isoformat() for f in filings],
                    "reportDate": [
                        f.report_date.isoformat() if f.report_date else "" for f in filings
                    ],
                    "acceptanceDateTime": [
                        f.accepted_at.isoformat().replace("+00:00", ".000Z")
                        if f.acceptance_source == "edgar"
                        else ""
                        for f in filings
                    ],
                    "form": [f.form for f in filings],
                }
            },
        }
        headers = {}
        for f in sic_filings(filings):
            text = fetch(header_url(cik, f.accn)).decode("latin-1")
            headers[f.accn] = "\n".join(text.splitlines()[:HEADER_LINES])
        doc = {
            "submissions": submissions,
            "companyfacts": trim_facts(sec.company_facts(cik), args.since.isoformat()),
            "headers": headers,
        }
        path = FIXTURES / f"CIK{cik}.json.gz"
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump(doc, fh, separators=(",", ":"), sort_keys=True)
        size = path.stat().st_size
        print(f"{path.name}: {len(filings)} filings, {len(headers)} headers, {size:,} bytes")


if __name__ == "__main__":
    main()
