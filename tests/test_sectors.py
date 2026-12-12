from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from praxis import calendar
from praxis.sectors import FF12, OTHER, SECTORS, SectorHistory, sector_of_sic


@pytest.mark.parametrize(
    ("sic", "sector"),
    [
        (3571, "BusEq"),  # Apple: electronic computers
        (7372, "BusEq"),  # Microsoft: prepackaged software
        (3674, "BusEq"),  # NVIDIA: semiconductors
        (2834, "Hlth"),  # pharmaceutical preparations
        (6022, "Money"),  # state commercial banks
        (1311, "Enrgy"),  # crude petroleum and natural gas
        (4911, "Utils"),  # electric services
        (4813, "Telcm"),  # telephone communications
        (5331, "Shops"),  # variety stores
        (3711, "Durbl"),  # motor vehicles
        (2000, "NoDur"),  # food and kindred products
        (2821, "Chems"),  # plastics
        (3721, "Manuf"),  # aircraft
        (4512, OTHER),  # air transportation, scheduled
        (7011, OTHER),  # hotels
    ],
)
def test_sic_to_sector(sic: int, sector: str) -> None:
    assert sector_of_sic(sic) == sector


def test_ranges_do_not_overlap() -> None:
    owner: dict[int, str] = {}
    for code, _, ranges in FF12:
        for lo, hi in ranges:
            assert lo <= hi
            for sic in range(lo, hi + 1):
                assert sic not in owner, f"{sic} in {owner.get(sic)} and {code}"
                owner[sic] = code
    assert len(SECTORS) == 12


def test_a_company_changes_sector_when_the_filing_showing_it_is_available() -> None:
    first = calendar.session_close(date(2019, 3, 1))
    change = calendar.session_close(date(2022, 3, 1))
    history = SectorHistory([(change, 7372), (first, 3571), (change + timedelta(days=90), 7372)])
    tick = timedelta(seconds=1)
    assert history.sector(first - tick) is None
    assert history.sector(first) == "BusEq"
    assert history.sic(change - tick) == 3571
    assert history.sic(change) == 7372

    history = SectorHistory([(first, 2834), (change, 6022)])
    assert history.sector(change - tick) == "Hlth"
    assert history.sector(change) == "Money"


def test_naive_times_are_refused() -> None:
    history = SectorHistory([(datetime(2020, 1, 1, tzinfo=UTC), 3571)])
    with pytest.raises(ValueError, match="naive"):
        history.sector(datetime(2021, 1, 1))
