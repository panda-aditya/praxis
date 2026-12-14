import { describe, expect, it } from "vitest";
import { day, factorName, num, pct, usd } from "./format";

describe("format", () => {
  it("signs percentages with a real minus", () => {
    expect(pct(0.0123)).toBe("+1.23%");
    expect(pct(-0.0874)).toBe("−8.74%");
    expect(pct(0)).toBe("0.00%");
    expect(pct(-0.00001)).toBe("0.00%");
    expect(pct(0.042, 1, false)).toBe("4.2%");
  });
  it("prints dollars and signed numbers", () => {
    expect(usd(1914.4)).toBe("$1,914");
    expect(usd(-2186)).toBe("−$2,186");
    expect(num(0.303, 3)).toBe("+0.303");
    expect(num(-1.59)).toBe("−1.59");
  });
  it("writes dates and factor names in words", () => {
    expect(day("2026-12-14")).toBe("14 December 2026");
    expect(factorName("gross_profitability")).toBe("Gross profitability");
  });
});
