import { describe, expect, it } from "vitest";
import { line } from "./chart";

describe("line", () => {
  it("spans the width and keeps the extremes inside the padding", () => {
    const l = line(
      [
        { session: "2017-01-03", value: 100 },
        { session: "2017-06-01", value: 110 },
        { session: "2018-01-02", value: 90 },
      ],
      300,
      100,
      10,
    );
    expect(l.path).toBe("M0.0,50.0L150.0,10.0L300.0,90.0");
    expect([l.min, l.max]).toEqual([90, 110]);
    expect(l.years).toEqual([
      { x: 0, label: "2017" },
      { x: 300, label: "2018" },
    ]);
  });
  it("draws a single or flat series across the middle", () => {
    expect(line([{ session: "2026-12-11", value: 100000 }], 200, 80).path).toBe("M100.0,40.0");
    expect(line([{ session: "a", value: 5 }, { session: "b", value: 5 }], 200, 80).path).toBe("M0.0,40.0L200.0,40.0");
  });
});
