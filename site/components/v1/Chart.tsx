/**
 * components/Chart.tsx
 *
 * An equity line drawn at build time (lib/chart.ts): the line, a dashed accent line at the
 * starting value, and the years along the bottom.
 */

import { line, type Point } from "@/lib/v1/chart";

export default function Chart({
  points,
  base,
  label,
  height = 260,
}: {
  points: Point[];
  base: number;
  label: string;
  height?: number;
}) {
  const width = 1000;
  const l = line(points, width, height - 24);
  const by = Math.max(0, Math.min(height - 24, l.y(base)));
  return (
    <figure className="chart">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={label}
        className="h-[260px] w-full"
      >
        <line className="base" x1={0} x2={width} y1={by} y2={by} />
        {l.years.slice(1).map((t) => (
          <line key={t.label} className="tick" x1={t.x} x2={t.x} y1={0} y2={height - 24} />
        ))}
        <path className="line" d={l.path} data-points={points.length} />
      </svg>
      <div className="relative mt-1 h-4">
        {l.years.map((t) => (
          <span
            key={t.label}
            className="absolute font-data text-[11px] text-muted"
            style={{ left: `${(t.x / width) * 100}%` }}
          >
            {t.label}
          </span>
        ))}
      </div>
    </figure>
  );
}
