import { describe, expect, it } from "vitest";
import { data, type Hypothesis } from "@/lib/data";
import { FLOOR, flowShape, level, LOSS, PEAK, powerShape, yearShape } from "./shapes";

const near = (a: ArrayLike<number>) => Array.from(a, (c) => +c.toFixed(2));

describe("level", () => {
  it("is the size of a value, whatever its sign, with a stub for zero", () => {
    expect(level(0, 5)).toBe(FLOOR);
    expect(level(5, 5)).toBeCloseTo(PEAK);
    expect(level(-5, 5)).toBeCloseTo(PEAK);
    expect(level(-9, 5)).toBeCloseTo(PEAK); // clamped
    expect(level(2.5, 5)).toBeCloseTo(PEAK / 2);
  });
});

describe("flowShape", () => {
  const s = flowShape([
    { symbol: "QQQ", dates: [{ date: "2016-12-30", musd: 100 }, { date: "2017-12-29", musd: 1000 }] },
    { symbol: "SPY", dates: [{ date: "2016-12-30", musd: 200 }, { date: "2017-12-29", musd: 300 }] },
  ]); // fmt: skip
  it("puts the latest date at the front and lights the largest ETF", () => {
    expect([s.cols, s.rows]).toEqual([5, 5]);
    expect(s.read?.(0, 0)).toBe("QQQ · 30 December 2016 · $100 million for a 1% move");
    expect(s.read?.(3, 4)).toBe("SPY · 29 December 2017 · $300 million for a 1% move");
    expect(s.read?.(2, 0)).toBeNull(); // a gap
    expect(s.mask![0]).toBeCloseTo(0.7);
    expect(s.mask![3]).toBe(0);
    expect(s.height[3 * s.cols]).toBeCloseTo(PEAK);
  });
});

describe("yearShape", () => {
  const h = (name: Hypothesis["name"], predicted: number, a: number, b: number) =>
    ({ name, predicted, years: [{ year: "2023", period: "development", effect: a },
                                { year: "2024", period: "holdout", effect: b }] }) as Hypothesis; // fmt: skip
  const s = yearShape([h("H1", 1, -2, 4), h("H2-open", -1, -1, 1)]);
  const at = (i: number, j: number) => j * s.cols + i;
  it("tones a year by whether it went the predicted way, not by its sign", () => {
    expect(near(s.color!.slice(at(0, 3) * 3, at(0, 3) * 3 + 3))).toEqual(LOSS); // H1 fell in 2023
    expect(s.color![at(0, 0) * 3]).toBe(-1); // H2 was predicted to fall, and did
    expect(near(s.color!.slice(at(3, 0) * 3, at(3, 0) * 3 + 3))).toEqual(LOSS);
  });
  it("lights only a holdout year that went the predicted way", () => {
    expect(s.mask![at(3, 3)]).toBeCloseTo(0.7);
    expect(s.mask![at(3, 0)]).toBe(0);
    expect(s.mask![at(0, 0)]).toBe(0);
  });
  it("reads the signed effect", () => {
    expect(s.read?.(0, 3)).toBe("Last half hour · 2023 · −2.00 bp · the other way");
    expect(s.read?.(0, 0)).toBe("Close to next open · 2023 · −1.00 bp · as predicted");
  });
});

describe("powerShape", () => {
  const s = powerShape([{ name: "H1", effects: [{ effect: 0, significant: 0.05, passes: 0 },
                                                { effect: 2, significant: 0.5, passes: 0.394 }] }], true); // fmt: skip
  it("is a share of a full block", () => {
    expect(s.height[0]).toBeCloseTo(FLOOR);
    expect(s.height[3]).toBeCloseTo(PEAK * 0.394);
    expect(s.read?.(3, 0)).toBe("Last half hour · a true 2 bp effect · found 39% of the time");
  });
});

describe("the site's data", () => {
  it("keeps each year's estimate in the units of its period's", () => {
    for (const h of data.hypotheses) {
      expect(h.years.map((y) => y.year)).toEqual(["2017", "2018", "2019", "2020", "2021", "2022", "2023", "2024", "2025", "2026"]);
      const agreeing = h.years.filter((y) => y.period === "development" && y.effect * h.predicted > 0);
      expect(agreeing.length).toBe(h.yearsAgreeing);
    }
  });
  it("adds up: the funds' flow is the ETF's latest total", () => {
    for (const f of data.flow.byYear) {
      const total = data.flow.funds.filter((x) => x.traded === f.symbol).reduce((a, x) => a + x.musd, 0);
      expect(Math.abs(total - f.dates.at(-1)!.musd)).toBeLessThan(0.3); // each is rounded to $0.1 million
    }
  });
});
