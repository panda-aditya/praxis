import { describe, expect, it } from "vitest";
import { bp, day, money, num } from "./format";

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
  it("writes dates in words", () => {
    expect(day("2026-12-14")).toBe("14 December 2026");
  });
});
