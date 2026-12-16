"""P16: the market maker on every Nasdaq ITCH sample day, replayed inside Fulcrum.

Usage: python jobs/market_making.py [--itch data/itch] [--states data/lob/states]
                                    [--out reports/market_making.md]

Fixed before any result: the quoting rule and its parameters (``praxis.lob.market_maker``),
adverse selection measured over 10 seconds, and one signal variant. The signal is P14's
logistic baseline at the shortest horizon (10 events), fitted on the training days for
each stock as P14 fits it; it is used only on the test days, where it is compared with the
same days without it. The signal at a message is the prediction made after the last book
event strictly before it, so it never sees the message it acts on.

Historical simulation: no market impact, no latency, inventory marked at each day's last
mid. Every day is a separate run starting flat.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.lob import features as F  # noqa: E402
from praxis.lob.baselines import SUBSAMPLE, Logistic, stack  # noqa: E402
from praxis.lob.dataset import SYMBOLS, cached_states, days, split_of  # noqa: E402
from praxis.lob.labels import DOWN, HORIZONS, UP, classes, moves, threshold  # noqa: E402
from praxis.lob.market_maker import Params  # noqa: E402
from praxis.lob.sim import SCALE, DayResult, lobster_lines, pnl, simulate  # noqa: E402

PARAMS = Params()
SIGNAL_K = HORIZONS[0]


def signal_from(ts: np.ndarray, pred: np.ndarray) -> Callable[[int], int]:
    """+1 (up), -1 (down) or 0, from the last prediction strictly before ``when``."""
    sign = np.zeros(len(pred), dtype=np.int64)
    sign[pred == UP] = 1
    sign[pred == DOWN] = -1

    def at(when: int) -> int:
        i = int(np.searchsorted(ts, when, side="left")) - 1
        return int(sign[i]) if i >= 0 else 0

    return at


def summary(day: DayResult) -> dict[str, Any]:
    p = pnl(day, PARAMS.horizon_ns)
    shares = sum(f.quantity for f in day.fills)
    filled_ahead = [f.ahead_at_place for f in day.fills]
    return {
        "messages": day.messages,
        "quotes": day.placed,
        "filled_quotes": day.filled_orders,
        "fill_rate": day.filled_orders / day.placed if day.placed else None,
        "shares_filled": shares,
        "queue_at_place_median": float(np.median(day.ahead_placed)) if day.ahead_placed else None,
        "queue_at_place_of_fills_median": float(np.median(filled_ahead)) if filled_ahead else None,
        "adverse_per_share_cents": 100 * p.adverse / SCALE / shares if shares else None,
        "spread_per_share_cents": 100 * p.spread / SCALE / shares if shares else None,
        "end_inventory": day.final_inventory,
        **{f"pnl_{k}": v for k, v in p.dollars().items()},
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--itch", type=Path, default=REPO / "data" / "itch")
    ap.add_argument("--states", type=Path, default=REPO / "data" / "lob" / "states")
    ap.add_argument("--out", type=Path, default=REPO / "reports" / "market_making.md")
    args = ap.parse_args()
    t0 = time.perf_counter()
    all_days = days(args.itch)
    split = {d: split_of(d) for d in all_days}
    train = [d for d in all_days if split[d] == "train"]
    test = [d for d in all_days if split[d] == "test"]
    if not train or not test:
        raise SystemExit("need training and test days: run jobs/ingest_itch.py first")
    result: dict[str, Any] = {
        "days": {str(d): split[d] for d in all_days},
        "params": {k: getattr(PARAMS, k) for k in PARAMS.__dataclass_fields__},
        "signal_k": SIGNAL_K,
        "stocks": {},
    }
    for sym in SYMBOLS:
        st = {d: cached_states(args.itch, args.states, d, sym) for d in all_days}
        feats = {d: F.features(s) for d, s in st.items()}
        mv = {d: moves(F.mid_units(st[d]), F.two_sided(st[d]), SIGNAL_K) for d in train}
        thr = threshold([mv[d] for d in train])
        x_tr, y_tr = stack(
            [feats[d] for d in train], [classes(mv[d], thr) for d in train], SUBSAMPLE
        )
        model = Logistic().fit(x_tr, y_tr)
        per_day: dict[str, Any] = {}
        for d in all_days:
            path = args.itch / str(d) / f"{sym}.itch.gz"
            row: dict[str, Any] = {"split": split[d]}
            row["base"] = summary(simulate(lobster_lines(path), sym, PARAMS))
            if split[d] == "test":
                x = feats[d]
                ok = ~np.isnan(x).any(axis=1)
                pred = np.full(len(x), -1)
                pred[ok] = model.predict(x[ok])
                sig = signal_from(st[d].ts, pred)
                row["signal"] = summary(simulate(lobster_lines(path), sym, PARAMS, sig))
            per_day[str(d)] = row
            print(f"{sym} {d}: {time.perf_counter() - t0:.0f}s", flush=True)
        result["stocks"][sym] = per_day
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(
        json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    args.out.write_text(render(result), encoding="utf-8")
    print(f"wrote {args.out} in {time.perf_counter() - t0:.0f}s")


def _total(rows: list[dict[str, Any]], key: str) -> float:
    return float(sum(r[key] for r in rows))


def _median(rows: list[dict[str, Any]], key: str) -> float | None:
    vals = [r[key] for r in rows if r[key] is not None]
    return float(np.median(vals)) if vals else None


def _f(x: float | None, nd: int = 2) -> str:
    return "n/a" if x is None else f"{x:,.{nd}f}"


def render(r: dict[str, Any]) -> str:
    p = r["params"]
    out = [
        "# Market making on Nasdaq ITCH sample days (P16)",
        "",
        "Historical simulation on Nasdaq TotalView-ITCH sample days, replayed inside Fulcrum "
        "with the strategy's orders holding a modelled place in each price's queue. No market "
        "impact and no latency are modelled; inventory is marked at each day's last mid. "
        "About 20 sample days cannot support claims about market regimes.",
        "",
        f"Quotes: {p['lot']} shares at the best bid and ask, moved back "
        f"{p['skew_ticks_per_lot']} tick per {p['lot']} shares of inventory, with a "
        f"{p['max_inventory']}-share limit. Adverse selection is the mid's move over "
        f"{p['horizon_ns'] // 10**9} seconds after each fill. P&L splits exactly into spread "
        "capture (fill against the mid just before), adverse selection (the mid's move over "
        "the horizon) and inventory (the move from then to the day's last mid).",
        "",
        "## Every day, without the signal",
        "",
        "| Stock | Days | Quotes | Fill rate | Shares | Queue ahead at quote (median) | "
        "Queue ahead per fill (median of daily medians) | Spread capture | "
        "Adverse selection | Inventory | Total |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for sym, days_ in r["stocks"].items():
        rows = [v["base"] for v in days_.values()]
        quotes = _total(rows, "quotes")
        filled = _total(rows, "filled_quotes")
        out.append(
            f"| {sym} | {len(rows)} | {quotes:,.0f} | "
            f"{_f(100 * filled / quotes if quotes else None, 1)}% | "
            f"{_total(rows, 'shares_filled'):,.0f} | "
            f"{_f(_median(rows, 'queue_at_place_median'), 0)} | "
            f"{_f(_median(rows, 'queue_at_place_of_fills_median'), 0)} | "
            f"${_total(rows, 'pnl_spread'):,.2f} | ${_total(rows, 'pnl_adverse'):,.2f} | "
            f"${_total(rows, 'pnl_inventory'):,.2f} | ${_total(rows, 'pnl_total'):,.2f} |"
        )
    out += [
        "",
        f"## Test days, with and without the P14 signal (k = {r['signal_k']} events)",
        "",
        "The signal withdraws the bid when the classifier predicts the mid falls, and the ask "
        "when it predicts a rise.",
        "",
        "| Stock | Variant | Shares | Spread capture | Adverse selection | Inventory | Total |",
        "|---|---|---|---|---|---|---|",
    ]
    for sym, days_ in r["stocks"].items():
        test = [v for v in days_.values() if "signal" in v]
        for variant in ("base", "signal"):
            rows = [v[variant] for v in test]
            out.append(
                f"| {sym} | {'with signal' if variant == 'signal' else 'without'} | "
                f"{_total(rows, 'shares_filled'):,.0f} | ${_total(rows, 'pnl_spread'):,.2f} | "
                f"${_total(rows, 'pnl_adverse'):,.2f} | ${_total(rows, 'pnl_inventory'):,.2f} | "
                f"${_total(rows, 'pnl_total'):,.2f} |"
            )
    out += [
        "",
        "## Limits",
        "",
        "- The queue position is modelled from the recorded book (Fulcrum's queue rule): an "
        "order joins the back of its price and moves up as orders ahead of it cancel or trade.",
        "- Hidden orders and auctions are left out and fill nothing. Trading halts are not "
        "modelled: the simulation ignores the feed's trading-state messages, so it could fill "
        "a quote during a halt.",
        "- A real order would have changed the book and other traders' behaviour; here it "
        "does not.",
        "- Nasdaq's sample files are used for non-commercial research; only summary results "
        "are published, never the data.",
        "",
    ]
    return "\n".join(out)


if __name__ == "__main__":
    main()
