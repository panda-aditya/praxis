"""The signal against a hand-worked example, and proof that it can't see the future."""

from __future__ import annotations

import random
import statistics
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from praxis import calendar
from praxis.flow import facts as facts_module
from praxis.flow import signal
from praxis.flow.facts import AFTERNOON, LAST, WITH_DIREXION, Facts, Known, NoPriceError
from praxis.funds.fund_day import FundDay, FundVersion
from praxis.funds.leverage import funds_for
from praxis.funds.nport import FundReport
from praxis.holdout import HoldoutError
from praxis.market.closing import ClosingAuction, ClosingStore
from praxis.market.minutes import Minutes, MinuteStore
from praxis.store.funds import FundStore
from praxis.store.prices import Bar, CorporateAction, OpeningAuction, PriceStore
from praxis.store.schema import connect
from praxis.study.panel import build, half_hour_earlier
from praxis.study.spec import Sample
from praxis.timeutil import LookAheadError

NOW = datetime(2026, 1, 1, tzinfo=UTC)
FIRST = date(2021, 3, 1)
DAYS = calendar.sessions(FIRST, date(2021, 7, 30))
TODAY = DAYS[90]
MINUTE = timedelta(minutes=1)
FUNDS = [t.ticker for t in funds_for("QQQ", TODAY, frozenset({"proshares"}))]


class World:
    """Four months of made-up QQQ and SPY data. Each session has bars at the open, 14:00,
    14:01, 14:29, 15:29, 15:31 and 15:59, and both auctions."""

    def __init__(self, root: Path, seed: int = 1):
        self.root = root
        rng = random.Random(seed)
        self.bars: dict[tuple[str, date], list[tuple[datetime, float, float, float]]] = {}
        self.closes: dict[tuple[str, date], float] = {}
        self.opens: dict[tuple[str, date], float] = {}
        self.actions: list[CorporateAction] = []
        self.assets: dict[tuple[str, date], float] = {}
        self.auction_size = 1000.0
        for symbol, level in (("QQQ", 300.0), ("SPY", 400.0)):
            for d in DAYS:
                start = calendar.session_open(d)
                end = calendar.session_close(d)
                prices = [round(level * (1 + rng.gauss(0, 0.005)), 2) for _ in range(9)]
                times = [start, *(end - k * MINUTE for k in (120, 119, 91, 31, 29, 1))]
                self.bars[symbol, d] = [
                    (t, prices[i], prices[i], 1000.0 + 10 * i) for i, t in enumerate(times)
                ]
                self.closes[symbol, d] = prices[7]
                self.opens[symbol, d] = prices[8]
        for i, d in enumerate(DAYS):
            for j, f in enumerate(FUNDS):
                self.assets[f, d] = 1e6 * (j + 1) * (1 + i / 100)

    def facts(self, name: str) -> Facts:
        minutes = MinuteStore(self.root / name)
        for symbol in ("QQQ", "SPY"):
            rows = [b for (s, _), bars in sorted(self.bars.items()) if s == symbol for b in bars]
            start = np.array([int(t.timestamp()) for t, *_ in rows], dtype=np.int64)
            opened, closed, volume = (np.array([r[k] for r in rows]) for k in (1, 2, 3))
            high, low = np.maximum(opened, closed), np.minimum(opened, closed)
            minutes.write(
                symbol,
                2021,
                Minutes(start, start + 60, opened, high, low, closed, volume, closed),
            )
        conn = connect(":memory:")
        closing, prices, funds = ClosingStore(conn), PriceStore(conn), FundStore(conn)
        closing.write(
            [ClosingAuction(s, d, p, self.auction_size, "P",
                            calendar.session_close(d) + timedelta(seconds=1))
             for (s, d), p in self.closes.items()], NOW)  # fmt: skip
        prices.write_auctions(
            [OpeningAuction(s, d, p, 100.0, "P", "t", calendar.session_open(d))
             for (s, d), p in self.opens.items()], NOW)  # fmt: skip
        prices.write_actions(self.actions, NOW)
        funds.replace_days(
            FundVersion(FundDay(f, d, 10.0, a / 10, a, "t"), NOW, "assumed")
            for (f, d), a in self.assets.items()
        )
        return Facts(minutes, closing, prices, funds)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def action(kind: str, value: float, ex: date) -> CorporateAction:
    known = calendar.session_open(ex)
    if kind == "split":
        return CorporateAction("s", "QQQ", "split", ex, value, None, None, None, "t", known)
    return CorporateAction("d", "QQQ", "cash_dividend", ex, None, value, None, None, "t", known)


def test_the_signal_matches_a_hand_worked_example(world: World) -> None:
    yesterday, before = DAYS[89], DAYS[88]
    world.closes["QQQ", yesterday] = 301.0
    world.actions = [action("cash_dividend", 1.0, TODAY)]
    t = calendar.session_close(TODAY)
    # The last trade before 15:30 is at 306. The 15:31 and 15:59 bars must not matter.
    world.bars["QQQ", TODAY] = [
        (calendar.session_open(TODAY), 302.0, 303.0, 500.0),
        (t - 31 * MINUTE, 305.0, 306.0, 500.0),
        (t - 29 * MINUTE, 310.0, 311.0, 500.0),
    ]
    # Every window trades 1,000 shares at 300 in one bar and 1,000 at 300 in the auction.
    for i in range(69, 90):
        d = DAYS[i]
        world.bars["QQQ", d] = [(calendar.session_close(d) - 5 * MINUTE, 300.0, 300.0, 1000.0)]
        if d != yesterday:
            world.closes["QQQ", d] = 300.0
    for f, a in {"TQQQ": 10e6, "QLD": 4e6, "PSQ": 1e6, "QID": 0.5e6, "SQQQ": 2e6}.items():
        world.assets[f, before] = a
    got = signal.compute(world.facts("a"), "QQQ", TODAY)
    # 6 x 10m + 2 x 4m + 2 x 1m + 6 x 0.5m + 12 x 2m = 97m
    assert got.flow == pytest.approx(97e6, rel=1e-12)
    # 19 windows of 600,000 and one of 601,000: the median is 600,000.
    assert got.volume == 600_000.0
    assert got.r_day == 306.0 / 300.0 - 1  # 301 less the 1.00 dividend
    assert got.intensity == pytest.approx(97e6 / 600_000, rel=1e-12)
    assert got.pressure == pytest.approx(97e6 / 600_000 * 0.02, rel=1e-12)
    assert got.at == t - timedelta(minutes=30)


def test_a_leaky_signal_raises(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    f = world.facts("a")
    at = LAST.start(TODAY)
    with pytest.raises(LookAheadError):
        f.close("QQQ", TODAY).at(at)
    with pytest.raises(LookAheadError):
        f.window_volume("QQQ", TODAY, LAST).at(at)
    with pytest.raises(LookAheadError):
        f.last_price("QQQ", TODAY, at + MINUTE).at(at)
    with pytest.raises(LookAheadError):
        f.entry_price("QQQ", TODAY, LAST).at(at)
    with pytest.raises(LookAheadError):
        Known(1.0, at + timedelta(seconds=1)).at(at)
    # Assets from today's own close, and a volume that includes today's window.
    with pytest.raises(LookAheadError):
        f.funds.assets("TQQQ", TODAY, at, assumed_lag=1)

    def leaky(facts: Facts, symbol: str, session: date, at: datetime, window: object) -> float:
        return facts.window_volume(symbol, session, LAST).at(at)

    monkeypatch.setattr(signal, "median_volume", leaky)
    with pytest.raises(LookAheadError):
        signal.compute(f, "QQQ", TODAY)


TRADES = {
    "T1a": signal.pressure_trade,
    "T1b": signal.pressure_trade,
    "T2a": signal.reversal_to_open,
    "T2b": signal.reversal_to_close,
}


def test_todays_close_changes_neither_the_signal_nor_any_size(world: World) -> None:
    def everything(f: Facts) -> tuple[object, ...]:
        sizes = [
            signal.weights(signal.Volatility(f, trade), ["QQQ", "SPY"], TODAY, FIRST)
            for trade in TRADES.values()
        ]
        return signal.compute(f, "QQQ", TODAY), sizes

    before = everything(world.facts("a"))
    for d in [d for d in DAYS if d >= TODAY]:
        for s in ("QQQ", "SPY"):
            world.closes[s, d] *= 1.2
            if d > TODAY:
                world.opens[s, d] *= 0.8
            keep = [b for b in world.bars[s, d] if d == TODAY and b[0] < LAST.start(d)]
            world.bars[s, d] = [*keep, (LAST.start(d) + MINUTE, 500.0, 500.0, 9e6)]
        for f in FUNDS:
            world.assets[f, d] *= 3
    world.assets["TQQQ", DAYS[89]] *= 3  # yesterday's assets aren't used either
    assert everything(world.facts("b")) == before
    # The check has teeth: yesterday's close does move them.
    for s in ("QQQ", "SPY"):
        world.closes[s, DAYS[89]] *= 1.2
    after = everything(world.facts("c"))
    assert after[0] != before[0]
    assert after[1][0] != before[1][0]  # type: ignore[index]


def test_which_windows_the_volatility_uses(world: World) -> None:
    f = world.facts("a")
    last = {"T1a": 89, "T2a": 88, "T2b": 88}  # T2's window from yesterday's close is still open
    for name, i in last.items():
        trade = TRADES[name]
        by_hand = [trade(f, "QQQ", DAYS[k]).value for k in range(i - 62, i + 1)]
        got = signal.Volatility(f, trade).at_open("QQQ", TODAY, FIRST)
        assert got == pytest.approx(statistics.stdev(by_hand), rel=1e-12)
    with pytest.raises(signal.NotEnoughHistoryError):
        signal.Volatility(f, signal.pressure_trade).at_open("QQQ", DAYS[62], FIRST)


def test_sizing_never_reads_an_exit_price_from_today(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = world.facts("a")
    real = f.auction

    def guarded(symbol: str, session: date) -> ClosingAuction | None:
        assert session < TODAY, "today's close was read this morning"
        return real(symbol, session)

    monkeypatch.setattr(f, "auction", guarded)
    for trade in TRADES.values():
        signal.Volatility(f, trade).at_open("QQQ", TODAY, FIRST)


def test_a_window_waits_until_its_dividend_is_known(world: World) -> None:
    late = calendar.session_open(DAYS[95])
    world.actions = [
        CorporateAction("d", "QQQ", "cash_dividend", DAYS[60], None, 90.0, None, None, "t", late)
    ]
    f = world.facts("a")
    assert signal.reversal_to_open(f, "QQQ", DAYS[59]).since == late
    # Known only later, so today's size doesn't use that window: a 30% jump would show.
    assert signal.Volatility(f, signal.reversal_to_open).at_open("QQQ", TODAY, FIRST) < 0.02


def test_an_early_dividend_is_per_old_share_when_a_split_follows(world: World) -> None:
    monday = next(d for d in DAYS[91:] if d.weekday() == 0)
    friday = calendar.previous_session(monday)
    saturday = monday - timedelta(days=2)
    known = calendar.session_open(monday)
    world.closes["QQQ", friday], world.opens["QQQ", monday] = 201.0, 100.0
    world.actions = [
        CorporateAction("d", "QQQ", "cash_dividend", saturday, None, 1.0, None, None, "t", known),
        CorporateAction("s", "QQQ", "split", monday, 2.0, None, None, None, "t", known),
    ]
    f = world.facts("a")
    assert signal.reversal_to_open(f, "QQQ", friday).value == pytest.approx(0.0)
    assert f.previous_close("QQQ", monday).at(known) == pytest.approx(100.0)


def test_a_missing_session_leaves_no_row_until_its_window_has_passed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(signal, "HISTORY", 30)
    sample = Sample("t", ("QQQ",))
    full = build(world.facts("a"), sample, FIRST, DAYS[-1])
    gap = 60  # no asset figures on this day, so no signal two sessions later
    for f in FUNDS:
        del world.assets[f, DAYS[gap - 2]]
    got = build(world.facts("b"), sample, FIRST, DAYS[-1])
    lost = {d.toordinal() for d in DAYS[gap : gap + 31]}
    assert set(full.day.tolist()) - set(got.day.tolist()) == lost


def test_weights_split_risk_equally_and_never_exceed_one(world: World) -> None:
    f = world.facts("a")
    v = signal.Volatility(f, signal.pressure_trade)
    w = signal.weights(v, ["QQQ", "SPY"], TODAY, FIRST)
    assert sum(w.values()) == pytest.approx(1.0)
    risk = [w[s] * v.at_open(s, TODAY, FIRST) for s in w]
    assert risk[0] == pytest.approx(risk[1])


def test_outcomes_pay_dividends_and_follow_splits(world: World) -> None:
    tomorrow = DAYS[91]
    world.closes["QQQ", TODAY], world.closes["QQQ", tomorrow] = 300.0, 101.0
    world.opens["QQQ", tomorrow] = 100.0
    world.actions = [action("split", 3.0, tomorrow), action("cash_dividend", 0.5, tomorrow)]
    f = world.facts("a")
    to_open = signal.reversal_to_open(f, "QQQ", TODAY)
    assert to_open.value == pytest.approx(3 * (100 + 0.5) / 300 - 1)
    assert signal.reversal_to_close(f, "QQQ", TODAY).value == pytest.approx(3 * 101.5 / 300 - 1)
    assert to_open.ended == tomorrow
    r = signal.pressure_trade(f, "QQQ", TODAY)
    entry = world.bars["QQQ", TODAY][5][1]  # the open of the 15:31 bar
    assert r.value == pytest.approx(300 / entry - 1)


def test_a_day_without_an_auction_has_no_outcome_but_still_a_close(world: World) -> None:
    del world.closes["QQQ", TODAY]
    f = world.facts("a")
    for trade in TRADES.values():
        with pytest.raises(NoPriceError):
            trade(f, "QQQ", TODAY)
    last = world.bars["QQQ", TODAY][-1][2]
    assert f.close("QQQ", TODAY).at(calendar.session_close(TODAY)) == last


def test_the_afternoon_placebo_uses_its_own_window(world: World) -> None:
    f = world.facts("a")
    got = signal.compute(f, "QQQ", TODAY, window=AFTERNOON)
    assert got.at == calendar.session_close(TODAY) - timedelta(hours=2)
    r = signal.window_return(f, "QQQ", TODAY, AFTERNOON)
    bars = world.bars["QQQ", TODAY]
    assert r.value == pytest.approx(bars[3][2] / bars[2][1] - 1)  # 14:01 open, 14:29 close
    early = date(2021, 11, 26)
    assert not AFTERNOON.exists(early)
    assert LAST.start(early) == datetime(2021, 11, 26, 17, 30, tzinfo=UTC)


def test_the_description_moves_everything_half_an_hour_back(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(signal, "HISTORY", 30)
    t = calendar.session_close(TODAY)
    for d in DAYS:
        end = calendar.session_close(d)
        world.bars["QQQ", d] = sorted(
            [*world.bars["QQQ", d], (end - 59 * MINUTE, 300.0, 300.0, 10.0)]
        )
    world.bars["QQQ", TODAY] = [
        (calendar.session_open(TODAY), 300.0, 303.0, 500.0),
        (t - 59 * MINUTE, 304.0, 305.0, 500.0),  # 15:01
        (t - 31 * MINUTE, 305.0, 306.0, 500.0),  # 15:29
        (t - 29 * MINUTE, 310.0, 311.0, 500.0),
    ]
    f = world.facts("a")
    panel = build(f, Sample("t", ("QQQ",)), FIRST, DAYS[-1])
    got = half_hour_earlier(f, panel)
    i = panel.day.tolist().index(TODAY.toordinal())
    before = f.previous_close("QQQ", TODAY).value
    assert got.r_day[i] == pytest.approx(303.0 / before - 1)
    assert panel.r_day[i] == pytest.approx(306.0 / before - 1)
    assert got.to_close[i] == pytest.approx(306.0 / 304.0 - 1)
    assert got.z[i] == panel.z[i]


def test_a_direxion_estimate_uses_only_filings_already_public(world: World) -> None:
    f = world.facts("a")
    at = LAST.start(TODAY)
    reported, day = DAYS[20], DAYS[88]
    closes = {d: 50.0 + i for i, d in enumerate(DAYS)}
    f.prices.write_bars(
        [Bar("SPXL", d, p, p, p, p, 1.0, p, 1, "t", calendar.session_close(d))
         for d, p in closes.items()], NOW)  # fmt: skip
    f.funds.write_reports(
        [FundReport("a", "SPXL", "S1", "NPORT-P", reported, 1000.0, at - timedelta(days=9)),
         FundReport("b", "SPXL", "S1", "NPORT-P", DAYS[80], 9999.0, at + timedelta(days=9))],
        NOW)  # fmt: skip
    got = f.estimated_assets("SPXL", TODAY, at, 2)
    assert got == pytest.approx(1000 * closes[day] / closes[reported])
    assert {t.ticker for t in funds_for("SPY", TODAY, WITH_DIREXION)} >= {"SPXL", "SPXS"}


def test_threshold_is_the_quantile_of_past_sizes() -> None:
    history = [(-1) ** i * float(i) for i in range(1, 300)]  # sizes 48 to 299 are the last 252
    assert signal.threshold(history, 0.5) == pytest.approx((48 + 299) / 2)
    assert signal.threshold(history, 0.75) == pytest.approx(48 + 0.75 * 251)
    with pytest.raises(signal.NotEnoughHistoryError):
        signal.threshold(history[:251], 0.5)


def test_the_holdout_is_refused_everywhere(world: World) -> None:
    f = world.facts("a")
    later = date(2024, 1, 2)
    with pytest.raises(HoldoutError):
        signal.compute(f, "QQQ", later)
    with pytest.raises(HoldoutError):  # a trade that would exit in the holdout
        signal.reversal_to_open(f, "QQQ", date(2023, 12, 29))
    with pytest.raises(HoldoutError):
        f.auction("QQQ", later)
    assert {"proshares"} == facts_module.PROSHARES
