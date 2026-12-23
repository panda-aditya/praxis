import Link from "next/link";
import { data, WINDOW } from "@/lib/data";
import { FlowCalculator, ResultPlot } from "@/components/Explore";
import { FlowField, PowerField, YearField } from "@/components/Fields";
import { BLOB, Footer, SectionHead, SiteHeader, Stat, VersionSwitch } from "@/components/Site";
import { bp, day, money, num } from "@/lib/format";

const h1 = data.hypotheses[0].samples[0];
const TRADED = ["QQQ", "SPY", "IWM", "DIA"];
const main = data.costs.filter((c) => TRADED.includes(c.symbol));
const lastCosts = main.map((c) => c.years[c.years.length - 1]);
const costRange = [Math.min(...lastCosts.map((c) => c.bp)), Math.max(...lastCosts.map((c) => c.bp))];
const qqq = data.flow.byYear[0].dates;
const found = (name: string, effect: number) =>
  `${Math.round(100 * data.power.find((p) => p.name === name)!.effects.find((e) => e.effect === effect)!.passes)}%`;

const FIRST = ["signal H1", "signal H2-open", "signal H2-close"];
function entry(name: string): string {
  if (FIRST.includes(name)) return `Signal test: ${WINDOW[name.slice(7) as keyof typeof WINDOW].toLowerCase()}`;
  if (name.startsWith("holdout H")) return `Holdout: ${WINDOW[name.slice(8) as keyof typeof WINDOW].toLowerCase()}`;
  if (name === "holdout-unlock") return "Holdout unlocked";
  if (name === "holdout-unlock-amended") return "Price check amended, before any holdout result";
  return "Description only: 15:00 to 15:30";
}

function Doc({ path, children }: { path: string; children: React.ReactNode }) {
  return (
    <a className="underline" href={`${BLOB}/${path}`} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}

export default function Page() {
  return (
    <>
      <SiteHeader version="v2" />
      <main className="flex-1">
        <Hero />
        <div className="mx-auto flex max-w-[1100px] flex-col gap-24 border-t border-border px-[var(--pad)] pb-24 pt-14">
          <section id="flow" aria-labelledby="flow-h">
            <div id="flow-h">
              <SectionHead n="01" title="The forced trade">
                A fund that promises three times an index&apos;s daily return has to reset its holdings every day. After
                an up day it must buy, after a down day it must sell, and the amount follows from a formula. The funds
                that bet against the index trade the same way round, so nothing cancels out.
              </SectionHead>
            </div>
            <div className="mt-10">
              <FlowCalculator funds={data.flow.funds} />
            </div>
            <p className="prose-mute mt-6 max-w-[66ch] text-sm">
              ProShares funds, at their sizes on {day(data.flow.session)}. The formula is assets × (L² − L) × the
              index&apos;s move, where L is the fund&apos;s multiple. It leaves out money investors add or withdraw that day.
            </p>
            <h3 className="mt-14 text-lg">It has grown fast, in one place</h3>
            <p className="prose-mute mb-6 mt-2 max-w-[66ch] text-sm">
              For a 1% move of the Nasdaq-100, forced trading went from {money(qqq[0].musd)} at the end of{" "}
              {qqq[0].date.slice(0, 4)} to {money(qqq[qqq.length - 1].musd)}.
            </p>
            <FlowField flow={data.flow.byYear} />
          </section>

          <section id="result" aria-labelledby="result-h">
            <div id="result-h">
              <SectionHead n="02" title="The result">
                If these orders move prices, a trade in the day&apos;s direction should earn more on days when the forced
                trading is unusually large for the market it hits. The effect below is that extra return, in basis points
                (hundredths of a percent), when forced trading is one standard deviation above usual.
              </SectionHead>
            </div>
            <div className="mt-10">
              <ResultPlot hypotheses={data.hypotheses} />
            </div>
            <p className="mt-8 max-w-[66ch]">
              None of the three passed on 2017–2023, so no trading strategy was built. The holdout, prices kept locked
              until everything was final, was opened once and doesn&apos;t settle it either. The last half hour&apos;s
              estimate changed sign, from {bp(h1.development.effect)} to {bp(h1.holdout.effect)}, with zero well inside both
              intervals. After the close, the estimates point the wrong way in both periods: the day&apos;s move tended to
              carry on, not reverse. Trading on that now would mean choosing the rule after seeing the answer.
            </p>
            <h3 className="mt-14 text-lg">No steady pattern across years</h3>
            <p className="prose-mute mb-6 mt-2 max-w-[66ch] text-sm">
              A pass needed at least 5 of the 7 years to 2023 to go the predicted way.{" "}
              {data.hypotheses.map((h) => `${WINDOW[h.name]}: ${h.yearsAgreeing}`).join(". ")}.
            </p>
            <YearField hypotheses={data.hypotheses} />
          </section>

          <section id="limits" aria-labelledby="limits-h">
            <div id="limits-h">
              <SectionHead n="03" title="What it can't rule out">
                Before reading any result, effects of a known size were hidden in the real days a thousand times, to see
                how often the test would find them.
              </SectionHead>
            </div>
            <div className="mt-10">
              <PowerField power={data.power} />
            </div>
            <p className="mt-8 max-w-[66ch]">
              An effect of 2 bp would have passed only {found("H1", 2)} of the time in the last half hour, and{" "}
              {found("H2-open", 2)} and {found("H2-close", 2)} after the close. So the honest reading is{" "}
              <b className="font-medium">inconclusive at about 2 bp</b>, not proof that there is no effect.
            </p>
            <div className="mt-10 grid grid-cols-1 gap-6 sm:grid-cols-3">
              <Stat value={`${num(h1.development.high)} bp`} label="Top of the interval, last half hour, 2017–2023" />
              <Stat value={`${num(h1.holdout.high)} bp`} label="Top of the interval, last half hour, holdout" />
              <Stat value={`${costRange[0].toFixed(2)}–${costRange[1].toFixed(2)} bp`} label="Cost of buying and selling once, 2023" />
            </div>
            <p className="prose-mute mt-6 max-w-[66ch] text-sm">
              Costs are measured from sampled quotes for QQQ, SPY, IWM and DIA, plus 1 bp. Even the most hopeful reading
              of the last half hour, for one standard deviation of forced trading, is about one round trip&apos;s cost.
            </p>
            <div className="prose mt-10 max-w-[66ch]">
              <p>
                <b>Other limits.</b> The main test counts ProShares funds only, because Direxion publishes no daily
                history, so SPY and IWM flows are understated. When ProShares published each figure isn&apos;t recorded,
                so fund sizes are taken two sessions late. Forced trading is compared with the ETF&apos;s own volume, not
                with futures. Options hedging can&apos;t be tested with free data.
              </p>
            </div>
          </section>

          <section id="method" aria-labelledby="method-h">
            <div id="method-h">
              <SectionHead n="04" title="How it was kept honest" />
            </div>
            <div className="prose mt-6 max-w-[66ch]">
              <p>
                <b>The rules came first.</b> The hypotheses, the regression, the placebos and what counts as a pass were
                fixed and fingerprinted (<span className="font-data text-[13px]">{data.specification}</span>) before a
                result was read. They are in one file, <Doc path="praxis/study/spec.py">spec.py</Doc>.
              </p>
              <p>
                <b>Nothing from the future.</b> Every stored value carries the time it became public, and reading one too
                early raises an error. {data.proshares} ProShares funds are checked against their SEC filings in the{" "}
                <Doc path="reports/fund_data.md">fund data report</Doc>.
              </p>
              <p>
                <b>One look at the holdout.</b> Prices from {day(data.holdoutPeriod[0])} to {day(data.holdoutPeriod[1])}{" "}
                stayed locked until the code was final. The unlock is itself a registered entry, and the code that ran is
                pinned to it.
              </p>
              <p>
                <b>Placebos.</b> The same test was run at the wrong time of day, on funds with no such flow, and on a
                market where the flow is tiny. A real effect should be missing there. The bars above show the placebos
                moving about as much as the test itself.
              </p>
            </div>
          </section>

          <section id="tried" aria-labelledby="tried-h">
            <div id="tried-h">
              <SectionHead n="05" title="Everything that was run">
                Every run is one row in an append-only, hash-chained registry. {data.registry.corrections} rows correct
                earlier ones: 51 opening prices had come from the wrong exchange. Correcting them changed no verdict.
              </SectionHead>
            </div>
            <div className="mt-8 overflow-x-auto">
              <table className="tbl min-w-[560px]">
                <caption className="sr-only">Every registered run</caption>
                <thead>
                  <tr><th>Run</th><th>What</th><th>Recorded (UTC)</th><th>Code</th></tr>
                </thead>
                <tbody>
                  {data.registry.entries.map((r) => (
                    <tr key={r.seq}>
                      <td className="n">{r.seq}</td>
                      <td>{entry(r.name)}{r.corrects ? `, corrects run ${r.corrects}` : ""}</td>
                      <td>{r.at.slice(0, 16).replace("T", " ")}</td>
                      <td>{r.code.slice(0, 7)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="prose mt-10 max-w-[66ch]">
              <p>
                <b>Before this.</b> Until 22 December 2026 Praxis was a market-neutral portfolio of S&amp;P 500 stocks.
                Its backtest ended with a Sharpe ratio of {data.v1.sharpe.toFixed(2)} after costs, and a deflated Sharpe
                ratio of {data.v1.deflated.toFixed(3)}, far below the 0.95 that would set it apart from luck. See{" "}
                <Link className="underline" prefetch={false} href="/v1/">its own page</Link>, or{" "}
                <Doc path="archive/v1/README.md">the archive</Doc>.
              </p>
            </div>
          </section>
        </div>
      </main>
      <Footer />
    </>
  );
}

function Hero() {
  return (
    <section className="relative mx-auto w-full max-w-[1100px] px-[var(--pad)] pb-14 pt-10 sm:pt-14" aria-labelledby="headline">
      <VersionSwitch version="v2" />
      <p className="kick">
        <span>
          <span className="n">Praxis</span> · leveraged ETFs · a registered test
        </span>
      </p>
      <h1 id="headline" className="display mt-5 max-w-[20ch] text-[clamp(40px,6vw,92px)]">
        Leveraged ETFs must trade at every close. The test found no edge in it<b>.</b>
      </h1>
      <p className="mt-6 max-w-[62ch] text-[clamp(16px,1.3vw,20px)] leading-normal">
        Billions of dollars of buying or selling can be calculated before it happens. Praxis tests whether that predicts
        the last half hour&apos;s return, or a reversal after it, beyond what the day&apos;s own move already says. The
        rules were fixed first, and three years of prices stayed locked until the end.
      </p>
      <ul className="chips mt-7" aria-label="Figures">
        <li className="hi">Last half hour, holdout: {bp(h1.holdout.effect)}</li>
        <li>95% interval {num(h1.holdout.low)} to {num(h1.holdout.high)}</li>
        <li>2017–2023: {bp(h1.development.effect)}</li>
        <li>0 of 3 hypotheses passed</li>
        <li>No strategy traded</li>
      </ul>
      <div className="mt-8 flex flex-wrap gap-3">
        <a className="btn" href={`${BLOB}/docs/report.md`} target="_blank" rel="noopener noreferrer">
          Read the full report <span aria-hidden="true">→</span>
        </a>
      </div>
    </section>
  );
}
