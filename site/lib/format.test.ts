import { describe, expect, it } from "vitest";
import { bp, day, factorName, money, num, pct, usd } from "./format";

describe("format", () => {
  it("signs numbers with a real minus, and leaves a rounded zero unsigned", () => {
    expect(num(0.303, 3)).toBe("+0.303");
    expect(num(-1.59)).toBe("−1.59");
    expect(num(-0.001)).toBe("0.00");
    expect(bp(-0.905)).toBe("−0.91 bp");
  });
  it("puts dollars in words", () => {
    expect(money(2494.7)).toBe("$2.49 billion");
    expect(money(999.7)).toBe("$1.00 billion");
    expect(money(-74.5)).toBe("$75 million");
    expect(money(9.96)).toBe("$10 million");
    expect(money(4.9)).toBe("$4.9 million");
  });
  it("signs percentages with a real minus", () => {
    expect(pct(0.0123)).toBe("+1.23%");
    expect(pct(-0.0874)).toBe("−8.74%");
    expect(pct(-0.00001)).toBe("0.00%");
    expect(pct(0.042, 1, false)).toBe("4.2%");
  });
  it("prints whole dollars", () => {
    expect(usd(1914.4)).toBe("$1,914");
    expect(usd(-2186)).toBe("−$2,186");
  });
  it("writes dates and factor names in words", () => {
    expect(day("2026-12-14")).toBe("14 December 2026");
    expect(factorName("gross_profitability")).toBe("Gross profitability");
  });
});
