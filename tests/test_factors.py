"""Factors on a small hand-built panel, with the expected values worked out by hand."""

from __future__ import annotations

import math
import random
from datetime import UTC, date, datetime, timedelta

import pytest

from praxis import calendar
from praxis.backtest.data import MemoryPrices
from praxis.backtest.pit import Fundamentals, PointInTime
from praxis.fundamentals import CompanyFacts
from praxis.research.ic import decay, ic, pearson, quantile_returns, rank_ic, summarise
from praxis.research.report import forward_returns, holding_return, month_ends, research
from praxis.sectors import SectorHistory
from praxis.signals import factors as F
from praxis.store.facts import Fact, Filing
from praxis.store.prices import Bar, CorporateAction
from praxis.universe import CikMap, CikSpan, Constituent, Event, Universe

D = date(2024, 12, 31)
SESSIONS = calendar.sessions(date(2023, 11, 1), D)[-253:]  # t-252 .. t
SPLIT_DAY = date(2024, 6, 3)
TICKERS = ["A", "B", "C", "D"]
UNIVERSE = Universe([Constituent(t, t, "") for t in TICKERS], D, [])


def bar(symbol: str, d: date, close: float) -> Bar:
    return Bar(symbol, d, close, close, close, close, 1e6, None, None, "test",
               calendar.session_close(d))  # fmt: skip


def series() -> list[Bar]:
    bars = []
    for i, d in enumerate(SESSIONS):
        a = 100.0 if i < 231 else (120.0 if i < 252 else 90.0)
        b = 100.0 if d < SPLIT_DAY else 50.0  # 2-for-1 split: flat once adjusted
        c = 100.0 * (1.01 ** ((i + 1) // 2)) * (0.99 ** (i // 2))
        bars += [bar("A", d, a), bar("B", d, b), bar("C", d, c)]
        if i >= 153:
            bars.append(bar("D", d, 30.0 + i % 3))
    return bars


SPLIT = CorporateAction("s", "B", "split", SPLIT_DAY, 2.0, None, None, None, "test",
                        calendar.session_open(SPLIT_DAY))  # fmt: skip
MARKET = MemoryPrices(series(), [SPLIT])

TENK = Filing("k1", "x", "10-K", date(2024, 2, 20), None,
              datetime(2024, 2, 20, 15, 0, tzinfo=UTC), "edgar")  # fmt: skip
OLD = Filing("k0", "x", "10-K", date(2022, 9, 1), None,
             datetime(2022, 9, 1, 15, 0, tzinfo=UTC), "edgar")  # fmt: skip


def duration(f: Filing, tag: str, val: float, end: date) -> Fact:
    return Fact("us-gaap", tag, "USD", end - timedelta(days=365), end, val, None, None, f.form,
                f.filed, f.accn, f.available_at)  # fmt: skip


def instant(f: Filing, tag: str, val: float, end: date, ns: str = "us-gaap",
            unit: str = "USD") -> Fact:  # fmt: skip
    return Fact(ns, tag, unit, None, end, val, None, None, f.form, f.filed, f.accn,
                f.available_at)  # fmt: skip


FY, FY0 = date(2023, 12, 31), date(2022, 12, 31)
SHARES = "EntityCommonStockSharesOutstanding"


def company(ni: float, gp: float, cfo: float, assets: float, prior_assets: float,
            equity: float, shares: float) -> CompanyFacts:  # fmt: skip
    return CompanyFacts([
        duration(TENK, "NetIncomeLoss", ni, FY),
        duration(TENK, "NetIncomeLoss", ni * 0.8, FY0),
        duration(TENK, "GrossProfit", gp, FY),
        duration(TENK, "NetCashProvidedByUsedInOperatingActivities", cfo, FY),
        instant(TENK, "Assets", assets, FY),
        instant(TENK, "Assets", prior_assets, FY0),
        instant(TENK, "StockholdersEquity", equity, FY),
        instant(TENK, SHARES, shares, date(2024, 2, 15), "dei", "shares"),
    ])  # fmt: skip


FUNDAMENTALS = Fundamentals(
    ciks=CikMap([CikSpan(t, date(2010, 1, 1), None, t.lower()) for t in TICKERS]),
    facts={
        "a": company(ni=10, gp=40, cfo=12, assets=200, prior_assets=180, equity=120, shares=10),
        "b": company(ni=100, gp=30, cfo=90, assets=300, prior_assets=300, equity=500, shares=20),
        # Fiscal year ended mid-2022: too old at the end of 2024.
        "c": CompanyFacts(
            [
                duration(OLD, "NetIncomeLoss", 5, date(2022, 6, 30)),
                instant(OLD, "Assets", 50, date(2022, 6, 30)),
            ]
        ),
    },
    sectors={
        "a": SectorHistory([(TENK.available_at, 3571)]),
        "b": SectorHistory([(TENK.available_at, 6022)]),
    },
)
PIT = PointInTime(D, UNIVERSE, MARKET, FUNDAMENTALS)


# --- each factor, by hand ---------------------------------------------------------------


def test_momentum_skips_the_last_month() -> None:
    # A: 100 at t-252, 120 at t-21 -> +20%. B is flat once split-adjusted. D is too young.
    got = F.momentum(PIT, TICKERS)
    assert got["A"] == pytest.approx(0.20)
    assert got["B"] == pytest.approx(0.0)
    assert "D" not in got


def test_reversal_is_minus_the_last_month() -> None:
    got = F.reversal(PIT, TICKERS)
    assert got["A"] == pytest.approx(0.25)  # 120 -> 90 is -25%
    assert got["B"] == pytest.approx(0.0)
    assert "D" in got


def test_low_volatility_on_alternating_moves() -> None:
    got = F.low_volatility(PIT, TICKERS)
    # C alternates +1% and -1%: 126 of each log return, so the deviation is half the gap.
    assert got["C"] == pytest.approx(-(math.log(1.01) - math.log(0.99)) / 2)
    assert got["B"] == pytest.approx(0.0)
    assert "D" not in got  # fewer than 200 returns


def test_earnings_yield_uses_split_scaled_shares() -> None:
    got = F.earnings_yield(PIT, TICKERS)
    assert got["A"] == pytest.approx(10 / (10 * 90))
    # B: 20 shares on 2024-02-15, a 2-for-1 split since -> 40 shares at 50.
    assert got["B"] == pytest.approx(100 / (40 * 50))
    assert "C" not in got  # stale fundamentals
    assert "D" not in got  # no company facts


def test_book_to_price() -> None:
    got = F.book_to_price(PIT, TICKERS)
    assert got == pytest.approx({"A": 120 / 900, "B": 500 / 2000})


def test_gross_profitability() -> None:
    assert F.gross_profitability(PIT, TICKERS) == pytest.approx({"A": 0.2, "B": 0.1})


def test_low_accruals_scale_by_average_assets() -> None:
    got = F.low_accruals(PIT, TICKERS)
    assert got["A"] == pytest.approx(-(10 - 12) / 190)
    assert got["B"] == pytest.approx(-(100 - 90) / 300)


def test_low_leverage() -> None:
    assert F.low_leverage(PIT, TICKERS) == pytest.approx({"A": -0.4, "B": 2 / 3})


def test_fundamental_factors_wait_for_the_filing() -> None:
    before = PointInTime(date(2024, 2, 16), UNIVERSE, MARKET, FUNDAMENTALS)
    assert F.earnings_yield(before, TICKERS) == {}
    assert before.sector("A") is None
    assert PIT.sector("A") == "BusEq"


# --- cross-sectional transforms -----------------------------------------------------------


def test_winsorise_clips_at_the_quantiles() -> None:
    raw = {str(i): float(i) for i in range(101)}  # 0..100
    w = F.winsorise(raw, 0.05)
    assert (w["0"], w["4"], w["50"], w["96"], w["100"]) == (5.0, 5.0, 50.0, 95.0, 95.0)


def test_rank_shares_ties() -> None:
    assert F.rank({"a": 1.0, "b": 2.0, "c": 2.0, "d": 3.0}) == {
        "a": -0.5, "b": 0.0, "c": 0.0, "d": 0.5,
    }  # fmt: skip


def test_neutralise_demeans_within_groups() -> None:
    got = F.neutralise({"a": 1.0, "b": 3.0, "c": 10.0, "d": 4.0},
                       {"a": "x", "b": "x", "c": "y", "d": None})  # fmt: skip
    assert got == {"a": -1.0, "b": 1.0, "c": 0.0, "d": 0.0}


def test_cross_section_has_zero_mean_and_unit_spread() -> None:
    raw = {f"t{i}": float(i * i) for i in range(20)}
    sectors = {k: ("x" if i % 2 else "y") for i, k in enumerate(raw)}
    z = F.cross_section(raw, sectors)
    assert sum(z.values()) == pytest.approx(0.0, abs=1e-12)
    assert sum(v * v for v in z.values()) / len(z) == pytest.approx(1.0)


# --- IC and spreads ------------------------------------------------------------------------


def test_ic_and_rank_ic() -> None:
    assert pearson([1, 2, 3], [2, 4, 6]) == pytest.approx(1.0)
    scores = {"a": 1.0, "b": 2.0, "c": 3.0, "d": 4.0}
    rets = {"a": 0.01, "b": 0.03, "c": 0.02, "d": 0.10, "e": 9.9}
    assert rank_ic(scores, rets) == pytest.approx(0.8)  # ranks 1,3,2,4
    assert ic(scores, {"a": 1.0, "b": 1.0, "c": 1.0, "d": 1.0}) is None


def test_quantile_returns_and_summary() -> None:
    scores = {str(i): float(i) for i in range(10)}
    rets = {str(i): i / 100 for i in range(10)}
    assert quantile_returns(scores, rets, 5) == pytest.approx([0.005, 0.025, 0.045, 0.065, 0.085])
    d1, d2, d3 = date(2024, 1, 31), date(2024, 2, 29), date(2024, 3, 28)
    noisy = {"0": 0.02, "1": 0.0, "2": 0.03, "3": 0.01, "4": 0.05,
             "5": 0.04, "6": 0.07, "7": 0.06, "8": 0.09, "9": 0.08}  # fmt: skip
    s = summarise({d1: scores, d2: scores, d3: scores}, {d1: rets, d2: rets, d3: noisy})
    assert s is not None
    assert s.periods == 3
    assert s.hit_rate == 1.0
    assert s.mean_rank_ic == pytest.approx((1 + 1 + rank_ic(scores, noisy)) / 3)  # type: ignore[operator]
    # Spreads by hand: 0.085 - 0.005 twice, then 0.085 - 0.010 for the noisy month.
    mean = (0.08 + 0.08 + 0.075) / 3
    sd = math.sqrt(((0.08 - mean) ** 2 * 2 + (0.075 - mean) ** 2) / 2)
    assert s.spread == pytest.approx(mean)
    assert s.spread_daily_sharpe == pytest.approx(mean / sd / math.sqrt(21))
    assert decay({d1: scores}, {1: {d1: rets}, 3: {}}) == {1: pytest.approx(1.0), 3: None}


# --- the report ----------------------------------------------------------------------------


def test_report_generates_on_a_synthetic_panel() -> None:
    rng = random.Random(7)
    days = calendar.sessions(date(2022, 1, 3), D)
    bars = []
    for t in TICKERS:
        price = 50.0
        for d in days:
            price *= math.exp(rng.gauss(0.0003, 0.015))
            bars.append(bar(t, d, price))
    market = MemoryPrices(bars)
    out = research(UNIVERSE, market, None, date(2023, 6, 1), D, horizons=(1, 3))
    text = out.render()
    assert "| momentum |" in text
    assert "## Decay" in text
    assert len(out.dates) == len(month_ends(date(2023, 6, 1), D)) == 19
    with_fundamentals = research(UNIVERSE, MARKET, FUNDAMENTALS, date(2024, 10, 1), D)
    assert "earnings_yield" in with_fundamentals.render()


def test_holding_returns_follow_renames_and_keep_delisted_stocks() -> None:
    days = calendar.sessions(date(2024, 1, 2), date(2024, 3, 28))
    ends = month_ends(date(2024, 1, 2), date(2024, 3, 28))
    rename_day = date(2024, 2, 12)
    universe = Universe(
        [Constituent("NEW", "", ""), Constituent("GONE", "", "")], date(2024, 12, 31),
        [Event(rename_day, "rename", "OLD", "NEW", "", "test", "")],
    )  # fmt: skip
    bars = [bar("OLD" if d < rename_day else "NEW", d, 100.0 if d < rename_day else 110.0)
            for d in days]  # fmt: skip
    bars += [bar("GONE", d, 50.0 if d < date(2024, 2, 5) else 40.0)
             for d in days if d <= date(2024, 2, 6)]  # fmt: skip
    market = MemoryPrices(bars)
    got = holding_return(market, universe, "OLD", ends[0], ends[1])
    assert got is not None
    assert got[0] == pytest.approx(0.10)
    assert got[1] == "NEW"
    # GONE stops trading on 6 Feb at 40: held there, not dropped.
    fwd = forward_returns(market, universe, ends, {d: ["OLD", "GONE"] for d in ends}, (1, 2))
    assert fwd[1][ends[0]] == pytest.approx({"OLD": 0.10, "GONE": -0.20})
    assert fwd[2][ends[0]] == pytest.approx({"OLD": 0.10, "GONE": -0.20})
