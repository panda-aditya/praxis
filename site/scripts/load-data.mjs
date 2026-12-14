// Gathers the site's figures before each build into data/site.json, from the files the
// rest of the repository commits: the live record (reports/live.json, written by
// jobs/export_live.py after each trading run), the backtest (reports/portfolio.json,
// written by jobs/portfolio_backtest.py) and the trial registry (registry/trials.jsonl).
// Nothing is computed here that those files do not already hold, except picking the
// latest row of each registered configuration and thinning the daily backtest curve.
//   node scripts/load-data.mjs
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const site = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repo = path.resolve(site, "..");
const read = (rel) => {
  try {
    return readFileSync(path.join(repo, rel), "utf-8");
  } catch {
    const how = {
      "reports/live.json": "uv run python jobs/export_live.py (or --no-broker without the paper keys)",
      "reports/portfolio.json": "uv run python jobs/portfolio_backtest.py",
    }[rel];
    console.error(`load-data: ${rel} is missing${how ? `; write it with: ${how}` : ""}`);
    process.exit(1);
  }
};

const live = JSON.parse(read("reports/live.json"));
const backtest = JSON.parse(read("reports/portfolio.json"));
const rows = read("registry/trials.jsonl")
  .split("\n")
  .filter((l) => l.trim())
  .map((l) => JSON.parse(l));

// The latest row of each configuration: a correction replaces the row it corrects.
const latest = new Map();
for (const r of rows) latest.set(r.config_hash, r);
const configs = [...latest.values()];

const factors = configs
  .filter((r) => r.config.kind === "factor_ic")
  .map((r) => ({
    factor: r.config.factor,
    periods: r.metrics.periods,
    meanRankIc: r.metrics.mean_rank_ic,
    t: r.metrics.rank_ic_t,
    spread: r.metrics.spread,
  }));

const portfolios = configs
  .filter((r) => r.config.kind !== "factor_ic")
  .map((r) => ({
    name: r.name,
    weighting: r.config.weighting ?? "equal",
    recordedAt: r.recorded_at,
    sharpe: r.metrics.annual_sharpe ?? null,
  }));

// The daily curve, thinned to every fifth session (the last one always kept).
const days = backtest.days;
const curve = days
  .filter((_, i) => i % 5 === 0 || i === days.length - 1)
  .map((d) => ({ session: d.session, equity: d.equity }));
const years = new Map();
for (const d of days) {
  const y = d.session.slice(0, 4);
  const a = years.get(y) ?? { year: y, traded: 0, costs: 0, equity: 0, n: 0 };
  a.traded += d.traded;
  a.costs += d.costs;
  a.equity += d.equity;
  a.n += 1;
  years.set(y, a);
}
const byYear = [...years.values()].map((a) => ({
  year: a.year,
  turnover: a.traded / (a.equity / a.n),
  costs: a.costs,
}));

const data = {
  live,
  backtest: {
    strategy: backtest.strategy,
    performance: backtest.performance,
    windows: backtest.windows,
    attribution: backtest.attribution,
    exposures: backtest.exposures,
    capital: backtest.trial_config?.capital ?? null,
    curve,
    byYear,
  },
  trials: {
    rows: rows.length,
    configurations: configs.length,
    corrections: rows.filter((r) => r.corrects).length,
    portfolios,
  },
  factors,
};

mkdirSync(path.join(site, "data"), { recursive: true });
writeFileSync(path.join(site, "data", "site.json"), JSON.stringify(data, null, 1) + "\n");
console.log(
  `data/site.json: live from ${live.start}, ${live.equity.length} closes; backtest ${curve.length} points; ` +
    `${rows.length} registry rows, ${configs.length} configurations`,
);
