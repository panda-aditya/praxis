/**
 * lib/pins/shapes.ts
 *
 * The report's figures as grids of pins: pure functions from the site's numbers to pin heights, the pins in the
 * accent, labels, and what the cursor reads at each pin. lib/pins/engine.ts draws them. Kept free of three.js and
 * the DOM, so they are cheap to test (shapes.test.ts).
 *
 * Every chart here reads the same way: a block's height is the size of a value, and its tone says which way it
 * went: the field's own greys for the predicted way, Fulcrum's muted blue-grey for the other way. No red or
 * green. Each value is a block of pins with a gap around it, so it reads as one thing.
 */

import { type FlowYears, type Hypothesis, type Power, WINDOW } from "@/lib/data";
import { bp, day, money } from "@/lib/format";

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
/** The tone of a value that went the other way: Fulcrum's ask colour, sRGB. */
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

const VIEW: PinView = { azimuth: -0.38, elevation: 0.62, turn: 0.9, height: PEAK, lookY: 0.2 };

/* ---------- how much the funds must trade ---------- */

/**
 * One block per traded ETF and year-end, for a 1% move of its index: the ETFs across, the latest date at the
 * front. The ETF with the most forced trading is in the accent.
 */
export function flowShape(flow: FlowYears[], narrow = false): PinShape {
  const dates = flow[0].dates.map((d) => d.date);
  const g = new Blocks(flow.length, dates.length, 2);
  const max = Math.max(...flow.flatMap((f) => f.dates.map((d) => d.musd)), 1e-9);
  const most = flow.reduce((a, b) => (b.dates.at(-1)!.musd > a.dates.at(-1)!.musd ? b : a), flow[0]);
  flow.forEach((f, x) => f.dates.forEach((d, y) => g.fill(x, y, d.musd, max, f === most ? 0.7 : 0)));
  const labels: PinLabel[] = flow.map((f, x) => ({
    text: f.symbol, i: g.mid(x), j: g.rows + 0.6, y: 0.05, accent: f === most, minor: f !== most,
  })); // fmt: skip
  dates.forEach((d, y) => {
    if (y === 0 || y === dates.length - 1 || (!narrow && y % 2 === 0))
      labels.push({ text: d.slice(0, 4), i: -1.8, j: g.mid(y), y: 0.05, minor: true });
  });
  return {
    ...g.shape(),
    labels,
    light: 2.2,
    view: { ...VIEW, fit: narrow ? 1.35 : 1.1 },
    read: (i, j) => {
      const b = g.at(i, j);
      if (!b) return null;
      const d = flow[b.x].dates[b.y];
      return `${flow[b.x].symbol} · ${day(d.date)} · ${money(d.musd)} for a 1% move`;
    },
  };
}

/* ---------- the estimate, year by year ---------- */

/**
 * One block per hypothesis and year: the years across, the last half hour at the front. A block's height is the
 * size of that year's estimate; grey went the predicted way, blue-grey the other way. The holdout years are in the
 * accent when they went the predicted way.
 */
export function yearShape(hypotheses: Hypothesis[], narrow = false): PinShape {
  const ys = hypotheses[0].years;
  const g = new Blocks(ys.length, hypotheses.length, 2);
  const max = Math.max(...hypotheses.flatMap((h) => h.years.map((y) => Math.abs(y.effect))), 1e-9);
  const row = (h: number) => hypotheses.length - 1 - h;
  hypotheses.forEach((h, k) =>
    h.years.forEach((y, x) => {
      const right = y.effect * h.predicted;
      g.fill(x, row(k), right, max, y.period === "holdout" && right > 0 ? 0.7 : 0);
    }),
  );
  const labels: PinLabel[] = ys
    .map((y, x) => ({ text: y.year, i: g.mid(x), j: g.rows + 0.6, y: 0.05,
                      accent: y.period === "holdout", minor: y.period !== "holdout" })) // fmt: skip
    .filter((_, x) => !narrow || x === 0 || x === ys.length - 1 || ys[x].year === "2020");
  if (!narrow)
    hypotheses.forEach((h, k) =>
      labels.push({ text: WINDOW[h.name], i: g.cols + 4.6, j: g.mid(row(k)), y: 0.05, minor: true }),
    );
  return {
    ...g.shape(),
    labels,
    light: 2.2,
    view: { ...VIEW, azimuth: -0.3, elevation: 0.55, fit: narrow ? 1.3 : 1.15 },
    read: (i, j) => {
      const b = g.at(i, j);
      if (!b) return null;
      const h = hypotheses[row(b.y)],
        y = h.years[b.x];
      return `${WINDOW[h.name]} · ${y.year} · ${bp(y.effect)} · ${y.effect * h.predicted > 0 ? "as predicted" : "the other way"}`;
    },
  };
}

/* ---------- what the test could have found ---------- */

/**
 * One block per hypothesis and size of a true effect: the sizes across, the last half hour at the front. A full
 * block is 100% of simulations passing. The size the plan asked about, 2 bp, is in the accent.
 */
export function powerShape(power: Power[], narrow = false): PinShape {
  const sizes = power[0].effects.map((e) => e.effect);
  const g = new Blocks(sizes.length, power.length, narrow ? 2 : 3);
  const row = (h: number) => power.length - 1 - h;
  power.forEach((p, k) => p.effects.forEach((e, x) => g.fill(x, row(k), e.passes, 1, e.effect === 2 ? 0.7 : 0)));
  const labels: PinLabel[] = sizes.map((s, x) => ({
    text: `${s} bp`, i: g.mid(x), j: g.rows + 0.6, y: 0.05, accent: s === 2, minor: s !== 2,
  })); // fmt: skip
  if (!narrow)
    power.forEach((p, k) =>
      labels.push({ text: WINDOW[p.name], i: g.cols + 3.4, j: g.mid(row(k)), y: 0.05, minor: true }),
    );
  return {
    ...g.shape(),
    labels,
    light: 2.2,
    view: { ...VIEW, azimuth: -0.3, fit: narrow ? 1.3 : 1.2 },
    read: (i, j) => {
      const b = g.at(i, j);
      if (!b) return null;
      const p = power[row(b.y)],
        e = p.effects[b.x];
      return `${WINDOW[p.name]} · a true ${e.effect} bp effect · found ${Math.round(e.passes * 100)}% of the time`;
    },
  };
}
