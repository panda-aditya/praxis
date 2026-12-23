/**
 * components/v1/Fields.tsx
 *
 * Version 1's 3D figures: each is a pin field (components/PinChart.tsx) read against a level of glass at zero,
 * with a flat version for the first paint and for devices without WebGL, and its numbers in a table for screen
 * readers whichever is showing. Hover (or tap) reads a block; drag turns the field; double click turns it back.
 */

"use client";

import { type ReactNode, useMemo } from "react";
import PinChart from "@/components/PinChart";
import Chart from "./Chart";
import { factorShape, liveShape, monthShape, years } from "@/lib/v1/shapes";
import { useNarrow } from "@/lib/pins/support";
import { day, factorName, num, pct, usd } from "@/lib/format";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function Legend({ children }: { children: ReactNode }) {
  return <p className="cap mb-3 text-[11px] leading-relaxed">{children}</p>;
}


/* ---------- the backtest, month by month ---------- */

export function MonthField({ monthly }: { monthly: { month: string; ret: number }[] }) {
  const narrow = useNarrow();
  const shape = useMemo(() => monthShape(monthly, narrow), [monthly, narrow]);
  const ys = years(monthly);
  const byKey = new Map(monthly.map((m) => [m.month, m.ret]));
  const table = (sr: boolean) => (
    <table className={sr ? undefined : "tbl min-w-[640px] text-[12px]"}>
      <caption className="sr-only">The backtest&apos;s return in each month, and each year</caption>
      <thead>
        <tr>
          <th>Year</th>
          {MONTHS.map((m) => <th key={m} className="n">{m}</th>)}
          <th className="n">Year</th>
        </tr>
      </thead>
      <tbody>
        {ys.map((y) => (
          <tr key={y.year}>
            <td>{y.year}</td>
            {MONTHS.map((m, k) => {
              const r = byKey.get(`${y.year}-${String(k + 1).padStart(2, "0")}`);
              return <td key={m} className="n">{r === undefined ? "—" : pct(r, 1)}</td>;
            })}
            <td className="n">{pct(y.ret, 1)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
  return (
    <figure>
      <Legend>Each block is one month · height is the size of the move · grey gained, blue-grey lost · front row {ys.at(-1)?.year}</Legend>
      <PinChart
        shape={shape}
        name="Backtest, month by month"
        height={narrow ? "340px" : "460px"}
        fallback={<div className="overflow-x-auto" aria-hidden="true">{table(false)}</div>}
      />
      <div className="sr-only">{table(true)}</div>
    </figure>
  );
}

/* ---------- the factors, by horizon ---------- */

export function FactorField({
  decay,
  accent,
}: {
  decay: { horizons: number[]; factors: { factor: string; ic: number[] }[] };
  accent: string[];
}) {
  const narrow = useNarrow();
  const shape = useMemo(() => factorShape(decay, accent, narrow), [decay, accent, narrow]);
  const table = (sr: boolean) => (
    <table className={sr ? undefined : "tbl text-[13px]"}>
      <caption className="sr-only">Mean rank IC of each factor by horizon</caption>
      <thead>
        <tr>
          <th>Factor</th>
          {decay.horizons.map((h) => <th key={h} className="n">{h} mo</th>)}
        </tr>
      </thead>
      <tbody>
        {decay.factors.map((f) => (
          <tr key={f.factor} className={accent.includes(f.factor) ? "hi" : undefined}>
            <td>{factorName(f.factor)}</td>
            {f.ic.map((v, k) => <td key={k} className="n">{num(v, 4)}</td>)}
          </tr>
        ))}
      </tbody>
    </table>
  );
  return (
    <figure>
      <Legend>
        Each block is a factor at a horizon · height is the size of its rank IC · grey ranked returns the right
        way, blue-grey the wrong way · one month at the front, twelve at the back
      </Legend>
      <PinChart
        shape={shape}
        name="Factor rank IC by horizon"
        height={narrow ? "320px" : "420px"}
        fallback={<div aria-hidden="true">{table(false)}</div>}
      />
      <div className="sr-only">{table(true)}</div>
    </figure>
  );
}

/* ---------- the live record ---------- */

export function LiveField({ points, base }: { points: { session: string; equity: number }[]; base: number }) {
  const narrow = useNarrow();
  const shape = useMemo(() => liveShape(points, base), [points, base]);
  return (
    <figure>
      <Legend>Each block is one close · height is the change since the start · grey up, blue-grey down · orange the last close</Legend>
      <PinChart
        shape={shape}
        name="Paper account, close by close"
        height={narrow ? "260px" : "320px"}
        fallback={
          <div aria-hidden="true">
            <Chart
              points={points.map((p) => ({ session: p.session, value: p.equity }))}
              base={base}
              label="Paper account equity at each close since the start"
            />
          </div>
        }
      />
      <div className="sr-only">
        <table>
        <caption>Paper account equity at each close since the start</caption>
        <tbody>
          {points.map((p) => (
            <tr key={p.session}>
              <td>{day(p.session)}</td>
              <td>{usd(p.equity)}</td>
              <td>{pct(p.equity / base - 1)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
    </figure>
  );
}
