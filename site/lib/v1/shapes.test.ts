import { describe, expect, it } from "vitest";
import { FLOOR, level, LOSS, PEAK, STONE } from "@/lib/pins/shapes";
import { factorShape, liveShape, monthShape, years } from "./shapes";

const monthly = [
  { month: "2020-01", ret: 0.01 },
  { month: "2020-02", ret: -0.02 },
  { month: "2021-01", ret: 0.05 },
  { month: "2021-02", ret: 0.0 },
];

describe("level", () => {
  it("is the size of a value, whatever its sign, with a stub for zero", () => {
    expect(level(0, 0.05)).toBe(FLOOR);
    expect(level(0.05, 0.05)).toBeCloseTo(PEAK);
    expect(level(-0.05, 0.05)).toBeCloseTo(PEAK);
    expect(level(-1, 0.05)).toBeCloseTo(PEAK); // clamped
    expect(level(0.025, 0.05)).toBeCloseTo(PEAK / 2);
  });
});

describe("monthShape", () => {
  const s = monthShape(monthly);
  it("has a block per month and year, with gaps between", () => {
    expect(s.cols).toBe(12 * 3 - 1);
    expect(s.rows).toBe(2 * 3 - 1);
    expect(s.height.length).toBe(s.cols * s.rows);
  });
  it("compounds each year", () => {
    const y = years(monthly);
    expect(y.map((v) => v.year)).toEqual(["2020", "2021"]);
    expect(y[0].ret).toBeCloseTo(1.01 * 0.98 - 1);
  });
  it("reads a month, and nothing in a gap or a month with no data", () => {
    expect(s.read?.(0, 0)).toBe("January 2020 · +1.00% · the year −1.02%");
    expect(s.read?.(3, 3)).toBe("February 2021 · 0.00% · the year +5.00%");
    expect(s.read?.(2, 0)).toBeNull(); // a gap
    expect(s.read?.(6, 0)).toBeNull(); // March: no data
  });
  it("tones a loss and lights the best year", () => {
    expect([...s.color!.slice(0, 3)].map((c) => +c.toFixed(2))).toEqual(STONE); // January 2020, a gain
    expect([...s.color!.slice(9, 12)].map((c) => +c.toFixed(2))).toEqual(LOSS); // February 2020
    expect(s.height[3]).toBeCloseTo(PEAK * 0.4); // 2% of a 5% scale
    expect(s.mask![3 * s.cols]).toBeCloseTo(0.6); // 2021, the best year
    expect(s.mask![0]).toBe(0);
    expect(s.labels?.some((l) => l.accent && l.text === "2021 +5.0%")).toBe(true);
  });
});

describe("factorShape", () => {
  const decay = {
    horizons: [1, 3],
    factors: [
      { factor: "momentum", ic: [-0.01, 0.02] },
      { factor: "gross_profitability", ic: [0.02, 0.04] },
    ],
  };
  const s = factorShape(decay, ["gross_profitability"]);
  it("puts one month at the front", () => {
    // the front row of blocks is the last two rows of pins
    expect(s.read?.(0, s.rows - 1)).toBe("Momentum · 1 month · rank IC −0.0100");
    expect(s.read?.(0, 0)).toBe("Momentum · 3 months · rank IC +0.0200");
  });
  it("lights the significant factor", () => {
    expect(s.mask![3]).toBeCloseTo(0.7);
    expect(s.mask![0]).toBe(0);
  });
});

describe("liveShape", () => {
  it("keeps small first moves small", () => {
    const s = liveShape(
      [
        { session: "2026-12-15", equity: 100_000 },
        { session: "2026-12-16", equity: 100_100 },
      ],
      100_000,
    );
    // +0.1% against a scale of at least 1%
    expect(s.height[3]).toBeCloseTo(PEAK * 0.1);
    expect(s.read?.(3, 0)).toBe("16 December 2026 · $100,100 · +0.10% since the start");
  });
});
