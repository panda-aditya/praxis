// Gathers the site's figures before each build into data/site.json, from the results files the rest of the
// repository commits: the signal test, the holdout, the power check, the measured costs, the fund data and
// the trial registry. Nothing is estimated here. The only arithmetic is a change of units: a year's
// coefficient is put in basis points with the same factor its period's own estimate uses.
// Version 1's page has its own figures: scripts/load-v1.mjs, run at the end.
//   node scripts/load-data.mjs
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const site = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repo = path.resolve(site, "..");
const read = (rel) => {
  try {
    return readFileSync(path.join(repo, rel), "utf-8");
  } catch (e) {
    console.error(`load-data: ${rel} is missing or unreadable (${e.message})`);
    process.exit(1);
  }
};
const json = (rel) => JSON.parse(read(rel));

const development = json("reports/signal_test.json");
const holdout = json("reports/holdout.json");
const power = json("reports/power.json");
const costs = json("reports/costs.json");
const funds = json("reports/fund_data.json");
const earlier = json("reports/earlier.json");
const v1 = json("archive/v1/reports/portfolio.json");
const rows = read("registry/flow_trials.jsonl")
  .split("\n")
  .filter((l) => l.trim())
  .map((l) => JSON.parse(l));

if (development.specification !== holdout.specification || development.specification !== power.specification) {
  console.error("load-data: the results come from different specifications");
  process.exit(1);
}

const estimate = (e) => ({
  effect: e.effect_bp,
  low: e.effect_bp - 1.96 * e.effect_se_bp,
  high: e.effect_bp + 1.96 * e.effect_se_bp,
  p: e.p,
  rows: e.rows,
  days: e.days,
});
const byYear = (e, period) =>
  Object.entries(e.by_year).map(([year, c]) => ({ year, period, effect: (c * e.effect_bp) / e.c }));

const hypotheses = Object.entries(development.hypotheses).map(([name, d]) => {
  const h = holdout.hypotheses[name];
  const kinds = (r) => ({ primary: r.real, ...r.placebos, ...r.beside });
  const [a, b] = [kinds(d), kinds(h)];
  return {
    name,
    predicted: d.predicted_sign,
    level: d.level,
    passed: d.verdict.passed,
    yearsAgreeing: d.verdict.years_agreeing,
    samples: Object.keys(a).map((s) => ({
      sample: s,
      placebo: s in d.placebos,
      development: estimate(a[s]),
      holdout: estimate(b[s]),
    })),
    years: [...byYear(d.real, "development"), ...byYear(h.real, "holdout")],
  };
});

const data = {
  specification: development.specification,
  code: { development: development.code, holdout: holdout.code },
  holdoutPeriod: holdout.period,
  hypotheses,
  earlier: estimate(earlier.estimate),
  power: Object.entries(power.power).map(([name, p]) => ({
    name,
    effects: p.map((x) => ({ effect: x.effect_bp, significant: x.significant, passes: x.g1 })),
  })),
  costs: Object.entries(costs.round_trip_bp).map(([symbol, y]) => ({
    symbol,
    years: Object.entries(y).map(([year, bp]) => ({ year, bp })),
  })),
  flow: {
    session: funds.flow_by_fund.session,
    byYear: Object.entries(funds.flow_per_1pct_musd).map(([symbol, d]) => ({
      symbol,
      dates: Object.entries(d).map(([date, musd]) => ({ date, musd })),
    })),
    funds: funds.flow_by_fund.funds,
  },
  proshares: Object.keys(funds.proshares).length,
  registry: {
    rows: rows.length,
    corrections: rows.filter((r) => r.corrects !== null).length,
    entries: rows.map((r) => ({ seq: r.seq, name: r.name, at: r.recorded_at, code: r.code_version, corrects: r.corrects })),
  },
  v1: { sharpe: v1.performance.sharpe, deflated: v1.performance.deflated_sharpe },
};

mkdirSync(path.join(site, "data"), { recursive: true });
writeFileSync(path.join(site, "data", "site.json"), JSON.stringify(data, null, 1) + "\n");
console.log(`data/site.json: ${hypotheses.length} hypotheses, ${data.flow.funds.length} funds, ${rows.length} registry rows`);
await import("./load-v1.mjs");
