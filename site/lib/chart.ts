// A line chart's geometry, computed at build time so the page needs no script to draw it.

export type Point = { session: string; value: number };

export type Line = {
  path: string;
  min: number;
  max: number;
  /** x positions of the first session of each year, with the year */
  years: { x: number; label: string }[];
  /** y position of a value */
  y: (v: number) => number;
};

/**
 * An SVG path through the points, spaced evenly by index across `width` and scaled so the
 * lowest and highest values touch `pad` from the edges of `height`. A flat or single-point
 * series is drawn across the middle.
 */
export function line(points: Point[], width: number, height: number, pad = 8): Line {
  const values = points.map((p) => p.value);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const y = (v: number) => (max === min ? height / 2 : pad + (1 - (v - min) / span) * (height - 2 * pad));
  const x = (i: number) => (points.length < 2 ? width / 2 : (i / (points.length - 1)) * width);
  const path = points
    .map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.value).toFixed(1)}`)
    .join("");
  const years: { x: number; label: string }[] = [];
  points.forEach((p, i) => {
    const label = p.session.slice(0, 4);
    if (i === 0 || label !== points[i - 1].session.slice(0, 4)) years.push({ x: x(i), label });
  });
  return { path, min, max, years, y };
}
