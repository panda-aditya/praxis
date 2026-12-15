"""P14: order-book states, labels and baseline classifiers on the Nasdaq ITCH sample days.

Usage: python jobs/lob_baselines.py [--itch data/itch] [--states data/lob/states]
                                    [--out reports/lob_baselines.md]

Each processed day's per-stock ITCH file is turned into its event clock once
(``praxis.lob.features.states``, cached as ``<states>/<day>/<stock>.npz``). Days are split
whole, fixed before any result: 2019 and 2020 days train, the 2021 days validate (used only
by P15 for early stopping, and reported here), the 2025 and 2026 days test. For each stock
and horizon the label threshold comes from the training days alone; both baselines are
fitted on the training days and scored on the validation and test days, next to the
majority class of the training days.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.lob import features as F  # noqa: E402
from praxis.lob.baselines import (  # noqa: E402
    SUBSAMPLE,
    Boosted,
    Logistic,
    majority,
    score,
    stack,
)
from praxis.lob.dataset import SYMBOLS, cached_states, days, split_of  # noqa: E402
from praxis.lob.labels import HORIZONS, classes, moves, threshold  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--itch", type=Path, default=REPO / "data" / "itch")
    ap.add_argument("--states", type=Path, default=REPO / "data" / "lob" / "states")
    ap.add_argument("--out", type=Path, default=REPO / "reports" / "lob_baselines.md")
    args = ap.parse_args()
    t0 = time.perf_counter()
    all_days = days(args.itch)
    split = {d: split_of(d) for d in all_days}
    if not any(s == "train" for s in split.values()) or not any(
        s == "test" for s in split.values()
    ):
        raise SystemExit("need training and test days: run jobs/ingest_itch.py first")
    result: dict[str, Any] = {
        "days": {str(d): split[d] for d in all_days},
        "subsample": SUBSAMPLE,
        "stocks": {},
    }
    for sym in SYMBOLS:
        st = {d: cached_states(args.itch, args.states, d, sym) for d in all_days}
        feats = {d: F.features(s) for d, s in st.items()}
        mids = {d: F.mid_units(s) for d, s in st.items()}
        ok = {d: F.two_sided(s) for d, s in st.items()}
        per_k: dict[str, Any] = {"events": {str(d): len(s) for d, s in st.items()}}
        for k in HORIZONS:
            mv = {d: moves(mids[d], ok[d], k) for d in all_days}
            thr = threshold([mv[d] for d in all_days if split[d] == "train"])
            y = {d: classes(mv[d], thr) for d in all_days}
            train = [d for d in all_days if split[d] == "train"]
            x_tr, y_tr = stack([feats[d] for d in train], [y[d] for d in train], SUBSAMPLE)
            maj = majority(y_tr)
            models: list[Logistic | Boosted] = [
                Logistic().fit(x_tr, y_tr),
                Boosted().fit(x_tr, y_tr),
            ]
            row: dict[str, Any] = {
                "threshold": thr,
                "train_rows": len(y_tr),
                "train_shares": np.bincount(y_tr.astype(int), minlength=3).tolist(),
            }
            for part in ("validation", "test"):
                ds = [d for d in all_days if split[d] == part]
                if not ds:
                    continue
                x, yy = stack([feats[d] for d in ds], [y[d] for d in ds])
                row[part] = {
                    "majority": score(yy, np.full(len(yy), maj)).as_dict(),
                    **{m.name: score(yy, m.predict(x)).as_dict() for m in models},
                }
            per_k[str(k)] = row
            print(f"{sym} k={k}: {time.perf_counter() - t0:.0f}s", flush=True)
        result["stocks"][sym] = per_k
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(
        json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    args.out.write_text(render(result), encoding="utf-8")
    print(f"wrote {args.out} in {time.perf_counter() - t0:.0f}s")


def render(r: dict[str, Any]) -> str:
    by_split: dict[str, list[str]] = {}
    for d, s in r["days"].items():
        by_split.setdefault(s, []).append(d)
    out = [
        "# Order-book baselines (P14)",
        "",
        "Historical simulation on Nasdaq TotalView-ITCH sample days. Each stock's visible "
        "book is rebuilt from the full order-by-order feed; an event is any change of the "
        "top ten levels during regular hours. Labels: the mean mid over the next k events "
        "against the current mid, up, flat or down, with the threshold set on the training "
        "days so that flat is about half of the training labels. No label crosses a day.",
        "",
        "Days, split whole and fixed before any result:",
        "",
        *[f"- {s}: {', '.join(ds)}" for s, ds in sorted(by_split.items())],
        "",
        f"Features: {', '.join(F.FEATURES)}. Training uses every {r['subsample']}th labelled "
        "event; scores use every labelled event.",
        "",
        "## Test days",
        "",
        "| Stock | k | Majority accuracy | Logistic accuracy | Logistic macro F1 | "
        "Trees accuracy | Trees macro F1 | Test events |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for sym, per_k in r["stocks"].items():
        for k in HORIZONS:
            t = per_k[str(k)].get("test")
            if not t:
                continue
            out.append(
                f"| {sym} | {k} | {t['majority']['accuracy']:.3f} | "
                f"{t['logistic']['accuracy']:.3f} | {t['logistic']['macro_f1']:.3f} | "
                f"{t['boosted_trees']['accuracy']:.3f} | {t['boosted_trees']['macro_f1']:.3f} | "
                f"{t['logistic']['n']:,} |"
            )
    out += [
        "",
        "## Confusion matrices on the test days (trees; rows true down/flat/up)",
        "",
    ]
    for sym, per_k in r["stocks"].items():
        for k in HORIZONS:
            t = per_k[str(k)].get("test")
            if t:
                m = t["boosted_trees"]["confusion"]
                out.append(f"- {sym}, k={k}: {m[0]} / {m[1]} / {m[2]}")
    out += [
        "",
        "## Limits",
        "",
        "- About twenty sample days: enough to split by day, not enough for claims about "
        "regimes. The test days are years after the training days.",
        "- Stock splits fall between the training and test days (AAPL 4:1 in August 2020, "
        "AMZN and GOOG 20:1 in mid-2022). A one-tick move is a larger share of the price "
        "after a split and share counts are larger, so the training thresholds and "
        "order-flow scales fit the test days less well; this is why the test label mix "
        "differs so much for AMZN and GOOG. The labels were fixed before the results and "
        "are left as they are.",
        "- Accuracy is about direction only; P16 tests whether any of it pays after the "
        "spread and adverse selection.",
        "",
    ]
    return "\n".join(out)


if __name__ == "__main__":
    main()
