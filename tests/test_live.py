"""The live job against an in-memory broker: diffing, risk, the journal, exactly-once
sending across crashes and retries, refusals, the order window, and next-day
reconciliation against a full position baseline."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from praxis import calendar, chain
from praxis.config import AlpacaKeys
from praxis.live.broker import (
    Account,
    AlpacaPaperBroker,
    Asset,
    BrokerError,
    BrokerOrder,
    DuplicateOrderError,
    NewOrder,
    OrderRefused,
    Position,
    parse_position,
)
from praxis.live.journal import Event, Journal, JournalError, client_order_id
from praxis.live.orders import (
    Planned,
    RunError,
    check_worst_case,
    intent_time_in_force,
    order_mismatch,
    plan,
    target_shares,
)
from praxis.live.record import live_record
from praxis.live.run_day import (
    LiveConfig,
    Outcome,
    Targets,
    accept,
    in_order_window,
    nothing_to_do,
    run,
    sessions_for,
)
from praxis.risk import Checked, OrderRequest

MONDAY = date(2026, 12, 14)
TUESDAY = date(2026, 12, 15)
WEDNESDAY = date(2026, 12, 16)
# 20:30 New York time on Monday, inside the window for Tuesday's opening auction.
MONDAY_EVENING = datetime(2026, 12, 15, 1, 30, tzinfo=UTC)
TUESDAY_EVENING = MONDAY_EVENING + timedelta(days=1)

CLOSES = {"AAA": "100.00", "BBB": "50.00", "CCC": "200.00", "DDD": "25.00"}
WEIGHTS = {"AAA": 0.02, "BBB": -0.02, "CCC": 0.01, "DDD": -0.01}


class FakeBroker:
    def __init__(self, equity: int = 100_000, positions: Mapping[str, int] | None = None):
        self.acct = Account(
            Decimal(equity), Decimal(equity), "ACTIVE", False, True, Decimal(2 * equity)
        )
        self.pos: dict[str, Decimal] = {s: Decimal(q) for s, q in (positions or {}).items()}
        self.book: dict[str, BrokerOrder] = {}
        self.submits = 0
        self.cancels: list[str] = []
        self.crash_after_accept: set[str] = set()
        self.refuse: set[str] = set()
        self.not_lendable: set[str] = set()
        self.cancel_fails: set[str] = set()
        self.on_submit: Callable[[NewOrder], None] | None = None

    def account(self) -> Account:
        return self.acct

    def positions(self) -> list[Position]:
        return [Position(s, q) for s, q in sorted(self.pos.items()) if q]

    def orders(self, *, after: datetime | None = None, status: str = "all") -> list[BrokerOrder]:
        orders = [o for o in self.book.values() if after is None or o.submitted_at >= after]  # type: ignore[operator]
        return [o for o in orders if o.is_open] if status == "open" else orders

    def order_by_client_id(self, client_order_id: str) -> BrokerOrder | None:
        return self.book.get(client_order_id)

    def asset(self, symbol: str) -> Asset | None:
        lendable = symbol not in self.not_lendable
        return Asset(symbol, True, lendable, lendable)

    def submit(self, order: NewOrder) -> BrokerOrder:
        self.submits += 1
        if self.on_submit:
            self.on_submit(order)
        if order.client_order_id in self.book:
            raise DuplicateOrderError("client_order_id must be unique")
        if order.client_order_id in self.refuse:
            raise OrderRefused("HTTP 403: insufficient buying power")
        placed = BrokerOrder(
            id=f"b{len(self.book) + 1}",
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            qty=Decimal(order.qty),
            filled_qty=Decimal(0),
            filled_avg_price=None,
            limit_price=order.limit_price,
            time_in_force=order.time_in_force,
            type="limit",
            status="accepted",
            submitted_at=MONDAY_EVENING,
        )
        self.book[order.client_order_id] = placed
        if order.client_order_id in self.crash_after_accept:
            self.crash_after_accept.discard(order.client_order_id)
            raise BrokerError("network error: connection reset after the order was accepted")
        return placed

    def cancel(self, order_id: str) -> None:
        for cid, o in self.book.items():
            if o.id == order_id and cid in self.cancel_fails:
                raise BrokerError("HTTP 500: cancel failed")
            if o.id == order_id:
                self.book[cid] = replace(o, status="canceled")
                self.cancels.append(cid)

    def auction(self, fills: Mapping[str, tuple[int, str]] | None = None) -> None:
        """The opening auction: each open order fills in full at the symbol's close (inside
        every limit here) unless ``fills`` says otherwise (shares filled, price)."""
        for cid, o in list(self.book.items()):
            if not o.is_open:
                continue
            qty, price = (fills or {}).get(cid, (int(o.qty), CLOSES[o.symbol]))
            status = "filled" if qty == o.qty else "expired"
            self.book[cid] = replace(
                o,
                filled_qty=Decimal(qty),
                filled_avg_price=Decimal(price) if qty else None,
                status=status,
            )
            signed = Decimal(qty) if o.side == "buy" else -Decimal(qty)
            self.pos[o.symbol] = self.pos.get(o.symbol, Decimal(0)) + signed
            self.acct = replace(self.acct, cash=self.acct.cash - signed * Decimal(price))


class FakeSource:
    def __init__(
        self, weights: Mapping[str, float], closes: Mapping[str, str], rebalance: bool = True
    ):
        self.weights = dict(weights)
        self.closes = {s: Decimal(p) for s, p in closes.items()}
        self.rebalance = rebalance
        self.calls = 0
        self.first_builds: list[bool] = []

    def targets(
        self,
        decision_session: date,
        positions: Mapping[str, Decimal],
        cash: Decimal,
        first_build: bool = False,
    ) -> Targets:
        self.calls += 1
        self.first_builds.append(first_build)
        equity = cash + sum((q * self.closes[s] for s, q in positions.items()), Decimal(0))
        return Targets(self.weights, self.closes, equity, self.rebalance or first_build)


def established(journal: Journal, shares: Mapping[str, int]) -> None:
    """A journal that already built the book: earlier targets whose batch was recorded,
    so a run against an account with holdings is not mistaken for a first build."""
    at = datetime(2026, 12, 12, 1, 30, tzinfo=UTC)
    journal.append("targets", at, run_id="20261211-00000000", reason="rebalance",
                   decision_session="2026-12-10", shares=dict(shares))  # fmt: skip
    journal.append("intents_recorded", at, run_id="20261211-00000000",
                   trade_session="2026-12-11", count=0, approved=0)  # fmt: skip


def ticking(start: datetime) -> Callable[[], datetime]:
    times: Iterator[datetime] = (start + timedelta(seconds=i) for i in range(10**6))
    return lambda: next(times)


def go(
    broker: FakeBroker,
    journal: Journal,
    source: FakeSource,
    at: datetime = MONDAY_EVENING,
    **kw: object,
) -> Outcome:
    return run(
        broker=broker,
        journal=journal,
        source=source,
        no_trade=kw.pop("no_trade", lambda d, s: {}),  # type: ignore[arg-type]
        persist=kw.pop("persist", lambda: None),  # type: ignore[arg-type]
        clock=ticking(at),
        log=lambda s: None,
        **kw,  # type: ignore[arg-type]
    )


@pytest.fixture
def journal(tmp_path: Path) -> Journal:
    return Journal(tmp_path / "journal" / "live.jsonl")


def kinds(journal: Journal) -> list[str]:
    return [e.kind for e in journal.events()]


# --- sizing and diffing -----------------------------------------------------------------


def test_targets_are_whole_shares_rounded_towards_zero() -> None:
    closes = {s: Decimal(p) for s, p in CLOSES.items()}
    assert target_shares({"AAA": 0.0199, "BBB": -0.0199, "CCC": 0.0}, Decimal(100_000), closes) == {
        "AAA": 19,
        "BBB": -39,
    }
    with pytest.raises(RunError, match="no close"):
        target_shares({"ZZZ": 0.01}, Decimal(100_000), closes)


def test_the_plan_moves_each_position_towards_its_target() -> None:
    closes = {s: Decimal(p) for s, p in CLOSES.items()}
    positions = [
        Position("AAA", Decimal(10)),  # target 20: buy 10
        Position("BBB", Decimal(15)),  # target -40: crosses zero, so only sell 15
        Position("CCC", Decimal("2.5")),  # fractional: skipped
        Position("EEE", Decimal(5)),  # no longer wanted, but no close: skipped
    ]
    orders, skips = plan(
        {"AAA": 20, "BBB": -40, "CCC": 5, "DDD": -100}, positions, closes, {"DDD": "split"}
    )
    assert [(o.symbol, o.side, o.qty) for o in orders] == [("AAA", "buy", 10), ("BBB", "sell", 15)]
    assert {s.symbol: s.reason for s in skips} == {
        "BBB": "crosses zero: closing 15 now, -40 next",
        "CCC": "position 2.5 is not whole shares",
        "DDD": "split",
        "EEE": "no close on the decision session",
    }


# --- the session and the order window ---------------------------------------------------


def test_sessions_and_the_opening_auction_window() -> None:
    assert sessions_for(MONDAY_EVENING) == (MONDAY, TUESDAY)
    # Before Monday's close the last closed session is Friday.
    assert sessions_for(datetime(2026, 12, 14, 18, 0, tzinfo=UTC)) == (date(2026, 12, 11), MONDAY)
    # Friday evening trades Monday's open.
    friday_evening = datetime(2026, 12, 12, 1, 30, tzinfo=UTC)
    assert sessions_for(friday_evening) == (date(2026, 12, 11), MONDAY)
    assert in_order_window(friday_evening + timedelta(days=2), date(2026, 12, 11), MONDAY)
    # Christmas Eve closes early and Christmas is a holiday: the next open is the 28th.
    assert sessions_for(datetime(2026, 12, 25, 1, 0, tzinfo=UTC)) == (
        date(2026, 12, 24),
        date(2026, 12, 28),
    )
    assert in_order_window(MONDAY_EVENING, MONDAY, TUESDAY)
    six_pm = datetime(2026, 12, 14, 23, 0, tzinfo=UTC)  # 18:00 New York
    assert not in_order_window(six_pm, MONDAY, TUESDAY)
    # No sends in the last minute before 09:28.
    assert in_order_window(datetime(2026, 12, 15, 14, 26, 59, tzinfo=UTC), MONDAY, TUESDAY)
    assert not in_order_window(datetime(2026, 12, 15, 14, 27, tzinfo=UTC), MONDAY, TUESDAY)


def test_a_real_run_outside_the_window_is_refused(journal: Journal) -> None:
    with pytest.raises(RunError, match="outside the order window"):
        go(
            FakeBroker(),
            journal,
            FakeSource(WEIGHTS, CLOSES),
            at=datetime(2026, 12, 14, 23, 0, tzinfo=UTC),
        )
    assert not journal.path.exists()


def test_no_order_is_sent_once_the_window_has_closed(journal: Journal) -> None:
    broker = FakeBroker()
    # Starts 5 seconds before the last send time; the clock moves a second per reading.
    with pytest.raises(RunError, match="window closed"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES),
           at=datetime(2026, 12, 15, 14, 26, 55, tzinfo=UTC))  # fmt: skip
    assert broker.submits < 4
    assert len(journal.intents(TUESDAY)) == 4


# --- a run --------------------------------------------------------------------------------


def test_a_dry_run_checks_risk_but_writes_and_sends_nothing(journal: Journal) -> None:
    broker = FakeBroker()
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), dry_run=True)
    assert [(p.symbol, p.side, p.qty) for p in out.planned] == [
        ("AAA", "buy", 20),
        ("BBB", "sell", 40),
        ("CCC", "buy", 5),
        ("DDD", "sell", 40),
    ]
    assert all(c.approved for c in out.checked)
    assert out.checked[0].limit_price == Decimal("105.00")
    assert broker.submits == 0
    assert not journal.path.exists()


def test_the_batch_is_journalled_and_saved_before_anything_is_sent(journal: Journal) -> None:
    broker = FakeBroker()
    saved: list[int] = []

    def persist() -> None:
        assert broker.submits == 0
        saved.append(len(journal.intents(TUESDAY)))

    def journalled_first(order: NewOrder) -> None:
        assert saved == [4]
        assert order.client_order_id in {i["client_order_id"] for i in journal.intents(TUESDAY)}

    broker.on_submit = journalled_first
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), persist=persist)
    assert out.sent == 4
    sent = broker.book[client_order_id(TUESDAY, "BBB", "sell")]
    assert (sent.qty, sent.limit_price) == (Decimal(40), Decimal("47.50"))
    assert sent.time_in_force == "day"
    assert kinds(journal) == (
        ["run_started", "positions", "targets"]
        + ["intent"] * 4
        + ["intents_recorded"]
        + ["submitted"] * 4
        + ["run_finished"]
    )


def test_a_failure_to_save_the_journal_sends_nothing(journal: Journal) -> None:
    broker = FakeBroker()

    def persist() -> None:
        raise RunError("saving the journal failed")

    with pytest.raises(RunError, match="saving the journal failed"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), persist=persist)
    assert broker.submits == 0


def test_risk_rejections_are_journalled_and_not_sent(journal: Journal) -> None:
    broker = FakeBroker()
    # 5% of equity in one name breaks the 4% order-notional and 3% position limits.
    out = go(broker, journal, FakeSource({"AAA": 0.05, "BBB": -0.02}, CLOSES))
    assert [c.reason for c in out.checked] == ["OrderNotional", None]
    assert list(broker.book) == [client_order_id(TUESDAY, "BBB", "sell")]
    rejected = [i for i in journal.intents(TUESDAY) if not i["risk"]["approved"]]
    assert [(i["symbol"], i["risk"]["reason"]) for i in rejected] == [("AAA", "OrderNotional")]


def test_the_kill_switch_stops_every_order(journal: Journal) -> None:
    broker = FakeBroker()
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), kill_switch=True)
    assert {c.reason for c in out.checked} == {"KillSwitch"}
    assert broker.submits == 0


def test_an_order_in_a_status_this_code_does_not_know_stops_the_run(journal: Journal) -> None:
    from dataclasses import replace as dc_replace

    class OpenListing(FakeBroker):
        # The broker's own open list, whatever the statuses in it.
        def orders(
            self, *, after: datetime | None = None, status: str = "all"
        ) -> list[BrokerOrder]:
            if status == "open":
                return [o for o in self.book.values() if o.status != "filled"]
            return super().orders(after=after, status=status)

    broker = OpenListing()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    for cid, o in list(broker.book.items()):
        broker.book[cid] = dc_replace(o, status="suspended")
    with pytest.raises(RunError, match="still open"):
        go(broker, Journal(journal.path.with_name("other.jsonl")), FakeSource(WEIGHTS, CLOSES),
           at=TUESDAY_EVENING)  # fmt: skip


def test_open_orders_stop_the_run(journal: Journal) -> None:
    broker = FakeBroker()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    # Tuesday's orders never reached an auction: a later run must not trade over them.
    with pytest.raises(RunError, match="still open"):
        go(broker, Journal(journal.path.with_name("other.jsonl")), FakeSource(WEIGHTS, CLOSES),
           at=TUESDAY_EVENING)  # fmt: skip


def test_too_much_gross_exposure_stops_the_run(journal: Journal) -> None:
    weights = {s: 0.3 for s in CLOSES}
    with pytest.raises(RunError, match="gross"):
        go(FakeBroker(), journal, FakeSource(weights, CLOSES))
    assert kinds(journal) == ["run_started", "positions", "run_failed"]


def test_the_worst_case_book_after_the_open_is_checked(journal: Journal) -> None:
    # A fully invested book swapped for a different one: if the buys fill and the sells
    # miss their limits, the account would be twice as large as it should be.
    closes = {**CLOSES, "EEE": "10.00"}
    broker = FakeBroker(positions={"EEE": 9_000})  # $90,000 long
    broker.acct = replace(broker.acct, cash=Decimal(10_000))
    established(journal, {"EEE": 9_000})
    loose = LiveConfig(max_order_fraction=1.0, max_position_fraction=1.0, max_order_shares=10**6)
    source = FakeSource({"AAA": 0.45, "CCC": 0.45}, closes)
    with pytest.raises(RunError, match="worst-case gross"):
        go(broker, journal, source, config=loose)
    assert broker.submits == 0


def test_orders_must_fit_the_buying_power(journal: Journal) -> None:
    broker = FakeBroker()
    broker.acct = replace(broker.acct, buying_power=Decimal(1_000))
    with pytest.raises(RunError, match="buying power"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    assert broker.submits == 0


def test_shorts_the_broker_will_not_lend_are_skipped(journal: Journal) -> None:
    broker = FakeBroker()
    broker.not_lendable.add("BBB")
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    assert [p.symbol for p in out.planned] == ["AAA", "CCC", "DDD"]
    skipped = {e["symbol"]: e["reason"] for e in journal.events() if e.kind == "skipped"}
    assert skipped == {"BBB": "not shortable (or hard to borrow) at the broker"}

    no_shorts = FakeBroker()
    no_shorts.acct = replace(no_shorts.acct, shorting_enabled=False)
    no_shorts.not_lendable.add("BBB")
    with pytest.raises(RunError, match="cannot sell short"):
        go(no_shorts, Journal(journal.path.with_name("other.jsonl")), FakeSource(WEIGHTS, CLOSES))


def test_between_rebalances_the_last_targets_are_completed(journal: Journal) -> None:
    broker = FakeBroker()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    aaa = client_order_id(TUESDAY, "AAA", "buy")
    broker.auction({aaa: (12, "100.00")})  # AAA fills 12 of 20
    hold = FakeSource({"ZZZ": 0.5}, CLOSES, rebalance=False)
    out = go(broker, journal, hold, at=TUESDAY_EVENING)
    assert [(p.symbol, p.qty) for p in out.planned] == [("AAA", 8)]

    # A week later the old targets have lapsed: nothing is planned.
    broker.auction()
    out = go(broker, journal, hold, at=TUESDAY_EVENING + timedelta(days=7))
    assert out.planned == []


def test_the_first_run_builds_the_book_between_rebalances(journal: Journal) -> None:
    broker = FakeBroker()
    off_schedule = FakeSource(WEIGHTS, CLOSES, rebalance=False)
    out = go(broker, journal, off_schedule)
    assert off_schedule.first_builds == [True]
    assert out.planned  # built now, not at the next month end
    built = journal.latest_targets()
    assert built is not None
    assert built["reason"] == "first_build"
    assert built["decision_session"] == MONDAY.isoformat()

    # Later runs follow the schedule: off it, they work towards the built targets.
    broker.auction({client_order_id(TUESDAY, "AAA", "buy"): (12, "100.00")})
    out = go(broker, journal, off_schedule, at=TUESDAY_EVENING)
    assert off_schedule.first_builds == [True, False]
    assert ("AAA", 8) in [(p.symbol, p.qty) for p in out.planned]


def test_no_first_build_on_an_account_with_holdings(journal: Journal) -> None:
    broker = FakeBroker()
    broker.pos["AAA"] = Decimal(5)  # holdings this journal knows nothing about
    with pytest.raises(RunError, match="has no targets"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES, rebalance=False))
    assert broker.book == {}


def test_targets_of_a_run_that_failed_before_its_batch_do_not_count(journal: Journal) -> None:
    def broken(trade: date, symbols: list[str]) -> Mapping[str, str]:
        raise RuntimeError("split check unavailable")

    with pytest.raises(RuntimeError, match="split check"):
        go(FakeBroker(), journal, FakeSource(WEIGHTS, CLOSES, rebalance=False), no_trade=broken)
    assert [e.kind for e in journal.events() if e.kind == "targets"] == ["targets"]
    assert journal.latest_targets() is None  # so the next run still builds the book


def test_an_empty_batch_makes_the_next_run_a_retry(journal: Journal) -> None:
    broker = FakeBroker()
    go(broker, journal, FakeSource({}, CLOSES))  # nothing to trade: an empty batch
    assert journal.batch_recorded(TUESDAY)
    out = go(broker, journal, FakeSource({}, CLOSES), at=MONDAY_EVENING + timedelta(minutes=5))
    assert out.retry
    markers = [e for e in journal.events() if e.kind == "intents_recorded"]
    assert len(markers) == 1


def test_a_dry_run_previews_the_first_build_without_recording_it(journal: Journal) -> None:
    out = go(FakeBroker(), journal, FakeSource(WEIGHTS, CLOSES, rebalance=False), dry_run=True)
    assert out.planned
    assert journal.latest_targets() is None


def test_a_second_runner_is_refused(journal: Journal) -> None:
    lock = journal.path.with_name(journal.path.name + ".run")
    with chain.locked(lock), pytest.raises(RunError, match="held by another writer"):
        go(FakeBroker(), journal, FakeSource(WEIGHTS, CLOSES))


# --- exactly once -----------------------------------------------------------------------


def test_a_crash_after_the_broker_accepts_leaves_exactly_one_order(journal: Journal) -> None:
    broker = FakeBroker()
    crash = client_order_id(TUESDAY, "BBB", "sell")
    broker.crash_after_accept.add(crash)
    with pytest.raises(RunError, match="connection reset"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    # AAA was sent, BBB reached the broker but the reply was lost, CCC and DDD were not sent.
    assert set(broker.book) == {client_order_id(TUESDAY, "AAA", "buy"), crash}

    source = FakeSource({"ZZZ": 0.5}, CLOSES)  # a retry must not recompute targets
    out = go(broker, journal, source, at=MONDAY_EVENING + timedelta(minutes=10))
    assert out.retry
    assert source.calls == 0
    assert out.sent == 2  # CCC and DDD
    assert len(broker.book) == 4  # one broker order per intent, BBB not sent twice
    assert broker.submits == 4
    # The retry completed the failed run, so the next day is not blocked.
    assert journal.unresolved_failure() is None


def test_a_retry_checks_risk_again(journal: Journal) -> None:
    broker = FakeBroker()
    broker.crash_after_accept.add(client_order_id(TUESDAY, "BBB", "sell"))
    with pytest.raises(RunError):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), kill_switch=True,
             at=MONDAY_EVENING + timedelta(minutes=10))  # fmt: skip
    assert out.sent == 0
    assert len(broker.book) == 2
    reasons = [e["reason"] for e in journal.events() if e.kind == "skipped"]
    assert reasons == ["on retry: risk KillSwitch"] * 2
    # The orders not sent on the retry are explained the next day.
    broker.auction()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING)
    assert TUESDAY.isoformat() in journal.reconciled_sessions()


def test_a_retry_stops_on_any_mismatched_order_before_sending(journal: Journal) -> None:
    broker = FakeBroker()
    ccc = client_order_id(TUESDAY, "CCC", "buy")
    broker.crash_after_accept.add(client_order_id(TUESDAY, "AAA", "buy"))
    with pytest.raises(RunError):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    # Someone placed CCC by hand at a different limit.
    aaa = broker.book[client_order_id(TUESDAY, "AAA", "buy")]
    broker.book[ccc] = replace(aaa, id="hand", client_order_id=ccc, symbol="CCC", qty=Decimal(5))
    with pytest.raises(RunError, match="is not the journalled intent"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=MONDAY_EVENING + timedelta(minutes=10))
    assert broker.submits == 1  # BBB and DDD were not sent


def test_a_batch_interrupted_while_journalling_sends_nothing(
    journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker()
    real = Journal.append
    written = {"intent": 0}

    def flaky(self: Journal, kind: str, now: datetime | None = None, **data: object) -> object:
        if kind == "intent":
            written["intent"] += 1
            if written["intent"] == 2:
                raise OSError("disk full")
        return real(self, kind, now, **data)

    monkeypatch.setattr(Journal, "append", flaky)
    with pytest.raises(OSError, match="disk full"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    monkeypatch.setattr(Journal, "append", real)
    assert broker.submits == 0
    assert journal.intents(TUESDAY) == []  # the incomplete batch is void
    failed = journal.unresolved_failure()
    assert failed is not None
    # Not a retry: it needs a person, then plans afresh.
    with pytest.raises(RunError, match="did not finish"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=MONDAY_EVENING + timedelta(minutes=5))
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), acknowledge=failed["run_id"],
             at=MONDAY_EVENING + timedelta(minutes=6))  # fmt: skip
    assert out.sent == 4
    assert len(journal.intents(TUESDAY)) == 4


def test_a_duplicate_refusal_is_treated_as_already_sent(journal: Journal) -> None:
    broker = FakeBroker()
    real_lookup = broker.order_by_client_id
    misses = {client_order_id(TUESDAY, "AAA", "buy")}

    def racing_lookup(cid: str) -> BrokerOrder | None:
        # Another sender placed AAA between our lookup and our send.
        if cid in misses:
            misses.discard(cid)
            broker.book[cid] = replace(next(iter(_one_order(cid).values())))
            return None
        return real_lookup(cid)

    broker.order_by_client_id = racing_lookup  # type: ignore[method-assign, assignment]
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    assert out.sent == 3
    assert len(broker.book) == 4


def _one_order(cid: str) -> dict[str, BrokerOrder]:
    other = FakeBroker()
    other.submit(NewOrder(cid, "AAA", "buy", 20, Decimal("105.00"), "day"))
    return other.book


def test_a_refusal_cancels_what_was_accepted(journal: Journal) -> None:
    broker = FakeBroker()
    broker.refuse.add(client_order_id(TUESDAY, "CCC", "buy"))
    with pytest.raises(RunError, match="session's orders were cancelled"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    assert sorted(broker.cancels) == sorted(
        [client_order_id(TUESDAY, "AAA", "buy"), client_order_id(TUESDAY, "BBB", "sell")]
    )
    assert not [o for o in broker.book.values() if o.is_open]
    failed = journal.unresolved_failure()
    assert failed is not None
    # A cancelled session is not retried on its own; once acknowledged, nothing is sent.
    with pytest.raises(RunError, match="did not finish"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=MONDAY_EVENING + timedelta(minutes=5))
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), acknowledge=failed["run_id"],
             at=MONDAY_EVENING + timedelta(minutes=6))  # fmt: skip
    assert (out.retry, out.sent) == (True, 0)
    # The next day reconciles the cancelled orders cleanly.
    go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING)
    assert TUESDAY.isoformat() in journal.reconciled_sessions()


def test_a_failed_run_blocks_the_next_day_until_acknowledged(journal: Journal) -> None:
    broker = FakeBroker()
    broker.acct = replace(broker.acct, trading_blocked=True)
    with pytest.raises(RunError, match="trading blocked"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    failed = journal.unresolved_failure()
    assert failed is not None
    broker.acct = replace(broker.acct, trading_blocked=False)
    with pytest.raises(RunError, match="did not finish"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING)
    with pytest.raises(RunError, match="not a run id"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING,
           acknowledge="$(rm -rf /)")  # fmt: skip
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING,
             acknowledge=failed["run_id"])  # fmt: skip
    assert out.sent == 4
    assert journal.unresolved_failure() is None


# --- reconciliation ---------------------------------------------------------------------


def test_partial_fills_are_reconciled_the_next_day(journal: Journal) -> None:
    broker = FakeBroker()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    aaa = client_order_id(TUESDAY, "AAA", "buy")
    ddd = client_order_id(TUESDAY, "DDD", "sell")
    broker.auction({aaa: (12, "100.00"), ddd: (0, "0")})  # AAA fills 12 of 20, DDD not at all
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING)
    assert out.trade_session == WEDNESDAY
    rec = {e["client_order_id"]: e for e in journal.events() if e.kind == "reconciled"}
    assert (rec[aaa]["status"], rec[aaa]["filled_qty"]) == ("expired", "12")
    assert rec[aaa]["filled_avg_price"] == "100.00"
    assert rec[ddd]["filled_qty"] == "0"
    summary = [e for e in journal.events() if e.kind == "reconcile_summary"]
    assert [s["unexplained"] for s in summary] == [[]]
    # Wednesday's orders top up what did not fill.
    assert {(p.symbol, p.qty) for p in out.planned} == {("AAA", 8), ("DDD", 40)}


def test_an_unexplained_position_stops_the_run(journal: Journal) -> None:
    broker = FakeBroker()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    broker.auction()
    broker.pos["CCC"] += 1  # a fill the journal cannot explain
    with pytest.raises(RunError, match="CCC: position 6, expected 5"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING)
    assert broker.submits == 4  # nothing new was sent
    assert journal.unresolved_failure() is not None


def test_a_position_in_a_symbol_never_traded_is_unexplained(journal: Journal) -> None:
    broker = FakeBroker(positions={"EEE": 10})
    established(journal, {"EEE": 10})
    closes = {**CLOSES, "EEE": "10.00"}
    go(broker, journal, FakeSource(WEIGHTS | {"EEE": 0.001}, closes))
    broker.auction()
    broker.pos["EEE"] = Decimal(40)  # a 4-for-1 split the broker applied
    with pytest.raises(RunError, match=r"EEE: position 40, expected 10 \(a split"):
        go(broker, journal, FakeSource(WEIGHTS | {"EEE": 0.001}, closes), at=TUESDAY_EVENING)


def test_a_failed_reconciliation_stays_open_until_accepted(journal: Journal) -> None:
    broker = FakeBroker()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    broker.auction()
    del broker.book[client_order_id(TUESDAY, "CCC", "buy")]
    broker.pos["CCC"] -= 5
    with pytest.raises(RunError, match="broker has no such order"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING)
    failed = journal.unresolved_failure()
    assert failed is not None
    # Acknowledging the failed run does not clear Tuesday's differences.
    with pytest.raises(RunError, match="broker has no such order"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING,
           acknowledge=failed["run_id"])  # fmt: skip
    assert TUESDAY.isoformat() not in journal.reconciled_sessions()
    with pytest.raises(RunError, match="say what explains"):
        accept(journal, TUESDAY, " ")
    accept(journal, TUESDAY, "CCC order cancelled by hand at the broker")
    failed = journal.unresolved_failure()
    assert failed is not None
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING,
             acknowledge=failed["run_id"])  # fmt: skip
    assert out.trade_session == WEDNESDAY


def test_a_fill_outside_its_limit_is_unexplained(journal: Journal) -> None:
    broker = FakeBroker()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    broker.auction({client_order_id(TUESDAY, "AAA", "buy"): (20, "106.00")})
    with pytest.raises(RunError, match=r"outside its limit 105\.00"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING)


# --- the journal and the broker ---------------------------------------------------------


def test_the_journal_refuses_an_edited_past(journal: Journal) -> None:
    go(FakeBroker(), journal, FakeSource(WEIGHTS, CLOSES))
    lines = journal.path.read_text().splitlines()
    i = next(n for n, line in enumerate(lines) if '"qty":20' in line)
    lines[i] = lines[i].replace('"qty":20', '"qty":21')
    journal.path.write_text("\n".join(lines) + "\n")
    with pytest.raises(JournalError, match="edited"):
        journal.events()


def test_only_the_paper_account_can_be_reached() -> None:
    keys = AlpacaKeys("k", "s")
    AlpacaPaperBroker(keys)
    with pytest.raises(BrokerError, match="only the paper account"):
        AlpacaPaperBroker(keys, base_url="https://api.alpaca.markets")


def test_short_positions_are_negative() -> None:
    assert parse_position({"symbol": "X", "qty": "-7", "side": "short"}).qty == -7
    assert parse_position({"symbol": "X", "qty": "7", "side": "short"}).qty == -7
    assert parse_position({"symbol": "X", "qty": "7", "side": "long"}).qty == 7


def test_config_turns_fractions_into_dollar_limits() -> None:
    limits = LiveConfig().limits(Decimal("100000"))
    assert limits.max_order_notional == Decimal("4000.00")
    assert limits.max_position_value == Decimal("3000.00")


# --- review 6 (the live order path before the first paper session) ----------------------


def crashed_batch(journal: Journal) -> FakeBroker:
    """AAA sent, BBB accepted but its reply lost, CCC and DDD not sent."""
    broker = FakeBroker()
    broker.crash_after_accept.add(client_order_id(TUESDAY, "BBB", "sell"))
    with pytest.raises(RunError, match="connection reset"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    return broker


RETRY_AT = MONDAY_EVENING + timedelta(minutes=10)


def test_the_order_window_excludes_weekend_daytime() -> None:
    friday, monday = date(2026, 12, 11), MONDAY
    ny = calendar.NEW_YORK
    assert in_order_window(datetime(2026, 12, 11, 20, 0, tzinfo=ny), friday, monday)
    assert not in_order_window(datetime(2026, 12, 13, 13, 0, tzinfo=ny), friday, monday)
    assert in_order_window(datetime(2026, 12, 13, 19, 30, tzinfo=ny), friday, monday)
    assert in_order_window(datetime(2026, 12, 14, 9, 26, tzinfo=ny), friday, monday)
    assert not in_order_window(datetime(2026, 12, 14, 9, 27, tzinfo=ny), friday, monday)


def test_a_retry_stops_when_positions_changed(journal: Journal) -> None:
    broker = crashed_batch(journal)
    broker.pos["ZZZ"] = Decimal(5)  # a fill nobody planned
    with pytest.raises(RunError, match="positions changed"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=RETRY_AT)
    assert broker.submits == 2


def test_a_retry_stops_on_an_open_order_outside_the_batch(journal: Journal) -> None:
    broker = crashed_batch(journal)
    aaa = broker.book[client_order_id(TUESDAY, "AAA", "buy")]
    broker.book["manual-1"] = replace(aaa, id="m1", client_order_id="manual-1", symbol="EEE")
    with pytest.raises(RunError, match="outside the batch"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=RETRY_AT)
    assert broker.submits == 2


def test_a_retry_stops_when_an_order_of_the_batch_already_ended(journal: Journal) -> None:
    # A run that died while cancelling left no record of it, but the broker shows it.
    broker = crashed_batch(journal)
    aaa = client_order_id(TUESDAY, "AAA", "buy")
    broker.book[aaa] = replace(broker.book[aaa], status="canceled")
    with pytest.raises(RunError, match="already ended at the broker"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=RETRY_AT)
    assert broker.submits == 2


def test_a_cancellation_is_journalled_before_the_first_cancel(journal: Journal) -> None:
    broker = FakeBroker()
    broker.refuse.add(client_order_id(TUESDAY, "CCC", "buy"))
    seen: list[bool] = []
    real_cancel = broker.cancel

    def cancel(order_id: str) -> None:
        seen.append(journal.batch_cancelled(TUESDAY))
        real_cancel(order_id)

    broker.cancel = cancel  # type: ignore[method-assign]
    with pytest.raises(RunError, match="cancelled"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    assert seen == [True, True]


def test_a_retry_checks_the_buying_power_left(journal: Journal) -> None:
    broker = crashed_batch(journal)
    broker.acct = replace(broker.acct, buying_power=Decimal(100))
    with pytest.raises(RunError, match="buying power"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=RETRY_AT)
    assert broker.submits == 2


def test_a_dry_retry_runs_the_same_checks_and_sends_nothing(journal: Journal) -> None:
    broker = crashed_batch(journal)
    before = len(journal.events())
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=RETRY_AT, dry_run=True)
    assert (out.retry, out.sent, broker.submits) == (True, 0, 2)
    assert len(journal.events()) == before
    broker.pos["ZZZ"] = Decimal(5)
    with pytest.raises(RunError, match="positions changed"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=RETRY_AT, dry_run=True)


def test_opening_shorts_need_an_account_that_can_short(journal: Journal) -> None:
    broker = FakeBroker()  # every stock lendable
    broker.acct = replace(broker.acct, shorting_enabled=False)
    with pytest.raises(RunError, match="cannot sell short"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    assert broker.submits == 0


def test_a_loss_over_the_limit_since_the_last_close_stops_trading(journal: Journal) -> None:
    broker = FakeBroker()
    broker.acct = replace(broker.acct, equity=Decimal(94_000), last_equity=Decimal(100_000))
    with pytest.raises(RunError, match="lost"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    assert broker.submits == 0
    failed = journal.unresolved_failure()
    assert failed is not None
    broker.acct = replace(broker.acct, equity=Decimal(96_000))
    out = go(
        broker, journal, FakeSource(WEIGHTS, CLOSES), at=RETRY_AT, acknowledge=failed["run_id"]
    )
    assert out.planned


def test_an_order_the_broker_rejected_is_unexplained(journal: Journal) -> None:
    broker = FakeBroker()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    ccc = client_order_id(TUESDAY, "CCC", "buy")
    broker.book[ccc] = replace(broker.book[ccc], status="rejected")
    broker.auction()
    with pytest.raises(RunError, match="rejected at the broker"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING)


def test_carried_targets_hold_a_symbol_after_a_split(journal: Journal) -> None:
    broker = FakeBroker()
    split: dict[date, dict[str, str]] = {}
    no_trade = lambda d, symbols: {s: r for s, r in split.get(d, {}).items() if s in symbols}  # noqa: E731
    go(broker, journal, FakeSource(WEIGHTS, CLOSES), no_trade=no_trade)
    broker.auction({client_order_id(TUESDAY, "AAA", "buy"): (12, "100.00")})
    broker.pos["AAA"] = Decimal(24)  # the broker applied a 2-for-1 split to the 12 held
    split[TUESDAY] = {"AAA": "2-for-1 split"}
    hold = FakeSource({"ZZZ": 0.5}, CLOSES, rebalance=False)
    with pytest.raises(RunError, match="AAA: position 24, expected 12"):
        go(broker, journal, hold, at=TUESDAY_EVENING, no_trade=no_trade)
    accept(journal, TUESDAY, "AAA split 2-for-1 at Tuesday's open")
    out = go(broker, journal, hold, at=TUESDAY_EVENING + timedelta(minutes=5), no_trade=no_trade,
             acknowledge=journal.unresolved_failure()["run_id"])  # type: ignore[index]  # fmt: skip
    assert "AAA" not in {p.symbol for p in out.planned}  # not topped up to 20 pre-split shares


def test_a_stale_lock_file_does_not_block_a_run(journal: Journal) -> None:
    journal.path.parent.mkdir(parents=True, exist_ok=True)
    for name in ("live.jsonl.lock", "live.jsonl.run.lock"):
        (journal.path.parent / name).write_text("left by a crash")
    assert go(FakeBroker(), journal, FakeSource(WEIGHTS, CLOSES)).sent == 4


def test_a_real_run_without_a_shared_journal_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from praxis.live.run_day import main

    assert main(["--journal", str(tmp_path / "live.jsonl")]) == 1
    assert "--persist-cmd" in capsys.readouterr().err


def test_the_worst_case_values_orders_at_their_limits() -> None:
    planned = [Planned("AAA", "buy", 100, Decimal("100.00"), 0, 100)]
    request = OrderRequest("AAA", "buy", 100, Decimal("100.00"))
    checked = [Checked(request, True, None, Decimal("105.00"), Decimal("10500.00"))]
    closes = {"AAA": Decimal("100.00")}
    with pytest.raises(RunError, match="worst-case gross"):
        check_worst_case([], planned, checked, closes, Decimal(10_400), 1.0, Decimal(10**6))
    check_worst_case([], planned, checked, closes, Decimal(10_500), 1.0, Decimal(10**6))


def test_the_live_record_starts_at_the_first_session_sent_and_is_never_reset(
    journal: Journal,
) -> None:
    from praxis.live.record import live_record

    broker = FakeBroker()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    broker.auction({client_order_id(TUESDAY, "AAA", "buy"): (12, "100.00")})
    go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING)
    equity = [
        (date(2026, 12, 11), Decimal(100_000)),
        (MONDAY, Decimal(100_000)),
        (TUESDAY, Decimal(100_500)),
    ]
    record = live_record(journal.events(), equity, [{"date": "2026-12-15", "change": "x"}])
    assert record["start"] == TUESDAY.isoformat()
    # The base is the close before the first session; nothing earlier is shown.
    assert [p["session"] for p in record["equity"]] == [MONDAY.isoformat(), TUESDAY.isoformat()]
    assert record["return"] == pytest.approx(0.005)
    first = record["sessions"][0]
    assert (first["trade_session"], first["sent"], first["reconciled"]) == ("2026-12-15", 4, True)
    assert first["filled_symbols"] == 4
    assert record["paper"] is True


@pytest.mark.parametrize(
    ("evening", "holiday_evening", "trade"),
    [
        # Thursday 24 December, then Christmas Day (no session): both nights trade Monday 28th.
        (datetime(2026, 12, 25, 1, 30, tzinfo=UTC), datetime(2026, 12, 26, 1, 30, tzinfo=UTC),
         date(2026, 12, 28)),
        # The month-end rebalance on Thursday 31 December, then New Year's Day.
        (datetime(2027, 1, 1, 1, 30, tzinfo=UTC), datetime(2027, 1, 2, 1, 30, tzinfo=UTC),
         date(2027, 1, 4)),
    ],
)  # fmt: skip
def test_the_night_of_a_market_holiday_sends_nothing_twice(
    journal: Journal, evening: datetime, holiday_evening: datetime, trade: date
) -> None:
    broker = FakeBroker()
    first = go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=evening)
    assert first.sent == 4
    assert broker.submits == 4
    assert {o.client_order_id for o in broker.book.values()} == {
        client_order_id(trade, s, "buy" if w > 0 else "sell") for s, w in WEIGHTS.items()
    }
    # The scheduled run on the holiday's evening sees the same decision and trade sessions:
    # it is a retry of the batch already recorded, and sends nothing again.
    again = go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=holiday_evening)
    assert again.retry
    assert again.sent == 0
    assert broker.submits == 4
    assert len(broker.book) == 4
    assert all(o.is_open for o in broker.book.values())
    assert sum(e.kind == "intents_recorded" for e in journal.events()) == 1
    # The orders fill at the next open, and the next evening reconciles them cleanly.
    broker.auction()
    after = calendar.session_close(trade) + timedelta(hours=4)
    go(broker, journal, FakeSource(WEIGHTS, CLOSES, rebalance=False), at=after)
    summary = [e for e in journal.events() if e.kind == "reconcile_summary"][-1]
    assert summary["trade_session"] == trade.isoformat()
    assert not summary["unexplained"]


# --- the final review's fixes -----------------------------------------------------------


def test_a_failed_cancel_after_a_refusal_is_finished_by_the_retry(journal: Journal) -> None:
    broker = FakeBroker()
    broker.refuse.add(client_order_id(TUESDAY, "CCC", "buy"))
    stuck = client_order_id(TUESDAY, "AAA", "buy")
    broker.cancel_fails.add(stuck)
    with pytest.raises(RunError, match="cancelling the session's orders failed"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    assert broker.book[stuck].is_open
    failed = journal.unresolved_failure()
    assert failed is not None
    # The acknowledged retry cancels what is still open, and stops while it cannot.
    with pytest.raises(RunError, match="cancelling it failed again"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), acknowledge=failed["run_id"],
           at=RETRY_AT)  # fmt: skip
    broker.cancel_fails.clear()
    failed = journal.unresolved_failure()
    assert failed is not None
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), acknowledge=failed["run_id"],
             at=RETRY_AT + timedelta(minutes=1))  # fmt: skip
    assert (out.retry, out.sent) == (True, 0)
    assert not [o for o in broker.book.values() if o.is_open]
    assert [e.kind for e in journal.events()].count("cancel_confirmed") == 1
    assert journal.session_finished(TUESDAY)  # confirmed: a backup run has nothing to do


def test_a_real_run_needs_a_journal_save(journal: Journal) -> None:
    with pytest.raises(RunError, match="needs persist"):
        run(
            broker=FakeBroker(),
            journal=journal,
            source=FakeSource(WEIGHTS, CLOSES),
            no_trade=lambda d, s: {},
            clock=ticking(MONDAY_EVENING),
            log=lambda s: None,
        )
    assert not journal.events()


def test_a_session_can_only_be_accepted_after_a_failed_reconciliation(journal: Journal) -> None:
    broker = FakeBroker()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    with pytest.raises(RunError, match="has not been reconciled yet"):
        accept(journal, TUESDAY, "before the open")
    broker.auction()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING)
    with pytest.raises(RunError, match="nothing unexplained"):
        accept(journal, TUESDAY, "all clean")


def test_an_accepted_session_is_not_shown_as_reconciled_clean(journal: Journal) -> None:
    broker = FakeBroker()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    broker.auction()
    broker.pos["CCC"] -= 1
    with pytest.raises(RunError):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=TUESDAY_EVENING)
    accept(journal, TUESDAY, "one CCC share sold by hand")
    (session,) = live_record(journal.events(), [], [])["sessions"]
    assert (session["reconciled"], session["accepted"]) == (False, True)
    assert session["unexplained"] >= 1


def test_a_retry_values_the_whole_book_against_equity_now(journal: Journal) -> None:
    broker = crashed_batch(journal)
    marker = journal.batch_marker(TUESDAY)
    assert marker is not None
    assert marker["closes"] == {s: p for s, p in sorted(CLOSES.items())}
    # Equity fell since the batch was planned: the batch's worst case no longer fits.
    broker.acct = replace(broker.acct, equity=Decimal(3000), last_equity=Decimal(3000))
    with pytest.raises(RunError, match="on retry the worst-case gross"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=RETRY_AT)
    assert broker.submits == 2


def test_the_live_record_lists_sessions_with_no_equity() -> None:
    days = calendar.sessions(date(2026, 12, 11), date(2026, 12, 17))
    equity = [(d, Decimal(100_000)) for d in days if d != date(2026, 12, 15)]
    record = live_record([], equity, [], through=date(2026, 12, 17))
    assert record["missing_equity"] == ["2026-12-15"]
    assert live_record([], equity, [])["missing_equity"] == []


def test_the_equity_history_asks_for_an_end_date() -> None:
    seen: list[dict[str, str]] = []

    class Spy(AlpacaPaperBroker):
        def _call(
            self,
            method: str,
            path: str,
            params: dict[str, str] | None = None,
            body: dict[str, Any] | None = None,
        ) -> Any:
            seen.append(dict(params or {}))
            return {"timestamp": [], "equity": []}

    Spy(AlpacaKeys("k", "s")).daily_equity(date(2026, 12, 4), date(2027, 3, 1))
    assert seen[0]["start"] == "2026-12-04"
    assert seen[0]["end"] == "2027-03-01"


def test_a_backup_run_after_a_finished_batch_writes_and_sends_nothing(journal: Journal) -> None:
    broker = FakeBroker()
    first = go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    assert first.sent
    assert journal.session_finished(TUESDAY)
    events = len(journal.events())
    # a backup schedule time, even one GitHub delays past the order window
    source = FakeSource({"ZZZ": 0.5}, CLOSES)
    out = go(broker, journal, source, at=MONDAY_EVENING + timedelta(hours=14))
    assert out.retry
    assert out.sent == 0
    assert not out.planned
    assert source.calls == 0
    assert len(journal.events()) == events
    assert broker.submits == first.sent


def test_a_failed_run_is_still_completed_by_a_retry_not_skipped(journal: Journal) -> None:
    broker = crashed_batch(journal)
    assert not journal.session_finished(TUESDAY)
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=RETRY_AT)
    assert out.retry
    assert out.sent == 2
    assert journal.session_finished(TUESDAY)


def test_an_approved_intent_never_submitted_leaves_the_session_open(journal: Journal) -> None:
    # A run that finished with two approved orders unsent (skipped as not yet shortable,
    # say): the backup run must still check and send them.
    broker = crashed_batch(journal)
    crashed = next(e["run_id"] for e in journal.events() if e.kind == "run_started")
    journal.append("run_finished", MONDAY_EVENING, run_id=crashed, planned=4, approved=4,
                   sent=2)  # fmt: skip
    assert journal.unresolved_failure() is None
    assert not journal.session_finished(TUESDAY)
    assert not nothing_to_do(journal, TUESDAY, None)
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=RETRY_AT)
    assert out.sent == 2


def test_an_acknowledgement_is_never_skipped(journal: Journal) -> None:
    go(FakeBroker(), journal, FakeSource(WEIGHTS, CLOSES))
    assert nothing_to_do(journal, TUESDAY, None)
    assert not nothing_to_do(journal, TUESDAY, "20261215-1a2b3c4d")


def test_an_order_skipped_on_a_retry_is_sent_by_a_later_backup_run(journal: Journal) -> None:
    broker = crashed_batch(journal)  # AAA sent, BBB accepted unseen, CCC and DDD not sent
    broker.not_lendable.add("BBB")
    broker.not_lendable.add("DDD")
    go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=RETRY_AT)
    assert not journal.session_finished(TUESDAY)
    broker.not_lendable.clear()
    out = go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=RETRY_AT + timedelta(minutes=5))
    assert out.retry
    assert len(broker.book) == 4
    assert journal.session_finished(TUESDAY)


def test_an_intent_from_before_day_orders_is_still_checked_as_opg(journal: Journal) -> None:
    broker = crashed_batch(journal)
    intents = [e for e in journal.events() if e.kind == "intent"]
    assert {e["time_in_force"] for e in intents} == {"day"}
    placed = broker.book[intents[0]["client_order_id"]]
    assert placed.time_in_force == "day"
    assert order_mismatch(placed, intents[0]) is None
    # an intent journalled before day orders carries no time in force: it was opg
    old = Event(0, "intent", "", {k: v for k, v in intents[0].data.items()
                                  if k != "time_in_force"})  # fmt: skip
    assert intent_time_in_force(old) == "opg"
    assert order_mismatch(placed, old) is not None
    assert order_mismatch(replace(placed, time_in_force="opg"), old) is None


def test_an_earlier_order_still_open_stops_the_run_before_the_journal(journal: Journal) -> None:
    broker = FakeBroker()
    go(broker, journal, FakeSource(WEIGHTS, CLOSES))
    # Tuesday's day orders, one still reported open at Tuesday evening's run
    broker.auction()
    late = client_order_id(TUESDAY, "AAA", "buy")
    broker.book[late] = replace(broker.book[late], status="partially_filled")
    events = len(journal.events())
    wednesday_evening = MONDAY_EVENING + timedelta(days=1)
    with pytest.raises(RunError, match="still open at the broker"):
        go(broker, journal, FakeSource(WEIGHTS, CLOSES), at=wednesday_evening)
    assert len(journal.events()) == events
    assert journal.unresolved_failure() is None


def test_an_order_with_extended_hours_does_not_match_its_intent(journal: Journal) -> None:
    broker = crashed_batch(journal)
    intent = next(e for e in journal.events() if e.kind == "intent")
    placed = broker.book[intent["client_order_id"]]
    assert order_mismatch(placed, intent) is None
    assert order_mismatch(replace(placed, extended_hours=True), intent) is not None
