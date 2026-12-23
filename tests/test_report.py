"""The report's and the README's numbers are the ones in the results files."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
TEXT = (REPO / "docs" / "report.md").read_text(encoding="utf-8")
FLAT = " ".join(TEXT.split())
README = (REPO / "README.md").read_text(encoding="utf-8")
ROWS = {
    "H1": "H1, last half hour",
    "H2-open": "H2, to the next open",
    "H2-close": "H2, to the next close",
}


def load(path: str) -> Any:
    return json.loads((REPO / path).read_text(encoding="utf-8"))


def interval(e: dict[str, Any]) -> str:
    half = 1.96 * e["effect_se_bp"]
    return f"{e['effect_bp'] - half:+.2f} to {e['effect_bp'] + half:+.2f}"


def agreeing(e: dict[str, Any], sign: int) -> str:
    return f"{sum(c * sign > 0 for c in e['by_year'].values())} of {len(e['by_year'])}"


def test_the_two_result_tables() -> None:
    first, last = load("reports/signal_test.json"), load("reports/holdout.json")
    for name, label in ROWS.items():
        d, h = first["hypotheses"][name], last["hypotheses"][name]
        a, b, sign = d["real"], h["real"], d["predicted_sign"]
        assert (
            f"| {label} | {a['effect_bp']:+.2f} | {interval(a)} | {a['p']:.3f} | "
            f"{agreeing(a, sign)} | {'yes' if d['verdict']['passed'] else 'no'} |"
        ) in TEXT
        assert (
            f"| {label} | {a['effect_bp']:+.2f} | {b['effect_bp']:+.2f} | {interval(b)} | "
            f"{b['p']:.3f} | {agreeing(b, sign)} |"
        ) in TEXT
    assert first["specification"] == last["specification"]
    assert first["specification"] in TEXT


def test_the_readme_table() -> None:
    first, last = load("reports/signal_test.json"), load("reports/holdout.json")
    labels = ("Last half hour", "Close to next open", "Close to next close")
    for name, label in zip(ROWS, labels, strict=True):
        a, b = first["hypotheses"][name]["real"], last["hypotheses"][name]["real"]
        predicted = "positive" if first["hypotheses"][name]["predicted_sign"] > 0 else "negative"
        assert (
            f"| {label} | {predicted} | {a['effect_bp']:+.2f} | "
            f"{b['effect_bp']:+.2f} ({interval(b)}) |"
        ) in README


def test_the_claims_about_placebos() -> None:
    first, last = load("reports/signal_test.json"), load("reports/holdout.json")
    other = first["hypotheses"]["H2-open"]["placebos"]["unrelated"]["effect_bp"]
    assert f"the effect to the next open was {other:+.2f} bp" in FLAT
    h1 = last["hypotheses"]["H1"]
    larger = {n for n, p in h1["placebos"].items() if p["effect_bp"] > h1["real"]["effect_bp"]}
    assert larger == {"unrelated", "midcap"}
    assert f"MDY's was {h1['placebos']['midcap']['effect_bp']:+.2f} bp" in FLAT


def test_the_power_table() -> None:
    power = load("reports/power.json")["power"]
    for k, size in ((2, 2), (3, 3), (4, 5)):
        shares = [power[n][k] for n in ROWS]
        assert all(s["effect_bp"] == size for s in shares)
        assert f"| {size} bp | " + " | ".join(f"{s['g1']:.0%}" for s in shares) + " |" in TEXT


def test_the_other_figures() -> None:
    costs = load("reports/costs.json")["round_trip_bp"]
    q, s, i, d = (f"{costs[t]['2023']:.2f}" for t in ("QQQ", "SPY", "IWM", "DIA"))
    assert f"{q} bp in QQQ, {s} in SPY, {i} in IWM and {d} in DIA" in FLAT
    flow = load("reports/fund_data.json")["flow_per_1pct_musd"]["QQQ"]
    assert f"about ${flow['2016-12-30']:.0f} million at the end of 2016" in FLAT
    assert f"about ${flow['2026-12-22']:,.0f} million on 22 December 2026" in FLAT
    early = load("reports/earlier.json")["estimate"]
    assert f"{early['effect_bp']:+.2f} bp ({interval(early)})" in FLAT
    v1 = load("archive/v1/reports/portfolio.json")["performance"]
    assert f"Sharpe ratio of {v1['sharpe']:.2f} after costs" in FLAT
    assert f"deflated Sharpe ratio of {v1['deflated_sharpe']:.3f}" in FLAT
    rows = (REPO / "registry" / "flow_trials.jsonl").read_text(encoding="utf-8").splitlines()
    assert f"It holds {len(rows)} rows" in FLAT


def test_links_into_the_repository_exist() -> None:
    links = re.findall(r"\]\((\.\./[^)#]+)\)", TEXT)
    assert links
    assert [x for x in links if not (REPO / "docs" / x).exists()] == []
