/**
 * lib/v1/shapes.ts
 *
 * Version 1's figures as grids of pins: the backtest month by month, the factors by horizon and the live record.
 * They are built from the same blocks as the current figures (lib/pins/shapes.ts).
 */

import { Blocks, PEAK, type PinLabel, type PinShape } from "@/lib/pins/shapes";
import { day, factorName, num, pct, usd } from "@/lib/format";

const MONTHS = ["J", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D"];
const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
  "October", "November", "December"];

export interface Year {
  year: string;
  /** the year's return, compounded from its months */
  ret: number;
}

/** Each year's compounded return, in order. */
export function years(monthly: { month: string; ret: number }[]): Year[] {
  const out = new Map<string, number>();
  for (const m of monthly) {
    const y = m.month.slice(0, 4);
    out.set(y, (out.get(y) ?? 1) * (1 + m.ret));
  }
  return [...out].map(([year, g]) => ({ year, ret: g - 1 }));
}

/* ---------- the backtest, month by month ---------- */

/**
 * One block per month: January to December across, the first year at the back and the last at the front. The
 * year that made the most is in the accent.
 */
export function monthShape(monthly: { month: string; ret: number }[], narrow = false): PinShape {
  const ys = years(monthly);
  const g = new Blocks(12, ys.length, 2);
  const max = Math.max(...monthly.map((m) => Math.abs(m.ret)), 1e-9);
  const best = ys.reduce((a, b) => (b.ret > a.ret ? b : a), ys[0]);
  const byKey = new Map(monthly.map((m) => [m.month, m.ret]));
  ys.forEach((y, k) => {
    for (let mo = 0; mo < 12; mo++) {
      const r = byKey.get(`${y.year}-${String(mo + 1).padStart(2, "0")}`);
      if (r !== undefined) g.fill(mo, k, r, max, y.year === best?.year ? 0.6 : 0);
    }
  });
  const labels: PinLabel[] = [];
  MONTHS.forEach((t, mo) => {
    if (!narrow || mo % 3 === 0) labels.push({ text: t, i: g.mid(mo), j: g.rows + 0.6, y: 0.05, minor: true });
  });
  ys.forEach((y, k) => {
    const accent = y.year === best?.year;
    if (!narrow || accent || k === 0 || k === ys.length - 1)
      labels.push(accent ? { text: `${y.year} ${pct(y.ret, 1)}`, i: narrow ? -1.8 : g.cols + 0.6, j: g.mid(k), y: 0.05, accent: true }
        : { text: y.year, i: -1.8, j: g.mid(k), y: 0.05, minor: true }); // fmt: skip
  });
  return {
    ...g.shape(),
    labels,
    light: 2.2,
    view: { azimuth: -0.42, elevation: 0.66, turn: 0.9, height: PEAK, lookY: 0.2, fit: narrow ? 1.3 : 1.12 },
    read: (i, j) => {
      const b = g.at(i, j);
      if (!b) return null;
      const y = ys[b.y];
      const r = byKey.get(`${y.year}-${String(b.x + 1).padStart(2, "0")}`);
      if (r === undefined) return null;
      return `${MONTH_NAMES[b.x]} ${y.year} · ${pct(r)} · the year ${pct(y.ret)}`;
    },
  };
}

/* ---------- the factors, by horizon ---------- */

const SHORT: Record<string, string> = {
  momentum: "Momentum",
  reversal: "Reversal",
  earnings_yield: "Earnings yield",
  book_to_price: "Book/price",
  gross_profitability: "Gross profit",
  low_accruals: "Low accruals",
  low_leverage: "Low leverage",
  low_volatility: "Low vol",
};

/**
 * One block per factor and horizon: the factors across, one month at the front to twelve at the back. A block's
 * height is the factor's mean rank IC at that horizon. The factors in `accent` (those whose one-month IC has a
 * t-statistic of 2 or more) are in the accent.
 */
export function factorShape(
  decay: { horizons: number[]; factors: { factor: string; ic: number[] }[] },
  accent: string[],
  narrow = false,
): PinShape {
  const F = decay.factors,
    H = decay.horizons;
  const g = new Blocks(F.length, H.length, 2);
  const max = Math.max(...F.flatMap((f) => f.ic.map(Math.abs)), 1e-9);
  // the front row is the shortest horizon
  const row = (h: number) => H.length - 1 - h;
  F.forEach((f, x) => f.ic.forEach((v, h) => g.fill(x, row(h), v, max, accent.includes(f.factor) ? 0.7 : 0)));
  const labels: PinLabel[] = [];
  F.forEach((f, x) => {
    const on = accent.includes(f.factor);
    if (!narrow || on)
      labels.push({ text: SHORT[f.factor] ?? factorName(f.factor), i: g.mid(x), j: g.rows + 0.6 + (x % 2) * 2.2,
                    y: 0.05, minor: !on, accent: on }); // fmt: skip
  });
  H.forEach((h, k) => labels.push({ text: `${h} mo`, i: -1.8, j: g.mid(row(k)), y: 0.05, minor: true }));
  return {
    ...g.shape(),
    labels,
    light: 2.2,
    view: { azimuth: -0.38, elevation: 0.62, turn: 0.9, height: PEAK, lookY: 0.2, fit: narrow ? 1.35 : 1.32 },
    read: (i, j) => {
      const b = g.at(i, j);
      if (!b) return null;
      const f = F[b.x],
        h = H.length - 1 - b.y;
      const months = H[h] === 1 ? "1 month" : `${H[h]} months`;
      return `${factorName(f.factor)} · ${months} · rank IC ${num(f.ic[h], 4)}`;
    },
  };
}

/* ---------- the live record ---------- */

/**
 * One block per close since the start: its height is the change from the starting equity, against the glass.
 * The latest close is in the accent. The scale never shows less than ±1%, so the first days' small moves are not
 * blown up into cliffs.
 */
export function liveShape(points: { session: string; equity: number }[], base: number): PinShape {
  const g = new Blocks(points.length, 1, 2);
  const change = points.map((p) => p.equity / base - 1);
  const max = Math.max(0.01, ...change.map(Math.abs));
  change.forEach((c, x) => g.fill(x, 0, c, max, x === points.length - 1 ? 0.7 : 0));
  const last = points.length - 1;
  const labels: PinLabel[] = [
    { text: pct(change[last]), i: g.mid(last) - 2.5, j: g.rows + 0.7, y: 0.05, accent: true },
  ];
  if (points.length > 2) labels.push({ text: "Start", i: g.mid(0), j: g.rows + 0.7, y: 0.05, minor: true });
  return {
    ...g.shape(),
    labels,
    light: 2.2,
    view: { azimuth: -0.3, elevation: 0.5, turn: 0.8, height: PEAK, lookY: 0.3, fit: Math.max(1.2, 6 / points.length) },
    read: (i, j) => {
      const b = g.at(i, j);
      if (!b) return null;
      const p = points[b.x];
      return `${day(p.session)} · ${usd(p.equity)} · ${pct(change[b.x])} since the start`;
    },
  };
}
