// Gathers the site's figures before each build into data/site.json, from the files the
// rest of the repository commits: the live record (reports/live.json, written by
// jobs/export_live.py after each trading run), the backtest (reports/portfolio.json,
// written by jobs/portfolio_backtest.py) and the trial registry (registry/trials.jsonl).
// Nothing is computed here that those files do not already hold, except picking the
// latest row of each registered configuration, thinning the daily backtest curve, and
// reading each month's return off that curve. The factors' decay by horizon is read from
// the factor report (reports/factors.md, written by jobs/factor_report.py).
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
const factorReport = read("reports/factors.md");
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

// Each month's return: the last close of the month over the last close of the month before
// (the starting capital for the first month).
const monthly = [];
{
  let prev = backtest.trial_config?.capital ?? days[0]?.equity;
  let month = null,
    last = null;
  for (const d of days) {
    const m = d.session.slice(0, 7);
    if (month !== null && m !== month) {
      monthly.push({ month, ret: last / prev - 1 });
      prev = last;
    }
    month = m;
    last = d.equity;
  }
  if (month !== null) monthly.push({ month, ret: last / prev - 1 });
}

// The factor report's decay table: mean rank IC at each horizon in months.
const decay = { horizons: [], factors: [] };
{
  const lines = factorReport.split("\n");
  const at = lines.findIndex((l) => l.startsWith("## Decay"));
  if (at >= 0) {
    // the table is the run of "|" lines straight after the heading
    let i = at + 1;
    while (i < lines.length && !lines[i].startsWith("|")) i++;
    const rowsIn = [];
    while (i < lines.length && lines[i].startsWith("|")) rowsIn.push(lines[i++]);
    const cells = (l) => l.split("|").slice(1, -1).map((c) => c.trim());
    decay.horizons = cells(rowsIn[0]).slice(1).map((h) => parseInt(h, 10));
    for (const l of rowsIn.slice(2)) {
      const [factor, ...ics] = cells(l);
      decay.factors.push({ factor, ic: ics.map(Number) });
    }
  }
  if (!decay.factors.length) {
    console.error("load-data: reports/factors.md has no decay table");
    process.exit(1);
  }
}

// Track 2: the order-book models on the test days (reports/deeplob.json, written by
// jobs/deeplob.py) and the market maker on every day (reports/market_making.json, written
// by jobs/market_making.py). Both are required: the site is not built without them.
// Totals are sums over the days in those files; nothing else is computed.
const required = (rel) => {
  try {
    return JSON.parse(readFileSync(path.join(repo, rel), "utf-8"));
  } catch (e) {
    console.error(`load-data: ${rel} is missing or unreadable (${e.message})`);
    process.exit(1);
  }
};
const deeplob = required("reports/deeplob.json");
const mm = required("reports/market_making.json");
let orderBook = null;
{
  const models = ["majority", "logistic", "boosted_trees", "deeplob"];
  const prediction = Object.entries(deeplob.horizons).map(([k, h]) => {
    const stocks = Object.values(h.test);
    const mean = (m, f) => stocks.reduce((a, s) => a + s[m][f], 0) / stocks.length;
    return {
      k: Number(k),
      models: models.map((m) => ({ model: m, accuracy: mean(m, "accuracy"), macroF1: mean(m, "macro_f1") })),
    };
  });
  const sum = (rows, key) => rows.reduce((a, r) => a + (r[key] ?? 0), 0);
  const total = (rows) => ({
    days: rows.length,
    quotes: sum(rows, "quotes"),
    filledQuotes: sum(rows, "filled_quotes"),
    shares: sum(rows, "shares_filled"),
    spread: sum(rows, "pnl_spread"),
    adverse: sum(rows, "pnl_adverse"),
    inventory: sum(rows, "pnl_inventory"),
    total: sum(rows, "pnl_total"),
  });
  const stocks = Object.entries(mm.stocks).map(([symbol, byDay]) => {
    const days_ = Object.values(byDay);
    const test = days_.filter((d) => d.signal);
    return {
      symbol,
      all: total(days_.map((d) => d.base)),
      testBase: total(test.map((d) => d.base)),
      testSignal: total(test.map((d) => d.signal)),
    };
  });
  const splits = {};
  for (const [d, s] of Object.entries(mm.days)) (splits[s] ??= []).push(d);
  orderBook = { prediction, stocks, splits, signalK: mm.signal_k, params: mm.params };
}

const data = {
  orderBook,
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
    monthly,
  },
  trials: {
    rows: rows.length,
    configurations: configs.length,
    corrections: rows.filter((r) => r.corrects).length,
    portfolios,
  },
  factors,
  decay,
};

mkdirSync(path.join(site, "data"), { recursive: true });
writeFileSync(path.join(site, "data", "site.json"), JSON.stringify(data, null, 1) + "\n");
console.log(
  `data/site.json: live from ${live.start}, ${live.equity.length} closes; backtest ${curve.length} points; ` +
    `${rows.length} registry rows, ${configs.length} configurations`,
);
