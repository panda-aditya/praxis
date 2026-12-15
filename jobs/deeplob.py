"""P15: train the DeepLOB-style model on the GPU and compare it with the P14 baselines.

Usage: python jobs/deeplob.py [--itch data/itch] [--states data/lob/states]
                              [--out reports/deeplob.md] [--device cuda]

Needs the optional dependencies (uv sync --group text) and the cached event clocks from
jobs/lob_baselines.py. For each horizon: labels with the training days' threshold (as in
P14); one model on all five stocks' training days, early-stopped on the validation days;
then the model and both P14 baselines (refitted exactly as in P14) are scored on the same
test events: every ``EVAL_EVERY``-th labelled event with a full window behind it.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.lob import deeplob as D  # noqa: E402
from praxis.lob import features as F  # noqa: E402
from praxis.lob.baselines import SUBSAMPLE, Boosted, Logistic, majority, score, stack  # noqa: E402
from praxis.lob.dataset import SYMBOLS, cached_states, days, split_of  # noqa: E402
from praxis.lob.labels import HORIZONS, classes, moves, threshold  # noqa: E402

EVAL_EVERY = 5


def run_epoch(net: Any, opt: Any, days_: list[D.Day], idx: list[np.ndarray], device: str,
              rng: np.random.Generator | None) -> float:  # fmt: skip
    import torch

    train = opt is not None
    net.train(train)
    loss_fn = torch.nn.CrossEntropyLoss(reduction="sum")
    total, n = 0.0, 0
    with torch.set_grad_enabled(train):
        for x, y in D.batches(days_, idx, D.BATCH if train else 2048, rng):
            xb = torch.from_numpy(x).to(device)
            yb = torch.from_numpy(y).to(device)
            loss = loss_fn(net(xb), yb)
            if train:
                opt.zero_grad()
                (loss / len(y)).backward()
                opt.step()
            total += float(loss)
            n += len(y)
    return total / max(n, 1)


def predict(net: Any, day: D.Day, idx: np.ndarray, device: str) -> np.ndarray:
    import torch

    net.eval()
    out = []
    with torch.no_grad():
        for i in range(0, len(idx), 2048):
            x = torch.from_numpy(D.windows(day, idx[i : i + 2048])).to(device)
            out.append(net(x).argmax(dim=1).cpu().numpy())
    return np.concatenate(out) if out else np.empty(0, dtype=np.int64)


def main() -> None:
    import torch

    ap = argparse.ArgumentParser()
    ap.add_argument("--itch", type=Path, default=REPO / "data" / "itch")
    ap.add_argument("--states", type=Path, default=REPO / "data" / "lob" / "states")
    ap.add_argument("--models", type=Path, default=REPO / "data" / "lob" / "models")
    ap.add_argument("--out", type=Path, default=REPO / "reports" / "deeplob.md")
    ap.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    args = ap.parse_args()
    t0 = time.perf_counter()
    torch.manual_seed(D.SEED)
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.benchmark = False

    # Memory: all 110 stock-days at once are far beyond a laptop, so only the training
    # and validation days are kept prepared (with one label array per horizon); every
    # test stock-day is loaded, scored for all horizons and dropped. The order of days,
    # batches and seeds is the same as holding everything at once.
    all_days = days(args.itch)
    split = {d: split_of(d) for d in all_days}

    def load(s: str, d: Any) -> F.States:
        return cached_states(args.itch, args.states, d, s)

    fit_days = [d for d in all_days if split[d] != "test"]
    train_days = [d for d in all_days if split[d] == "train"]
    thr: dict[tuple[str, int], float] = {}
    base: dict[tuple[str, Any], D.Day] = {}
    ys: dict[int, dict[tuple[str, Any], np.ndarray]] = {k: {} for k in HORIZONS}
    for s in SYMBOLS:
        mv: dict[Any, dict[int, np.ndarray]] = {}
        for d in fit_days:
            st = load(s, d)
            mid, valid = F.mid_units(st), F.two_sided(st)
            mv[d] = {k: moves(mid, valid, k) for k in HORIZONS}
            base[s, d] = D.prepare(st, np.full(len(mid), -1, dtype=np.int8))
            del st
        for k in HORIZONS:
            thr[s, k] = threshold([mv[d][k] for d in train_days])
            for d in fit_days:
                ys[k][s, d] = classes(mv[d][k], thr[s, k])
        del mv
        print(f"{s}: training and validation days prepared ({time.perf_counter() - t0:.0f}s)",
              flush=True)  # fmt: skip

    result: dict[str, Any] = {
        "device": args.device,
        "gpu": torch.cuda.get_device_name(0) if args.device == "cuda" else None,
        "days": {str(d): split[d] for d in all_days},
        "eval_every": EVAL_EVERY,
        "horizons": {},
    }
    nets: dict[int, Any] = {}
    order = [(s, d) for s in SYMBOLS for d in all_days]
    for k in HORIZONS:
        labelled = {key: replace(base[key], y=ys[k][key]) for key in base}
        tr_days = [labelled[key] for key in order if key in labelled and split[key[1]] == "train"]
        tr_idx = [D.anchors(dd, SUBSAMPLE) for dd in tr_days]
        va_days = [
            labelled[key] for key in order if key in labelled and split[key[1]] == "validation"
        ]
        va_idx = [D.anchors(dd, SUBSAMPLE) for dd in va_days]

        torch.manual_seed(D.SEED + k)
        net = D.model().to(args.device)
        opt = torch.optim.Adam(net.parameters(), lr=D.LR)
        rng = np.random.default_rng(D.SEED + k)
        best, best_state, since, history = float("inf"), None, 0, []
        for epoch in range(D.EPOCHS):
            tl = run_epoch(net, opt, tr_days, tr_idx, args.device, rng)
            vl = run_epoch(net, None, va_days, va_idx, args.device, None)
            history.append({"epoch": epoch + 1, "train_loss": tl, "validation_loss": vl})
            print(f"k={k} epoch {epoch + 1}: train {tl:.4f} validation {vl:.4f} "
                  f"({time.perf_counter() - t0:.0f}s)", flush=True)  # fmt: skip
            if vl < best:
                best, since = vl, 0
                best_state = {n: v.detach().cpu().clone() for n, v in net.state_dict().items()}
            else:
                since += 1
                if since >= D.PATIENCE:
                    break
        assert best_state is not None
        net.load_state_dict(best_state)
        args.models.mkdir(parents=True, exist_ok=True)
        torch.save(best_state, args.models / f"deeplob_k{k}.pt")
        nets[k] = net
        result["horizons"][str(k)] = {
            "epochs": history,
            "best_validation_loss": best,
            "train_anchors": int(sum(len(i) for i in tr_idx)),
            "test": {},
        }
        del labelled, tr_days, va_days, tr_idx, va_idx
    del base

    for s in SYMBOLS:
        feats = {d: F.features(load(s, d)) for d in train_days}
        models: dict[int, tuple[list[Logistic | Boosted], int]] = {}
        for k in HORIZONS:
            x_tr, y_tr = stack([feats[d] for d in train_days],
                               [ys[k][s, d] for d in train_days], SUBSAMPLE)  # fmt: skip
            models[k] = ([Logistic().fit(x_tr, y_tr), Boosted().fit(x_tr, y_tr)], majority(y_tr))
        del feats
        y_all: dict[int, list[np.ndarray]] = {k: [] for k in HORIZONS}
        p_net: dict[int, list[np.ndarray]] = {k: [] for k in HORIZONS}
        p_base: dict[int, list[list[np.ndarray]]] = {k: [[], []] for k in HORIZONS}
        for d in all_days:
            if split[d] != "test":
                continue
            st = load(s, d)
            f_d = F.features(st)
            mid, valid = F.mid_units(st), F.two_sided(st)
            for k in HORIZONS:
                day = D.prepare(st, classes(moves(mid, valid, k), thr[s, k]))
                idx = D.anchors(day, EVAL_EVERY)
                idx = idx[np.isfinite(f_d[idx]).all(axis=1)]
                y_all[k].append(day.y[idx])
                p_net[k].append(predict(nets[k], day, idx, args.device))
                for i, m in enumerate(models[k][0]):
                    p_base[k][i].append(m.predict(f_d[idx]))
                del day
            del st, f_d
        for k in HORIZONS:
            yy = np.concatenate(y_all[k])
            result["horizons"][str(k)]["test"][s] = {
                "majority": score(yy, np.full(len(yy), models[k][1])).as_dict(),
                "logistic": score(yy, np.concatenate(p_base[k][0])).as_dict(),
                "boosted_trees": score(yy, np.concatenate(p_base[k][1])).as_dict(),
                "deeplob": score(yy, np.concatenate(p_net[k])).as_dict(),
            }
        print(f"{s} scored ({time.perf_counter() - t0:.0f}s)", flush=True)
    result["seconds"] = round(time.perf_counter() - t0)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(
        json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    args.out.write_text(render(result), encoding="utf-8")
    print(f"wrote {args.out}")


def render(r: dict[str, Any]) -> str:
    out = [
        "# DeepLOB-style model against the baselines (P15)",
        "",
        "Historical simulation on Nasdaq TotalView-ITCH sample days. One model per horizon "
        "on all five stocks' training days (2019-2020), early-stopped on the 2021 days, "
        "scored on the 2025-2026 days. The baselines are refitted exactly as in P14 and "
        f"scored on the same test events (every {r['eval_every']}th labelled event with a "
        f"full window). Trained on {r['gpu'] or r['device']} in {r['seconds'] // 60} minutes.",
        "",
        "| Stock | k | Majority | Logistic | Trees | DeepLOB | DeepLOB macro F1 | "
        "Best baseline macro F1 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    wins = total = 0
    for k, h in r["horizons"].items():
        for s, t in h["test"].items():
            best_base = max(t["logistic"]["macro_f1"], t["boosted_trees"]["macro_f1"])
            wins += t["deeplob"]["macro_f1"] > best_base
            total += 1
            out.append(
                f"| {s} | {k} | {t['majority']['accuracy']:.3f} | "
                f"{t['logistic']['accuracy']:.3f} | {t['boosted_trees']['accuracy']:.3f} | "
                f"{t['deeplob']['accuracy']:.3f} | {t['deeplob']['macro_f1']:.3f} | "
                f"{best_base:.3f} |"
            )
    out += [
        "",
        f"DeepLOB has the higher macro F1 in **{wins} of {total}** stock-horizon pairs.",
        "",
        "## Training",
        "",
    ]
    for k, h in r["horizons"].items():
        e = h["epochs"]
        out.append(
            f"- k={k}: {h['train_anchors']:,} training windows, {len(e)} epochs, best "
            f"validation loss {h['best_validation_loss']:.4f}."
        )
    out += [
        "",
        "## Limits",
        "",
        "- About twenty sample days, and the test days come years after the training days.",
        "- Nasdaq's data policy says training models on its data needs a licence; this is "
        "non-commercial research, the data is never redistributed, and only these summary "
        "results are published.",
        "",
    ]
    return "\n".join(out)


if __name__ == "__main__":
    main()
