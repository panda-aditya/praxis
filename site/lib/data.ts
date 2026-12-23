// The figures the page shows, gathered by scripts/load-data.mjs before each build.
import json from "../data/site.json";

export type Name = "H1" | "H2-open" | "H2-close";
export type Period = "development" | "holdout";

export interface Estimate {
  /** basis points, with its 95% interval */
  effect: number;
  low: number;
  high: number;
  p: number;
  rows: number;
  days: number;
}

export interface Hypothesis {
  name: Name;
  predicted: number;
  level: number;
  passed: boolean;
  yearsAgreeing: number;
  samples: { sample: string; placebo: boolean; development: Estimate; holdout: Estimate }[];
  years: { year: string; period: Period; effect: number }[];
}

export interface FlowYears {
  symbol: string;
  /** millions of dollars for a 1% move of the index */
  dates: { date: string; musd: number }[];
}

export interface Fund {
  fund: string;
  traded: string;
  index: string;
  leverage: number;
  musd: number;
}

export interface Power {
  name: Name;
  effects: { effect: number; significant: number; passes: number }[];
}

export interface SiteData {
  specification: string;
  code: Record<Period, string>;
  holdoutPeriod: [string, string];
  hypotheses: Hypothesis[];
  earlier: Estimate;
  power: Power[];
  costs: { symbol: string; years: { year: string; bp: number }[] }[];
  flow: { session: string; byYear: FlowYears[]; funds: Fund[] };
  proshares: number;
  registry: {
    rows: number;
    corrections: number;
    entries: { seq: number; name: string; at: string; code: string; corrects: number | null }[];
  };
  v1: { sharpe: number; deflated: number };
}

export const data = json as unknown as SiteData;

export const WINDOW: Record<Name, string> = {
  H1: "Last half hour",
  "H2-open": "Close to next open",
  "H2-close": "Close to next close",
};
export const IDEA: Record<Name, string> = {
  H1: "Forced buying pushes the price further the way the day went.",
  "H2-open": "The push wears off overnight.",
  "H2-close": "The push wears off by the next close.",
};
