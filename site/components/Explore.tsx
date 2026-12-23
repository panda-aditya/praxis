/**
 * components/Explore.tsx
 *
 * The two figures the reader works: how much each fund must trade after a move they choose, and the estimates
 * with their intervals for the window they choose. Both are plain HTML, so they work without WebGL.
 */

"use client";

import { type CSSProperties, useState } from "react";
import { type Estimate, type Fund, type Hypothesis, IDEA, WINDOW } from "@/lib/data";
import { bp, money, num } from "@/lib/format";

/** A fund's multiple as its issuer writes it: 3 -> "3×", -2 -> "−2×". */
const multiple = (x: number) => `${x < 0 ? "−" : ""}${Math.abs(x)}×`;

export function FlowCalculator({ funds }: { funds: Fund[] }) {
  const symbols = [...new Set(funds.map((f) => f.traded))];
  const [symbol, setSymbol] = useState(symbols[0]);
  const [move, setMove] = useState(2);
  const shown = funds.filter((f) => f.traded === symbol).sort((a, b) => b.musd - a.musd);
  const total = shown.reduce((a, f) => a + f.musd, 0) * Math.abs(move);
  const most = shown[0].musd;
  const verb = move > 0 ? "buy" : "sell";
  return (
    <div data-testid="flow-calculator">
      <div className="flex flex-wrap gap-2" role="group" aria-label="Index">
        {symbols.map((s) => (
          <button key={s} type="button" className="pill min-h-11" aria-pressed={s === symbol} onClick={() => setSymbol(s)}>
            {s}
          </button>
        ))}
      </div>
      <label className="mt-6 block">
        <span className="cap text-[12px]">
          If the {shown[0].index} moves <b className="text-ink">{num(move, 1)}%</b> today
        </span>
        <input
          type="range" min={-5} max={5} step={0.5} value={move} className="mt-4"
          aria-label="The index's move today, in percent"
          style={{ "--slider-fill": `${(move + 5) * 10}%` } as CSSProperties}
          onChange={(e) => setMove(Number(e.target.value))}
        />
      </label>
      <p className="mt-7 text-[clamp(20px,2.4vw,30px)] leading-tight" aria-live="polite">
        {move === 0 ? (
          "No move, so nothing to trade."
        ) : (
          <>
            These funds must {verb} about <b className="font-medium text-accent">{money(total)}</b> before the close.
          </>
        )}
      </p>
      <ul className="mt-6 flex flex-col gap-3">
        {shown.map((f) => (
          <li key={f.fund} className="grid grid-cols-[88px_1fr_104px] items-center gap-3 font-data text-[12px]">
            <span>
              {f.fund} <span className="text-muted">{multiple(f.leverage)}</span>
            </span>
            <span className="h-2 bg-border/30">
              <span
                className="block h-full bg-[#8a9086] transition-[width] duration-300"
                style={{ width: `${((f.musd / most) * Math.abs(move) * 100) / 5}%` }}
              />
            </span>
            <span className="text-right text-muted">{money(f.musd * Math.abs(move))}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

const SAMPLES: Record<string, [string, string]> = {
  primary: ["The test", "QQQ, SPY, IWM and DIA"],
  afternoon: ["Placebo: wrong time", "the same ETFs, 14:01 to 14:30"],
  unrelated: ["Placebo: wrong funds", "XLP, VIG and USMV, given QQQ's flow"],
  midcap: ["Placebo: hardly any flow", "MDY"],
  "lag-1": ["Fresher fund sizes", "one session old instead of two"],
  "with-direxion": ["More funds", "Direxion's added, and SOXX"],
  "without-10-largest": ["Without the 10 biggest days", "of forced trading"],
};

function Bar({ e, x, holdout }: { e: Estimate; x: (v: number) => number; holdout: boolean }) {
  const tone = holdout ? "var(--color-accent)" : "var(--color-ink)";
  return (
    <span className="relative block h-3">
      <span
        className="absolute top-1/2 h-[2px] -translate-y-1/2 opacity-60"
        style={{ left: `${x(e.low)}%`, width: `${x(e.high) - x(e.low)}%`, background: tone }}
      />
      <span
        className="absolute top-1/2 h-[9px] w-[9px] -translate-x-1/2 -translate-y-1/2 rounded-full"
        style={{ left: `${x(e.effect)}%`, background: tone }}
      />
    </span>
  );
}

export function ResultPlot({ hypotheses }: { hypotheses: Hypothesis[] }) {
  const [name, setName] = useState(hypotheses[0].name);
  const h = hypotheses.find((k) => k.name === name) ?? hypotheses[0];
  const all = h.samples.flatMap((s) => [s.development, s.holdout]);
  const edge = Math.ceil(Math.max(...all.flatMap((e) => [Math.abs(e.low), Math.abs(e.high)])));
  const x = (v: number) => ((v + edge) / (2 * edge)) * 100;
  return (
    <figure data-testid="result-plot">
      <div className="flex flex-wrap gap-2" role="group" aria-label="Return over">
        {hypotheses.map((k) => (
          <button key={k.name} type="button" className="pill min-h-11" aria-pressed={k.name === name} onClick={() => setName(k.name)}>
            {WINDOW[k.name]}
          </button>
        ))}
      </div>
      <p className="mt-5 max-w-[62ch]">
        <b className="font-medium">The idea:</b> {IDEA[h.name]} So the dots should sit{" "}
        {h.predicted > 0 ? "to the right" : "to the left"} of the line, and the placebos on it.
      </p>
      <p className="cap mt-4 text-[11px] leading-relaxed" aria-hidden="true">
        Dot: the estimate · bar: its 95% interval · white: 2017–2023 · <span className="text-accent">orange: the holdout, 2024–2026</span>
      </p>
      <div className="mt-5" aria-hidden="true">
        {h.samples.map((s) => (
          <div
            key={s.sample}
            className={`grid items-center gap-x-5 gap-y-1 border-t border-border py-3 sm:grid-cols-[230px_1fr] ${s.sample === "primary" ? "" : "opacity-75"}`}
          >
            <span className="text-sm leading-snug">
              <span className={s.sample === "primary" ? "font-medium" : undefined}>{SAMPLES[s.sample][0]}</span>
              <span className="block text-[12px] text-muted">{SAMPLES[s.sample][1]}</span>
            </span>
            <span className="relative block">
              <span className="absolute -inset-y-3 left-1/2 w-px bg-ink/50" />
              <Bar e={s.development} x={x} holdout={false} />
              <Bar e={s.holdout} x={x} holdout />
            </span>
          </div>
        ))}
        <div className="grid gap-x-5 border-t border-border pt-2 sm:grid-cols-[230px_1fr]">
          <span className="hidden sm:block" />
          <span className="flex justify-between font-data text-[11px] text-muted">
            <span>{num(-edge, 0)} bp</span>
            <span>0</span>
            <span>{num(edge, 0)} bp</span>
          </span>
        </div>
      </div>
      <div className="sr-only">
      <table>
        <caption>{WINDOW[h.name]}: every estimate with its 95% interval</caption>
        <thead>
          <tr><th>Sample</th><th>2017 to 2023</th><th>Holdout, 2024 to 2026</th></tr>
        </thead>
        <tbody>
          {h.samples.map((s) => (
            <tr key={s.sample}>
              <td>{SAMPLES[s.sample].join(", ")}</td>
              {[s.development, s.holdout].map((e, k) => (
                <td key={k}>{bp(e.effect)}, from {num(e.low)} to {num(e.high)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      </div>
    </figure>
  );
}
