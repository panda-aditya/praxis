from __future__ import annotations

import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "jobs"))

from check_leverage import plain, read_objective, switch_evidence

from praxis.funds import leverage


@pytest.mark.parametrize(
    ("text", "want"),
    [
        (
            "ProShares UltraPro QQQ (the Fund) seeks daily investment results, before fees and "
            "expenses, that correspond to three times (3x) the daily performance of the "
            "Nasdaq-100<sup>&reg;</sup> Index. The Fund does not seek the inverse.",
            (3, "Nasdaq-100"),
        ),
        (
            "The Fund seeks daily investment results, before fees and expenses, that correspond "
            "to the inverse (-1x) of the daily performance of the Index. The Fund "
            "tracks the S&amp;P 500&reg; Index (the &ldquo;Index&rdquo;).",
            (-1, "S&P 500"),
        ),
        (
            "The Fund seeks daily investment results, before fees and expenses, that correspond "
            "to two times the inverse (-2x) of the daily performance of the Index. "
            'Russell 2000 Index (the "Index")',
            (-2, "Russell 2000"),
        ),
        (
            "The Fund seeks daily investment results, before fees and expenses, of 300% of the "
            "inverse (or opposite) of the performance of the NYSE Semiconductor Index. It used to "
            "follow the PHLX Semiconductor Index. PHLX Semiconductor. PHLX Semiconductor.",
            (-3, "NYSE Semiconductor"),
        ),
        (
            "The Fund seeks daily investment results, before fees and expenses, of 300% of the "
            "daily performance of the Index. Nasdaq-100. Nasdaq-100.",
            (3, "not found"),
        ),
        ("Supplement: the Fund has a new portfolio manager.", None),
    ],
)
def test_objectives_are_read(text: str, want: tuple[int, str] | None) -> None:
    assert read_objective(plain(text)) == want


def test_a_change_needs_a_filing_that_states_its_date() -> None:
    entry = (
        "<entry><accession-number>a-1</accession-number><filing-date>2021-06-21</filing-date>"
        "<filing-href>https://www.sec.gov/Archives/edgar/data/1/2/a-1-index.htm</filing-href>"
        "<filing-type>497</filing-type></entry>"
    )

    def fetch(url: str) -> bytes:
        if "browse-edgar" in url:
            return f"<feed>{entry if 'type=497&' in url else ''}</feed>".encode()
        return b"On or about August 25, 2021, the index will change. New: ICE Semiconductor Index"

    terms = leverage.terms_on("SOXL", date(2021, 8, 25))
    assert switch_evidence(fetch, terms) == "a-1"
    # The same filing doesn't support a start five days earlier, or another index.
    assert switch_evidence(fetch, replace(terms, start=date(2021, 8, 20))) is None
    assert switch_evidence(fetch, replace(terms, index="PHLX Semiconductor")) is None
