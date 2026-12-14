from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from praxis import calendar
from praxis.ingest.sec_events import ReleaseStore, releases_from_submissions
from praxis.store.schema import connect


def page() -> dict[str, object]:
    return {
        "filings": {
            "recent": {
                "accessionNumber": ["a1", "a2", "a3", "a4", "a5"],
                "form": ["8-K", "8-K", "8-K/A", "10-Q", "8-K"],
                "filingDate": [
                    "2024-01-25",
                    "2024-02-01",
                    "2024-01-26",
                    "2024-01-26",
                    "2014-01-25",
                ],
                "items": ["2.02,9.01", "5.02", "2.02", "", "2.02"],
                "acceptanceDateTime": [
                    "2024-01-25T21:05:12.000Z",
                    "2024-02-01T12:00:00.000Z",
                    "2024-01-26T12:00:00.000Z",
                    "2024-01-26T12:00:00.000Z",
                    "",
                ],
            }
        }
    }


def test_only_original_results_8ks_since_the_start_are_kept() -> None:
    out = releases_from_submissions("0000000001", [page()], date(2015, 1, 1))
    assert [r.accn for r in out] == ["a1"]
    r = out[0]
    assert r.accepted_at == datetime(2024, 1, 25, 21, 5, 12, tzinfo=UTC)
    assert r.acceptance_source == "edgar"
    # accepted after the close on the 25th: usable from the close of the 26th
    assert r.available_at == calendar.session_close(date(2024, 1, 26))


def test_a_release_without_an_acceptance_time_uses_the_latest_possible_one() -> None:
    out = releases_from_submissions("0000000001", [page()], date(2010, 1, 1))
    old = next(r for r in out if r.accn == "a5")
    assert old.acceptance_source == "filed_date"
    assert old.available_at == calendar.session_close(date(2014, 1, 27))


def test_the_store_never_changes_a_stored_release(tmp_path: Path) -> None:
    store = ReleaseStore(connect(tmp_path / "s.sqlite"))
    releases = releases_from_submissions("0000000001", [page()], date(2015, 1, 1))
    now = datetime(2026, 12, 15, tzinfo=UTC)
    assert store.write(releases, now) == 1
    assert store.write(releases, now) == 0
    assert store.ciks() == {"0000000001"}
    assert [r.accn for r in store.all()] == ["a1"]
