"""Run P12a's ten pre-declared configurations, register each, and judge them by rules A-C.

Usage: python jobs/p12a.py [--db data/praxis.sqlite] [--text-db data/text.sqlite]
                           [--out reports/p12a.md] [--correcting REASON]

--registry, --start and --end exist to test the job on a copy of the registry; the
registered run uses the defaults.

Every configuration runs 2017-2025 on the same days, costs and capital as the incumbent
(the live configuration, run again here for paired comparison and not registered again).
Each is recorded in the trial registry with its full-period metrics before any result is
compared; rules A-C are then judged on the six development years 2020-2025, and deflated
Sharpes use the registry as it stands after all ten. The cost stress is a second backtest
of each configuration with stressed costs: a sensitivity check of the registered trial,
not a trial of its own.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis import calendar  # noqa: E402
from praxis.backtest.costs import CostModel  # noqa: E402
from praxis.backtest.data import load_fundamentals, load_market  # noqa: E402
from praxis.backtest.engine import Config, Result, run  # noqa: E402
from praxis.backtest.pit import PointInTime  # noqa: E402
from praxis.evaluation.trials import Registry  # noqa: E402
from praxis.evaluation.version import code_version  # noqa: E402
from praxis.ingest.sec_events import ReleaseStore  # noqa: E402
from praxis.portfolio.report import performance  # noqa: E402
from praxis.portfolio.strategy import INCUMBENT, Decision, FactorPortfolio  # noqa: E402
from praxis.quarters import Quarters, revisions  # noqa: E402
from praxis.research import challengers as ch  # noqa: E402
from praxis.research.executable import known_at, labels_between  # noqa: E402
from praxis.signals.sleeves import (  # noqa: E402
    SLEEVE_VERSION,
    SLEEVES,
    Drift,
    History,
    Quality,
    RevisionSleeve,
    RiskFactorStability,
    issuer_quarter_events,
)
from praxis.store.facts import FactStore  # noqa: E402
from praxis.store.prices import PriceStore  # noqa: E402
from praxis.store.schema import connect  # noqa: E402
from praxis.text.finbert import MODEL, REVISION  # noqa: E402
from praxis.text.signals import TextHistory  # noqa: E402
from praxis.text.store import TextStore  # noqa: E402
from praxis.universe import CikMap, Universe  # noqa: E402

START, END = date(2017, 1, 1), date(2025, 12, 31)
DEV = (date(2020, 1, 1), date(2025, 12, 31))
WARM_UP = timedelta(days=400)
STRESS = CostModel(half_spread_bps=5.0, slippage_bps=5.0, borrow_bps_per_year=100.0)
EVERYTHING = datetime(2100, 1, 1, tzinfo=UTC)
RIDGE = "ridge"
FIXED = "fixed_blend"
FEATURES = [INCUMBENT, *SLEEVES]

Sleeve = Callable[[PointInTime, Sequence[str]], dict[str, float]]


def configurations() -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for s in SLEEVES:
        out[f"{s}_alone"] = {s: 1.0}
    for s in SLEEVES:
        out[f"{s}_blend"] = {INCUMBENT: 0.75, s: 0.25}
    out[FIXED] = {INCUMBENT: 0.5, **{s: 0.125 for s in SLEEVES}}
    return out


class Cached:
    """A sleeve computed once per decision and stock list, shared by every configuration.
    Anything else (an event sleeve's ``changes_on``) is the sleeve's own."""

    def __init__(self, sleeve: Sleeve):
        self.sleeve = sleeve
        self.cache: dict[tuple[date, tuple[str, ...]], dict[str, float]] = {}

    def __call__(self, pit: PointInTime, tickers: Sequence[str]) -> dict[str, float]:
        key = (pit.session, tuple(sorted(tickers)))
        if key not in self.cache:
            self.cache[key] = self.sleeve(pit, tickers)
        return self.cache[key]

    def __getattr__(self, name: str) -> Any:
        return getattr(self.sleeve, name)


RIDGE_PROCEDURE = {
    "features": FEATURES,
    "label": f"executable {ch.LABEL_SESSIONS}-session return from the first open after a "
    "month-end decision",
    "fit": "each January month-end decision, on month-end decisions whose labels had ended "
    f"and with at least {ch.MIN_STOCKS} labelled stocks, at least {ch.MIN_LABELS} of them; "
    "equal weight per date; impute and scale inside the window; a year without a fit "
    "holds nothing",
    "alphas": list(ch.ALPHAS),
    "cv": f"{ch.FOLDS} contiguous date folds, purged by label end; tie to the larger alpha",
}


def trial_config(
    strategy: FactorPortfolio, config: Config, extra: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        **strategy.config(),
        **extra,
        "start": str(config.start),
        "end": str(config.end),
        "schedule": config.schedule,
        "capital": config.capital,
        "costs": vars(config.costs),
        "band_bps": config.band_bps,
    }


def month_end(d: Decision) -> bool:
    return calendar.next_session(d.session).month != d.session.month and not d.note.startswith(
        "event"
    )


def features_by_date(decisions: Sequence[Decision]) -> dict[date, ch.Features]:
    """Each month-end decision's five inputs, for the stocks the incumbent scores."""
    out: dict[date, ch.Features] = {}
    for d in decisions:
        if not d.sleeve_scores or not month_end(d):
            continue
        out[d.session] = features_of(d.sleeve_scores)
    return out


def features_of(inputs: Mapping[str, Mapping[str, float]]) -> ch.Features:
    row: ch.Features = defaultdict(dict)
    for t, v in inputs[INCUMBENT].items():
        row[t][INCUMBENT] = v
    for name in SLEEVES:
        for t, v in inputs.get(name, {}).items():
            if t in row:
                row[t][name] = v
    return dict(row)


def complete_years(start: date, end: date) -> list[int]:
    return [
        y
        for y in range(start.year, end.year + 1)
        if start <= date(y, 1, 5) and date(y, 12, 24) <= end
    ]


def fill_rates(
    result: Result, drift: Drift, decisions: Sequence[Decision], universe: Universe
) -> dict[int, list[int]]:
    """First-open fills of the orders sent at each scored drift event's usable close (by an
    event decision or a month-end one), by reaction quintile: quintile -> [filled, not]."""
    filled = {(f.session, f.symbol) for f in result.fills}
    missed = {(u.session, u.symbol) for u in result.unfilled}
    out: dict[int, list[int]] = {q: [0, 0] for q in range(1, 6)}
    decided = {d.session for d in decisions}
    for s in sorted(decided & set(drift.by_session)):
        entry = calendar.next_session(s)
        cross = drift.history.at(s)
        for e in drift.by_session[s]:
            p = drift.score(e)
            if p is None:
                continue
            q = min(5, int(p * 5) + 1)
            for t0, c in cross.cik.items():
                if c != e.cik:
                    continue
                t = universe.latest_ticker(t0, s, until=entry)  # its ticker at the entry open
                if (entry, t) in filled:
                    out[q][0] += 1
                elif (entry, t) in missed:
                    out[q][1] += 1
    return out


def fmt(x: float | None, nd: int = 2) -> str:
    return f"{x:+.{nd}f}" if x is not None and x == x else "n/a"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=REPO / "data" / "praxis.sqlite")
    ap.add_argument("--text-db", type=Path, default=REPO / "data" / "text.sqlite")
    ap.add_argument("--out", type=Path, default=REPO / "reports" / "p12a.md")
    ap.add_argument("--correcting", help="the reason for running registered configurations again")
    ap.add_argument("--registry", type=Path, default=REPO / "registry" / "trials.jsonl")
    ap.add_argument("--start", type=date.fromisoformat, default=START)
    ap.add_argument("--end", type=date.fromisoformat, default=END)
    ap.add_argument("--dev-start", type=date.fromisoformat, default=DEV[0])
    args = ap.parse_args()
    canonical = args.registry.resolve() == (REPO / "registry" / "trials.jsonl").resolve()
    full = (args.start, args.end, args.dev_start) == (START, END, DEV[0])
    if canonical and not full:
        raise SystemExit("other dates are diagnostics: give them their own --registry")

    t0 = time.perf_counter()
    conn = connect(args.db)
    universe = Universe.load()
    ciks = CikMap.load()
    # From a year before the start: the drift sleeve's 252-session reference reactions and
    # the first quality months need the members and bars of that warm-up year too.
    market = load_market(PriceStore(conn), universe, args.start - WARM_UP, args.end)
    fundamentals = load_fundamentals(FactStore(conn), ciks)
    store = FactStore(conn)
    filings = {c: store.filings(c) for c in fundamentals.facts}
    quarters = {c: Quarters.from_facts(f.facts) for c, f in fundamentals.facts.items()}
    events = {c: revisions(filings[c], fundamentals.facts[c].facts, q) for c, q in quarters.items()}
    releases = ReleaseStore(conn).all()
    if not releases:
        raise SystemExit("no results releases: run jobs/ingest_results.py first")
    text = TextStore.open(args.text_db)
    texts = TextHistory({c: text.features(c, EVERYTHING, MODEL, REVISION) for c in text.ciks()})
    history = History(universe, ciks, fundamentals.sectors)
    drift = Drift(issuer_quarter_events(releases, filings), history, market)
    sleeves: dict[str, Sleeve] = {
        "quality": Cached(Quality(quarters, history)),
        "revision": Cached(RevisionSleeve(events, ciks)),
        "drift": Cached(drift),
        "risk_factor_stability": Cached(RiskFactorStability(texts, ciks)),
    }
    print(f"loaded in {time.perf_counter() - t0:.0f}s", flush=True)

    config = Config(args.start, args.end, schedule="monthly")
    stressed_config = replace(config, costs=STRESS)
    results: dict[str, Result] = {}
    stressed: dict[str, Result] = {}
    decisions: dict[str, list[Decision]] = {}

    def backtest(name: str, make: Callable[[], FactorPortfolio]) -> FactorPortfolio:
        t = time.perf_counter()
        strategy = make()
        results[name] = run(strategy, market, universe, config, fundamentals)
        decisions[name] = strategy.decisions
        stressed[name] = run(make(), market, universe, stressed_config, fundamentals)
        print(f"{name}: {time.perf_counter() - t:.0f}s", flush=True)
        return strategy

    backtest(INCUMBENT, FactorPortfolio)
    configs = configurations()
    order = [FIXED, *[k for k in configs if k != FIXED]]
    strategies: dict[str, FactorPortfolio] = {}
    for name in order:
        strategies[name] = backtest(
            name,
            lambda name=name: FactorPortfolio(  # type: ignore[misc]
                blend=configs[name], sleeves=sleeves, sleeve_version=SLEEVE_VERSION
            ),
        )

    # Ridge, from the fixed blend's month-end inputs and 21-session executable labels. The
    # first fit (January 2020) needs 36 labels ended by then, so the inputs at the month end
    # before the backtests start (December 2016) come from a short run of the fixed blend
    # that is not registered and decides nothing else.
    warm = FactorPortfolio(blend=configs[FIXED], sleeves=sleeves, sleeve_version=SLEEVE_VERSION)
    month_before = date(
        args.start.year - (args.start.month == 1), (args.start.month - 2) % 12 + 1, 1
    )
    run(warm, market, universe, replace(config, start=month_before, end=args.start), fundamentals)
    feats = {
        d: f for d, f in features_by_date(warm.decisions).items() if d < args.start
    } | features_by_date(decisions[FIXED])
    dates = sorted(feats)
    if not dates:
        raise SystemExit("the fixed blend made no month-end decisions")
    sessions = calendar.sessions(dates[0], args.end)
    periods = ch.label_periods(dates, sessions)
    lab = labels_between(
        market, universe, [periods[d] for d in dates if d in periods],
        {d: feats[d].keys() for d in periods},
    )  # fmt: skip
    label_end = {d: calendar.next_session(periods[d][1]) for d in periods}
    if tuple(FEATURES) != (INCUMBENT, *SLEEVES):
        raise SystemExit("ridge takes the incumbent and the four sleeves, in that order")
    fits_on: dict[date, ch.RidgeFit | None] = {}
    for d in dates:
        if d.month == 1 and all(f.year != d.year for f in fits_on):
            # Only labels read entirely from what was stored at the fit's close.
            at = calendar.session_close(d)
            known = {
                x: {
                    t: v
                    for t, v in lab.executable[x].items()
                    if known_at(market, universe, t, periods[x], at)
                }
                for x in lab.executable
                if x in label_end and label_end[x] <= d
            }
            fits_on[d] = ch.fit_ridge(d, dates, label_end, feats, known, FEATURES)
    fits = {d.year: f for d, f in fits_on.items()}

    def ridge(session: date, inputs: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
        fit = ch.in_force(fits_on, session)
        return fit.predict(features_of(inputs)) if fit is not None else {}

    strategies[RIDGE] = backtest(
        RIDGE,
        lambda: FactorPortfolio(
            combine=ridge, combine_name=RIDGE, combine_inputs=SLEEVES, sleeves=sleeves,
            sleeve_version=SLEEVE_VERSION,
        ),
    )  # fmt: skip

    # Check every result covers the development window session by session before anything
    # is registered, so a failed check leaves the registry untouched.
    dev = (args.dev_start, args.end)
    years = complete_years(*dev)
    net = {k: ch.window(ch.daily_returns(r), *dev) for k, r in results.items()}
    net_s = {k: ch.window(ch.daily_returns(r), *dev) for k, r in stressed.items()}
    expected = set(calendar.sessions(calendar.session_on_or_after(dev[0]), dev[1]))
    for k in results:
        ch.aligned(net[k], net[INCUMBENT])
        ch.aligned(net_s[k], net[INCUMBENT])
    if set(net[INCUMBENT]) != expected:
        raise SystemExit("the development window is not covered session by session")
    # Verdicts need all six development years; a shortened run is reported only.
    judged = full and years == list(range(DEV[0].year, DEV[1].year + 1))

    # Register every configuration before comparing any of them. A configuration already
    # recorded with exactly these results (an interrupted earlier run of the same code) is
    # verified and skipped; different results need a stated correction.
    version = code_version(REPO)
    registry = Registry(args.registry)
    rows_to_add: list[tuple[str, dict[str, Any], dict[str, float]]] = []
    for name in [*order, RIDGE]:
        extra = {"ridge": RIDGE_PROCEDURE} if name == RIDGE else {}
        cfg = trial_config(strategies[name], config, extra)
        metrics = {m: float(v) for m, v in performance(results[name]).metrics().items()}
        before = registry.latest_for(cfg)
        if before is not None and before.code_version == version and before.metrics == metrics:
            # An interrupted earlier run of the same code, with exactly these results.
            print(f"p12a-{name}: already recorded as trial {before.seq}", flush=True)
            continue
        if before is not None and not args.correcting:
            raise SystemExit(
                f"p12a-{name} is already trial {before.seq} with other results: nothing was "
                "recorded; rerun with --correcting and the reason"
            )
        rows_to_add.append((name, cfg, metrics))
    for name, cfg, metrics in rows_to_add:
        registry.record_run(f"p12a-{name}", cfg, metrics, version, correcting=args.correcting)
        registry = Registry(args.registry)
    trials, variance = registry.distinct_configs(), registry.sharpe_variance()

    rows: dict[str, dict[str, Any]] = {}
    for k in results:
        perf = performance(results[k], trials, variance)
        rows[k] = {
            "blend": configs.get(k, {RIDGE: 1.0} if k == RIDGE else {INCUMBENT: 1.0}),
            "dev_sharpe": ch.sharpe(net[k]),
            "dev_stressed_sharpe": ch.sharpe(net_s[k]),
            "dev_return": ch.total(net[k]),
            "years": ch.yearly_sharpe(net[k], years),
            "full_sharpe": perf.sharpe,
            "deflated_sharpe": perf.deflated_sharpe,
            "decisions": len(decisions[k]),
            "event_decisions": sum(1 for d in decisions[k] if d.note.startswith("event")),
        }

    def versus(k: str, base: str) -> tuple[ch.Versus, dict[str, Any]]:
        boot = ch.paired_bootstrap(ch.monthly(net[k]), ch.monthly(net[base]))
        paired = ch.paired_years(net[k], net[base], years)
        pnl = ch.paired_pnl_years(results[k].days, results[base].days, years)
        v = ch.Versus(
            sharpe_diff=rows[k]["dev_sharpe"] - rows[base]["dev_sharpe"],
            positive_years=sum(1 for x in pnl.values() if x > 0),
            stressed_paired_return=ch.total(net_s[k]) - ch.total(net_s[base]),
        )
        return v, {
            **vars(v),
            "boot_low": boot.low,
            "boot_high": boot.high,
            "boot_p_positive": boot.p_positive,
            "paired_years": paired,
            "paired_pnl_years": pnl,
        }

    vs: dict[str, ch.Versus] = {}
    for k in results:
        if k != INCUMBENT:
            vs[k], rows[k]["vs_incumbent"] = versus(k, INCUMBENT)
    ridge_vs_fixed, rows[RIDGE]["vs_fixed"] = versus(RIDGE, FIXED)

    # Rule A: incremental rank IC of each sleeve, month by month, against the
    # 21-session executable label.
    ic: dict[str, dict[str, Any]] = {}
    for s in SLEEVES:
        per_year: dict[int, list[float]] = defaultdict(list)
        for d in dates:
            if not dev[0] <= d <= dev[1] or d not in lab.executable:
                continue
            sleeve = {t: f[s] for t, f in feats[d].items() if s in f}
            inc = {t: f[INCUMBENT] for t, f in feats[d].items()}
            v = ch.incremental_ic(sleeve, inc, lab.executable[d])
            if v is not None:
                per_year[d.year].append(v)
        pooled_list = [v for vs_ in per_year.values() for v in vs_]
        pooled = statistics.fmean(pooled_list) if pooled_list else None
        by_year = {y: statistics.fmean(per_year[y]) if per_year[y] else None for y in years}
        ic[s] = {
            "pooled": pooled,
            "months": len(pooled_list),
            "years": by_year,
            "positive_years": sum(1 for v in by_year.values() if v is not None and v > 0),
            "blend_sharpe_diff": vs[f"{s}_blend"].sharpe_diff,
            "passes_A": judged and ch.rule_a(pooled, by_year, vs[f"{s}_blend"]),
        }

    fitted = [y for y in years if fits.get(y) is not None]
    rule_b = judged and ch.rule_b(len(fitted), len(years), ridge_vs_fixed)
    challenger = RIDGE if rule_b else FIXED
    rule_c = judged and ch.rule_c(
        vs[challenger], rows[challenger]["deflated_sharpe"], rows[INCUMBENT]["deflated_sharpe"]
    )

    data = {
        "trials": trials,
        "judged": judged,
        "code_version": version,
        "years": years,
        "rows": rows,
        "incremental_ic": ic,
        "ridge_fits": {
            str(y): None
            if f is None
            else {
                "alpha": f.alpha,
                "dates": f.dates,
                "beta": dict(zip(f.names, f.beta.tolist(), strict=True)),
            }
            for y, f in sorted(fits.items())
        },
        "rule_b": rule_b,
        "challenger": challenger,
        "rule_c": rule_c,
        "labels_dropped": lab.dropped,
        "drift_fill_rates": fill_rates(
            results["drift_alone"], drift, decisions["drift_alone"], universe
        ),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(
        json.dumps(data, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    args.out.write_text(render(data), encoding="utf-8")
    print(
        f"wrote {args.out}: "
        + (
            f"challenger {challenger}, rule C {'passed' if rule_c else 'failed'}; "
            if judged
            else "not judged; "
        )
        + f"{trials} configurations; {time.perf_counter() - t0:.0f}s",
        flush=True,
    )


def render(data: Mapping[str, Any]) -> str:
    rows = data["rows"]
    years = data["years"]
    n = len(years)
    judged = data.get("judged", True)

    def verdict(passed: bool, yes: str = "pass", no: str = "fail") -> str:
        return (yes if passed else no) if judged else "not judged"

    out = [
        "# P12a: the pre-declared improvement set",
        "",
        "Ten configurations fixed in the plan before any ran: four sleeves alone, four 75/25 "
        "blends with the incumbent, a fixed 50% incumbent and one-eighth-each blend, and one "
        "ridge procedure. All run 2017-2025 with the incumbent's days, costs and capital; "
        "the rules are judged on the six development years 2020-2025. 2023-2025 was already "
        "used to judge trial C and is not separate confirmation. Risk Factors stability was "
        "added after P11 measured it (Amendment 1).",
        "",
        f"Configurations ever tried, including these: **{data['trials']}**. Deflated Sharpes "
        "use all of them.",
        "",
        *(
            []
            if data.get("judged", True)
            else ["**A shortened run: reported only, no rule is judged.**", ""]
        ),
        "## Development years, net of costs",
        "",
        "| Configuration | Sharpe 2020-25 | vs incumbent | 90% paired interval | "
        "Years ahead (P&L) | Stress Sharpe | Return 2020-25 | Full-period Sharpe | Deflated |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for k, r in rows.items():
        v = r.get("vs_incumbent")
        out.append(
            f"| {k} | {r['dev_sharpe']:.2f} | "
            + (f"{fmt(v['sharpe_diff'])} | {v['boot_low']:+.2f} to {v['boot_high']:+.2f} | "
               f"{v['positive_years']}/{n} | " if v else "— | — | — | ")
            + f"{r['dev_stressed_sharpe']:.2f} | {r['dev_return']:+.1%} | "
            f"{r['full_sharpe']:.2f} | {r['deflated_sharpe']:.3f} |"
        )  # fmt: skip
    out += ["", "## Sharpe by year", "", "| Configuration | " + " | ".join(map(str, years)) + " |",
            "|---|" + "---|" * n]  # fmt: skip
    for k, r in rows.items():
        out.append(f"| {k} | " + " | ".join(f"{r['years'][y]:.2f}" for y in years) + " |")
    out += [
        "",
        "## Rule A: does a sleeve add something the incumbent lacks?",
        "",
        "Incremental rank IC: each month end, the sleeve's score residualised against the "
        "incumbent composite (fitted on every stock both score, before any label), against "
        "the executable 21-session return from the next open. A sleeve passes with a "
        "positive pooled IC, positive in at least four of six years, and a 75/25 blend at "
        "least +0.10 Sharpe ahead of the incumbent. Passing earns a place in the shadow "
        "test, nothing more.",
        "",
        "| Sleeve | Pooled IC | Months | "
        + " | ".join(map(str, years))
        + " | Blend vs incumbent | A |",
        "|---|---|---|" + "---|" * n + "---|---|",
    ]
    for s, v in data["incremental_ic"].items():
        out.append(
            f"| {s} | {fmt(v['pooled'], 4)} | {v['months']} | "
            + " | ".join(fmt(v["years"].get(y, v["years"].get(str(y))), 4) for y in years)
            + f" | {fmt(v['blend_sharpe_diff'])} | {verdict(v['passes_A'])} |"
        )
    vf = rows[RIDGE]["vs_fixed"]
    fitted = [y for y, f in data["ridge_fits"].items() if f]
    out += [
        "",
        "## Rule B: ridge against the fixed blend",
        "",
        f"Ridge fitted in {', '.join(fitted) or 'no year'}; a year without a fit holds no "
        f"positions. Sharpe difference against the fixed blend {fmt(vf['sharpe_diff'])} "
        f"(needs +0.15), paired years ahead {vf['positive_years']}/{n} (needs 4), paired "
        f"return under stress {vf['stressed_paired_return']:+.1%} (needs > 0), a fit in "
        f"every development year needed. **Rule B: {verdict(data['rule_b'], 'passes', 'fails')}.**",
        "",
        "## Rule C: one challenger",
        "",
    ]
    c = data["challenger"]
    vc = rows[c]["vs_incumbent"]
    outcome = (
        "not judged: a shortened run names no challenger."
        if not judged
        else "passes: the challenger goes to the prospective test (rule D). Nothing changes "
        "in live trading unless that 12-month test also passes and the author approves."
        if data["rule_c"]
        else "fails: no challenger advances, and the live strategy stays as it is."
    )
    out += [
        f"{'Challenger' if judged else 'Would-be challenger (not judged)'}: **{c}**. "
        f"Sharpe 2020-2025 {fmt(vc['sharpe_diff'])} against the "
        f"incumbent (needs +0.15); paired return under stress {vc['stressed_paired_return']:+.1%}"
        f" (needs > 0); deflated Sharpe {rows[c]['deflated_sharpe']:.3f} against the "
        f"incumbent's {rows[INCUMBENT]['deflated_sharpe']:.3f} (must be higher). "
        f"**Rule C {outcome}**",
        "",
        "## Notes",
        "",
        "- Implementation notes fixed before the run are in `praxis/quarters.py`, "
        "`praxis/signals/sleeves.py` and `praxis/research/challengers.py`.",
        "- Drift trades between monthly rebalances: the strategy decides again at each "
        "close where an event becomes usable or ends its 21-session hold, with every other "
        "input and the risk model held at the last month end. Configurations: "
        + ", ".join(f"{k} {r['event_decisions']}" for k, r in rows.items() if r["event_decisions"])
        + " event decisions.",
        "- Risk Factors stability was added after P11 measured it, as the only one of three "
        "registered text signals with t >= 2 (Amendment 1). Its results here carry that "
        "selection, and all three P11 trials count in every deflated Sharpe.",
        "- The cost stress is a second backtest of each configuration with 10 bp one-way "
        "trading cost and 100 bp a year borrow; it is a sensitivity check and not registered.",
        "- The interval is a 90% range of the challenger's monthly Sharpe minus the "
        "incumbent's, from 10,000 paired three-month block resamples with a fixed seed.",
        f"- Stock-periods left out of the executable labels for a corporate action at an "
        f"entry or exit open: {data['labels_dropped']}.",
        "",
        "## Drift: first-open fills by reaction quintile",
        "",
        "Orders sent at the close an event became usable (drift alone), filled or not at the "
        "next opening auction. Quintile 5 is the strongest reaction.",
        "",
        "| Quintile | Filled | Not filled | Fill rate |",
        "|---|---|---|---|",
    ]
    for q, (f, m) in sorted(data["drift_fill_rates"].items(), key=lambda x: int(x[0])):
        rate = f"{f / (f + m):.0%}" if f + m else "n/a"
        out.append(f"| {q} | {f} | {m} | {rate} |")
    out.append("")
    return "\n".join(out)


if __name__ == "__main__":
    main()
