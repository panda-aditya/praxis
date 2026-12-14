"""Record filing text for the section-extraction tests.

For each ``CIK:ACCESSION`` this downloads the filing's main document, converts it to text
with ``praxis.text.fetch.html_to_text`` and writes
``tests/fixtures/text/<cik>_<form>_<accession>.txt.gz``. Re-run it when the HTML conversion
changes, then check the expected section starts and ends in tests/test_text.py against the
filings themselves.

Usage: python jobs/record_text_fixtures.py 320193:0000320193-26-000123 ...
"""

from __future__ import annotations

import argparse
import gzip
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.config import sec_user_agent  # noqa: E402
from praxis.ingest.sec_facts import SecData, cik10, http_fetch  # noqa: E402
from praxis.text.fetch import documents, html_to_text  # noqa: E402

OUT = REPO / "tests" / "fixtures" / "text"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("filings", nargs="+", help="CIK:ACCESSION")
    args = ap.parse_args()
    source = SecData(http_fetch(sec_user_agent()))
    OUT.mkdir(parents=True, exist_ok=True)
    for item in args.filings:
        cik, accn = item.split(":")
        doc = documents(source, cik10(cik), date(2000, 1, 1))[accn]
        text = html_to_text(source.text(doc.url))
        path = OUT / f"{int(cik)}_{doc.form}_{accn}.txt.gz"
        path.write_bytes(gzip.compress(text.encode("utf-8"), mtime=0))
        print(f"{path.name}: {len(text):,} characters")


if __name__ == "__main__":
    main()
