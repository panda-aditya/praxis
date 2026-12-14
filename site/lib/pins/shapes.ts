/**
 * lib/pins/shapes.ts
 *
 * The report's figures as grids of pins: pure functions from the site's numbers to pin heights, the pins in the
 * accent, labels, and what the cursor reads at each pin. lib/pins/engine.ts draws them. Kept free of three.js and
 * the DOM, so they are cheap to test (shapes.test.ts).
 *
 * Every chart here reads the same way: a block's height is the size of a value, and its tone says which way it
 * went: the field's own greys for a gain (or a factor that ranked returns the right way), Fulcrum's muted
 * blue-grey for a loss. No red or green. Each value is a block of pins with a gap around it, so it reads as one
 * thing. One block, row or column is in the accent: the one the section's text is about.
 */

import { day, factorName, num, pct, usd } from "@/lib/format";

export interface PinView {
  /** turn around the vertical axis, radians; 0 looks straight down the rows */
  azimuth: number;
  /** angle above the floor, radians */
  elevation: number;
  /** how far a drag may turn the view either side, radians */
  turn?: number;
  fov?: number;
  /** >1 stands further back */
  fit?: number;
  /** the tallest pin the view should allow for, world units */
  height?: number;
  /** where the camera looks, as a share of `height` */
  lookY?: number;
  panX?: number;
  panZ?: number;
}

export interface PinLabel {
  text: string;
  /** column and row the label sits on (fractions allowed) */
  i: number;
  j: number;
  /** height in world units; default: just above that pin */
  y?: number;
  accent?: boolean;
  minor?: boolean;
}

export interface PinShape {
  cols: number;
  rows: number;
  /** per pin, row by row: height in world units (a pin is one unit apart from the next) */
  height: Float32Array;
  /** per pin, sRGB 0..1; -1 leaves the pin in the field's own greys */
  color?: Float32Array;
  /** per pin, 0..1: how much of the accent it takes */
  mask?: Float32Array;
  /** pins coloured all the way down (blocks of colour) rather than rising from dark metal to a coloured top */
  solid?: boolean;
  /** a level plane */
  plane?: { y: number; cols?: number; rows?: number } | null;
  labels?: PinLabel[];
  read?: (i: number, j: number) => string | null;
  view: PinView;
  /** radius of the cursor's light, in pins */
  light?: number;
  /** move to the new heights at once (a live chart), rather than sweeping across */
  quick?: boolean;
}

/** The tallest block: the largest value shown. */
export const PEAK = 2.6;
/** A zero still shows as a stub, so the grid stays whole. */
export const FLOOR = 0.12;
/** The tone of a loss: Fulcrum's ask colour, sRGB. */
export const LOSS = [0.49, 0.58, 0.66];

/** A value's height: its size against `max`, the largest size shown, which reaches PEAK. */
export function level(v: number, max: number): number {
  const s = max > 0 ? Math.abs(v) / max : 0;
  return Math.max(FLOOR, PEAK * Math.min(1, s));
}

/** A grid of blocks: `n` across and `m` deep, each `b` pins square with one empty pin between them. */
class Blocks {
  readonly cols: number;
  readonly rows: number;
  readonly height: Float32Array;
  readonly mask: Float32Array;
  readonly color: Float32Array;
  constructor(
    readonly n: number,
    readonly m: number,
    readonly b: number,
  ) {
    this.cols = n * (b + 1) - 1;
    this.rows = m * (b + 1) - 1;
    this.height = new Float32Array(this.cols * this.rows);
    this.mask = new Float32Array(this.cols * this.rows);
    this.color = new Float32Array(this.cols * this.rows * 3).fill(-1);
  }
  /** the block under pin (i, j), or null in a gap */
  at(i: number, j: number): { x: number; y: number } | null {
    const p = this.b + 1;
    if (i < 0 || j < 0 || i >= this.cols || j >= this.rows || i % p === this.b || j % p === this.b) return null;
    return { x: Math.floor(i / p), y: Math.floor(j / p) };
  }
  /** the middle of block x across, or y deep, in pins */
  mid(k: number): number {
    return k * (this.b + 1) + (this.b - 1) / 2;
  }
  /** one value's block: its height from its size, its tone from its sign */
  fill(x: number, y: number, v: number, max: number, mask = 0): void {
    const p = this.b + 1;
    for (let dj = 0; dj < this.b; dj++)
      for (let di = 0; di < this.b; di++) {
        const id = (y * p + dj) * this.cols + x * p + di;
        this.height[id] = level(v, max);
        this.mask[id] = mask;
        if (v < 0) this.color.set(LOSS, id * 3);
      }
  }
  /** what every shape built on blocks hands the engine */
  shape(): Pick<PinShape, "cols" | "rows" | "height" | "mask" | "color"> {
    return { cols: this.cols, rows: this.rows, height: this.height, mask: this.mask, color: this.color };
  }
}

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
      labels.push({ text: SHORT[f.factor] ?? factorName(f.factor), i: g.mid(x), j: g.rows + 0.6 + (x % 2) * 1.1,
                    y: 0.05, minor: !on, accent: on }); // fmt: skip
  });
  H.forEach((h, k) => labels.push({ text: `${h} mo`, i: -1.8, j: g.mid(row(k)), y: 0.05, minor: true }));
  return {
    ...g.shape(),
    labels,
    light: 2.2,
    view: { azimuth: -0.38, elevation: 0.62, turn: 0.9, height: PEAK, lookY: 0.2, fit: narrow ? 1.35 : 1.15 },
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
    { text: `${day(points[last].session)} ${pct(change[last])}`, i: g.mid(last), j: g.rows + 0.7, y: 0.05, accent: true },
  ];
  if (points.length > 2) labels.push({ text: day(points[0].session), i: g.mid(0), j: g.rows + 0.7, y: 0.05, minor: true });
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
