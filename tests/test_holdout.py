"""The holdout stays closed at every place a price can come in."""

from __future__ import annotations

import sqlite3
import urllib.request
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from praxis import calendar, chain, holdout
from praxis.config import AlpacaKeys
from praxis.evaluation.trials import Registry
from praxis.holdout import HoldoutError
from praxis.ingest.alpaca_bars import AlpacaData, http_fetch
from praxis.store.prices import Bar, CorporateAction, OpeningAuction, PriceStore
from praxis.store.schema import connect

LAST, FIRST = date(2023, 12, 29), date(2024, 1, 2)
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def bar(session: date) -> Bar:
    close = calendar.session_close(session)
    return Bar("SPY", session, 10.0, 11.0, 9.0, 10.0, 5.0, 10.0, 3, "test", close)


def dividend(ex: date) -> CorporateAction:
    known = calendar.session_open(ex)
    return CorporateAction("d", "SPY", "cash_dividend", ex, None, 1.0, None, None, "test", known)


def auction(session: date) -> OpeningAuction:
    opens = calendar.session_open(session)
    return OpeningAuction("SPY", session, 10.0, 5.0, "P", "test", opens)


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def urlopen(*_: object, **__: object) -> None:
        raise AssertionError("a request was sent")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


def test_the_boundary_is_the_new_york_date() -> None:
    holdout.check(LAST)
    holdout.check(date(2024, 1, 1))
    holdout.check(datetime(2024, 1, 2, 4, 59, tzinfo=UTC))  # 23:59 on 1 January in New York
    for closed in (FIRST, date(2026, 12, 23), datetime(2024, 1, 2, 5, 0, tzinfo=UTC)):
        with pytest.raises(HoldoutError):
            holdout.check(closed)
    with pytest.raises(ValueError, match="naive"):
        holdout.check(datetime(2023, 1, 1))


@pytest.mark.usefixtures("no_network")
@pytest.mark.parametrize(
    "params",
    [
        {},
        {"start": "2023-01-03"},
        {"end": "2023-12-29"},
        {"start": "2023-01-03", "end": "2024-01-02"},
        {"start": "2023-01-03", "end": "2024-01-02T05:00:00Z"},
        {"start": "2024-06-03", "end": "2023-12-29"},
        {"start": "2023-01-03", "end": "2023-12-29", "adjustment": "all"},
    ],
)
def test_a_request_reaching_the_holdout_is_never_sent(params: dict[str, str]) -> None:
    with pytest.raises(HoldoutError):
        http_fetch(AlpacaKeys("k", "s"))("/v2/stocks/bars", params)


@pytest.mark.usefixtures("no_network")
def test_the_downloader_cannot_ask_for_it_either() -> None:
    data = AlpacaData(http_fetch(AlpacaKeys("k", "s")))
    with pytest.raises(HoldoutError):
        data.daily_bars(["SPY"], LAST, FIRST)
    with pytest.raises(HoldoutError):
        data.opening_auctions(["SPY"], LAST, FIRST)
    with pytest.raises(HoldoutError):
        data.corporate_actions(["SPY"], LAST, FIRST)


def test_the_store_refuses_holdout_rows_and_questions() -> None:
    store = PriceStore(connect(":memory:"))
    with pytest.raises(HoldoutError):
        store.write_bars([bar(LAST), bar(FIRST)], NOW)
    assert store.sessions_with_bars("SPY") == set()  # nothing half written
    with pytest.raises(HoldoutError):
        store.write_auctions([auction(FIRST)], NOW)
    with pytest.raises(HoldoutError):
        store.write_actions([dividend(FIRST)], NOW)
    store.write_bars([bar(LAST)], NOW)
    assert len(store.bars("SPY", LAST, LAST, NOW)) == 1
    for ask in (
        lambda: store.bars("SPY", LAST, FIRST, NOW),
        lambda: store.opening_prices("SPY", LAST, FIRST),
        lambda: store.opening_times("SPY", LAST, FIRST),
        lambda: store.last_bar_on_or_before("SPY", FIRST, NOW),
        lambda: store.actions_on(FIRST, NOW),
    ):
        with pytest.raises(HoldoutError):
            ask()


def test_a_file_that_already_holds_later_prices_does_not_open(
    tmp_path: Path, own_registry: Path
) -> None:
    unlock = {"holdout_start": holdout.START.isoformat()}
    Registry(own_registry).record(holdout.UNLOCK, unlock, {})
    conn: sqlite3.Connection = connect(tmp_path / "old.sqlite")
    PriceStore(conn).write_bars([bar(FIRST)], NOW)
    own_registry.unlink()
    with pytest.raises(HoldoutError, match="bars"):
        PriceStore(conn)


def test_only_the_registered_unlock_opens_it(own_registry: Path) -> None:
    reg = Registry(own_registry)
    reg.record("T1a", {"holdout_start": "2024-01-02"}, {"sharpe": 1.0})
    reg.record(holdout.UNLOCK, {"holdout_start": "2025-01-02"}, {})
    assert not holdout.is_open()
    reg.record(holdout.UNLOCK, {"holdout_start": "2024-01-02"}, {})
    assert holdout.is_open()
    holdout.check(FIRST)
    edited = own_registry.read_text(encoding="utf-8").replace("T1a", "T1b")
    own_registry.write_text(edited, encoding="utf-8")
    with pytest.raises(chain.ChainError):
        holdout.is_open()
