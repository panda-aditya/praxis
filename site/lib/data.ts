// The shape of data/site.json (scripts/load-data.mjs), declared so the page type-checks the
// same whatever the file holds: before the first close, the live record has no equity yet.
import raw from "@/data/site.json";

export type Session = {
  trade_session: string;
  orders: number;
  approved: number;
  sent: number;
  skipped: number;
  filled_symbols: number;
  reconciled: boolean;
  accepted: boolean;
  unexplained: number;
};

export type Live = {
  start: string | null;
  as_of: string | null;
  base_equity: number | null;
  equity: { session: string; equity: number }[];
  return: number | null;
  sessions: Session[];
  changes: { date: string; change: string }[];
  missing_equity: string[];
  paper: boolean;
};

export type Performance = {
  start: string;
  end: string;
  days: number;
  total_return: number;
  annual_return: number;
  annual_vol: number;
  sharpe: number;
  max_drawdown: number;
  annual_turnover: number;
  trading_costs: number;
  borrow_costs: number;
  trials: number;
  deflated_sharpe: number;
};

export type MarketMakingTotal = {
  days: number;
  quotes: number;
  filledQuotes: number;
  shares: number;
  spread: number;
  adverse: number;
  inventory: number;
  total: number;
};

export type OrderBook = {
  prediction: { k: number; models: { model: string; accuracy: number; macroF1: number }[] }[];
  stocks: { symbol: string; all: MarketMakingTotal; testBase: MarketMakingTotal; testSignal: MarketMakingTotal }[];
  splits: Record<string, string[]>;
  signalK: number;
  params: { lot: number; max_inventory: number; skew_ticks_per_lot: number; horizon_ns: number };
};

export type SiteData = {
  orderBook: OrderBook | null;
  live: Live;
  backtest: {
    strategy: string;
    performance: Performance;
    windows: { start: string; end: string; days: number; annual_return: number; sharpe: number }[];
    attribution: {
      periods: number;
      total: number;
      market: number;
      factors: Record<string, number>;
      specific: number;
      sectors: Record<string, number>;
    };
    exposures: {
      session: string;
      gross: number;
      net: number;
      beta: number;
      factors: Record<string, number>;
      sectors: Record<string, number>;
      names: number;
    } | null;
    capital: number | null;
    curve: { session: string; equity: number }[];
    byYear: { year: string; turnover: number; costs: number }[];
    /** each month's return, "2017-01" first */
    monthly: { month: string; ret: number }[];
  };
  trials: {
    rows: number;
    configurations: number;
    corrections: number;
    portfolios: { name: string; weighting: string; recordedAt: string; sharpe: number | null }[];
  };
  factors: { factor: string; periods: number; meanRankIc: number; t: number; spread: number }[];
  /** mean rank IC of each factor at each horizon, in months */
  decay: { horizons: number[]; factors: { factor: string; ic: number[] }[] };
};

export const data = raw as unknown as SiteData;
