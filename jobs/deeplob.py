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

    all_days = days(args.itch)
    split = {d: split_of(d) for d in all_days}
    st = {(s, d): cached_states(args.itch, args.states, d, s) for s in SYMBOLS for d in all_days}
    result: dict[str, Any] = {
        "device": args.device,
        "gpu": torch.cuda.get_device_name(0) if args.device == "cuda" else None,
        "days": {str(d): split[d] for d in all_days},
        "eval_every": EVAL_EVERY,
        "horizons": {},
    }
    for k in HORIZONS:
        labelled: dict[tuple[str, Any], D.Day] = {}
        ys: dict[tuple[str, Any], np.ndarray] = {}
        for s in SYMBOLS:
            mv = {d: moves(F.mid(st[s, d]), F.two_sided(st[s, d]), k) for d in all_days}
            thr = threshold([mv[d] for d in all_days if split[d] == "train"])
            for d in all_days:
                ys[s, d] = classes(mv[d], thr)
                labelled[s, d] = D.prepare(st[s, d], ys[s, d])
        keys = {p: [key for key in labelled if split[key[1]] == p] for p in set(split.values())}
        tr_days = [labelled[key] for key in keys["train"]]
        tr_idx = [D.anchors(dd, SUBSAMPLE) for dd in tr_days]
        va_days = [labelled[key] for key in keys.get("validation", [])]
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

        per_stock: dict[str, Any] = {}
        for s in SYMBOLS:
            train = [d for d in all_days if split[d] == "train"]
            feats = {d: F.features(st[s, d]) for d in all_days}
            x_tr, y_tr = stack([feats[d] for d in train], [ys[s, d] for d in train], SUBSAMPLE)
            base: list[Logistic | Boosted] = [
                Logistic().fit(x_tr, y_tr),
                Boosted().fit(x_tr, y_tr),
            ]
            maj = majority(y_tr)
            y_all, p_net = [], []
            p_base: list[list[np.ndarray]] = [[], []]
            for d in all_days:
                if split[d] != "test":
                    continue
                day = labelled[s, d]
                idx = D.anchors(day, EVAL_EVERY)
                ok = np.isfinite(feats[d][idx]).all(axis=1)
                idx = idx[ok]
                y_all.append(day.y[idx])
                p_net.append(predict(net, day, idx, args.device))
                for i, m in enumerate(base):
                    p_base[i].append(m.predict(feats[d][idx]))
            yy = np.concatenate(y_all)
            per_stock[s] = {
                "majority": score(yy, np.full(len(yy), maj)).as_dict(),
                "logistic": score(yy, np.concatenate(p_base[0])).as_dict(),
                "boosted_trees": score(yy, np.concatenate(p_base[1])).as_dict(),
                "deeplob": score(yy, np.concatenate(p_net)).as_dict(),
            }
        result["horizons"][str(k)] = {
            "epochs": history,
            "best_validation_loss": best,
            "train_anchors": int(sum(len(i) for i in tr_idx)),
            "test": per_stock,
        }
        print(f"k={k} scored ({time.perf_counter() - t0:.0f}s)", flush=True)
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
