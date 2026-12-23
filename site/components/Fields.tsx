/**
 * components/Fields.tsx
 *
 * The report's 3D figures: each is a pin field (components/PinChart.tsx) with a flat version for the first paint
 * and for devices without WebGL, and its numbers in a table for screen readers whichever is showing. Hover (or
 * tap) reads a block; drag turns the field; double click turns it back.
 */

"use client";

import { type ReactNode, useMemo } from "react";
import PinChart from "./PinChart";
import { type FlowYears, type Hypothesis, type Power, WINDOW } from "@/lib/data";
import { flowShape, powerShape, yearShape } from "@/lib/pins/shapes";
import { useNarrow } from "@/lib/pins/support";
import { num } from "@/lib/format";

function Field({
  id, legend, name, shape, heights, table,
}: {
  id: string;
  legend: string;
  name: string;
  shape: Parameters<typeof PinChart>[0]["shape"];
  heights: [string, string];
  table: (sr: boolean) => ReactNode;
}) {
  const narrow = useNarrow();
  return (
    <figure data-testid={id}>
      <p className="cap mb-3 text-[11px] leading-relaxed">{legend}</p>
      <PinChart
        shape={shape}
        name={name}
        height={narrow ? heights[0] : heights[1]}
        fallback={<div className="overflow-x-auto" aria-hidden="true">{table(false)}</div>}
      />
      <div className="sr-only">{table(true)}</div>
    </figure>
  );
}

export function FlowField({ flow }: { flow: FlowYears[] }) {
  const narrow = useNarrow();
  const shape = useMemo(() => flowShape(flow, narrow), [flow, narrow]);
  return (
    <Field
      id="flow-field"
      legend="Each block is one ETF at one year's end · height is the forced trading for a 1% move · latest at the front"
      name="Forced trading, by year"
      shape={shape}
      heights={["340px", "460px"]}
      table={(sr) => (
        <table className={sr ? undefined : "tbl min-w-[520px] text-[12px]"}>
          <caption className="sr-only">Forced trading for a 1% move of the index, in millions of dollars</caption>
          <thead>
            <tr>
              <th>Date</th>
              {flow.map((f) => <th key={f.symbol} className="n">{f.symbol}</th>)}
            </tr>
          </thead>
          <tbody>
            {flow[0].dates.map((d, k) => (
              <tr key={d.date}>
                <td>{d.date}</td>
                {flow.map((f) => <td key={f.symbol} className="n">{f.dates[k].musd.toLocaleString("en-US")}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    />
  );
}

export function YearField({ hypotheses }: { hypotheses: Hypothesis[] }) {
  const narrow = useNarrow();
  const shape = useMemo(() => yearShape(hypotheses, narrow), [hypotheses, narrow]);
  return (
    <Field
      id="year-field"
      legend="Each block is one year · height is the size of the effect · grey or orange went the predicted way, blue-grey the other way · orange years are the holdout · front row the last half hour, then to the next open, then to the next close"
      name="The effect, year by year"
      shape={shape}
      heights={["320px", "420px"]}
      table={(sr) => (
        <table className={sr ? undefined : "tbl min-w-[720px] text-[12px]"}>
          <caption className="sr-only">The effect in each year, in basis points</caption>
          <thead>
            <tr>
              <th>Return over</th>
              {hypotheses[0].years.map((y) => <th key={y.year} className="n">{y.year}</th>)}
            </tr>
          </thead>
          <tbody>
            {hypotheses.map((h) => (
              <tr key={h.name}>
                <td>{WINDOW[h.name]}</td>
                {h.years.map((y) => <td key={y.year} className="n">{num(y.effect, 1)}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    />
  );
}

export function PowerField({ power }: { power: Power[] }) {
  const narrow = useNarrow();
  const shape = useMemo(() => powerShape(power, narrow), [power, narrow]);
  return (
    <Field
      id="power-field"
      legend="Each block is a made-up effect of a known size, hidden in the real days · height is how often the test found it · a full block would be every time · front row the last half hour, then to the next open, then to the next close"
      name="What the test could find"
      shape={shape}
      heights={["300px", "380px"]}
      table={(sr) => (
        <table className={sr ? undefined : "tbl text-[13px]"}>
          <caption className="sr-only">Share of simulations that pass every rule, by size of the true effect</caption>
          <thead>
            <tr>
              <th>Return over</th>
              {power[0].effects.map((e) => <th key={e.effect} className="n">{e.effect} bp</th>)}
            </tr>
          </thead>
          <tbody>
            {power.map((p) => (
              <tr key={p.name}>
                <td>{WINDOW[p.name]}</td>
                {p.effects.map((e) => <td key={e.effect} className="n">{Math.round(e.passes * 100)}%</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    />
  );
}
