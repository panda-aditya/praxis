import { data, type MarketMakingTotal, type OrderBook } from "@/lib/data";
import Chart from "@/components/Chart";
import { FactorField, LiveField, MonthField } from "@/components/Fields";
import { years } from "@/lib/pins/shapes";
import { Footer, SectionHead, SiteHeader, Stat, BLOB } from "@/components/Site";
import { day, factorName, num, pct, usd } from "@/lib/format";

const live = data.live;
const bt = data.backtest;
const perf = bt.performance;

// The year that made the most, and what all the others made together: the backtest's story in two numbers.
const allYears = years(bt.monthly);
const bestYear = allYears.reduce((a, b) => (b.ret > a.ret ? b : a), allYears[0]);
const restOfYears = allYears.filter((y) => y !== bestYear).reduce((g, y) => g * (1 + y.ret), 1) - 1;

const significant = data.factors.filter((f) => Math.abs(f.t) >= 2).map((f) => f.factor);

export default function Page() {
  const liveDays = live.equity.length;
  const sessions = live.sessions;
  const ret = live.return;
  return (
    <>
      <SiteHeader />
      <main className="flex-1">
        <Hero ret={ret} />
        <div className="mx-auto flex max-w-[1100px] flex-col gap-24 border-t border-border px-[var(--pad)] pb-24 pt-14">
          <section id="live" aria-labelledby="live-h">
            <div id="live-h">
              <SectionHead n="01" title="Live record">
                Paper trading on an Alpaca paper account, from {live.start ? day(live.start) : "its first session"}.
                The record is never reset: every session stays in it, including any the job missed or could not
                reconcile. Equity is the account&apos;s own figure at each close.
              </SectionHead>
            </div>
            <div className="mt-8 grid grid-cols-2 gap-6 sm:grid-cols-4">
              <Stat value={ret === null ? "—" : pct(ret)} label="Since the start" />
              <Stat
                value={liveDays ? usd(live.equity[liveDays - 1].equity) : "—"}
                label={live.as_of ? `Equity, ${day(live.as_of)}` : "Equity"}
              />
              <Stat
                value={String(sessions.filter((s) => s.sent > 0 || s.filled_symbols > 0).length)}
                label="Sessions traded"
              />
              <Stat value={String(sessions.filter((s) => s.reconciled).length)} label="Reconciled clean" />
            </div>
            {live.missing_equity.length > 0 && (
              <p className="mt-6 text-sm text-muted" data-testid="missing-equity">
                The broker returned no equity for {live.missing_equity.length} session
                {live.missing_equity.length === 1 ? "" : "s"} ({live.missing_equity.map(day).join(", ")}): the line
                skips {live.missing_equity.length === 1 ? "it" : "them"} rather than fill in a value.
              </p>
            )}
            <div className="mt-10" data-testid="live-chart" data-points={liveDays}>
              {liveDays >= 2 ? (
                <LiveField points={live.equity} base={live.base_equity ?? live.equity[0].equity} />
              ) : (
                <p className="card px-5 py-8 text-muted">
                  The first session&apos;s orders went in for the {live.start ? day(live.start) : "next"} open. Its
                  fills are reconciled by the next evening&apos;s run, and the line starts here then.
                </p>
              )}
            </div>
            <div className="mt-10 overflow-x-auto">
            <table className="tbl min-w-[480px]">
              <caption className="sr-only">Each trading session</caption>
              <thead>
                <tr>
                  <th>Session</th>
                  <th className="n">Orders</th>
                  <th className="n">Sent</th>
                  <th className="n">Skipped</th>
                  <th className="n">Filled</th>
                  <th>Reconciled</th>
                </tr>
              </thead>
              <tbody>
                {[...sessions].reverse().map((s) => (
                  <tr key={s.trade_session}>
                    <td>{day(s.trade_session)}</td>
                    <td className="n">{s.orders}</td>
                    <td className="n">{s.sent}</td>
                    <td className="n">{s.skipped}</td>
                    <td className="n">{s.reconciled || s.unexplained ? s.filled_symbols : "—"}</td>
                    <td>
                      {s.reconciled
                        ? "clean"
                        : s.accepted
                          ? `${s.unexplained} differences, explained`
                          : s.unexplained
                            ? `${s.unexplained} differences`
                            : "after the next close"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            </div>
          </section>

          <section id="changes" aria-labelledby="changes-h">
            <div id="changes-h">
              <SectionHead n="02" title="Model changes">
                Every change to what is traded, dated. A later model never replaces the record of an earlier one.
              </SectionHead>
            </div>
            <ol className="mt-8 flex flex-col gap-6">
              {live.changes.map((c) => (
                <li key={c.date} className="grid gap-2 sm:grid-cols-[180px_1fr]">
                  <span className="font-data text-sm text-muted">{day(c.date)}</span>
                  <span className="prose">{c.change}</span>
                </li>
              ))}
            </ol>
          </section>

          <section id="backtest" aria-labelledby="backtest-h">
            <div id="backtest-h">
              <SectionHead n="03" title="Backtest">
                The same strategy simulated from {day(perf.start)} to {day(perf.end)}, net of trading costs and
                borrow, on point-in-time membership, prices and filings. It is a simulation, shown apart from the live
                record, and its Sharpe ratio is deflated for the {data.trials.configurations} configurations tried.
              </SectionHead>
            </div>
            <div className="mt-8 grid grid-cols-2 gap-6 sm:grid-cols-4">
              <Stat value={num(perf.sharpe)} label="Sharpe, net" />
              <Stat value={perf.deflated_sharpe.toFixed(3)} label="Deflated Sharpe" />
              <Stat value={pct(perf.annual_return)} label="A year" />
              <Stat value={pct(perf.max_drawdown)} label="Worst drawdown" />
            </div>
            <div className="mt-10" data-testid="backtest-chart">
              <Chart
                points={bt.curve.map((p) => ({ session: p.session, value: p.equity }))}
                base={bt.capital ?? bt.curve[0].equity}
                label="Backtest equity, net of costs"
              />
            </div>
            <div className="mt-14" data-testid="month-field">
              <p className="prose mb-6 max-w-[68ch]">
                Month by month, the result is mostly one year: {bestYear.year} made {pct(bestYear.ret)}, and the other{" "}
                {allYears.length - 1} years together made {pct(restOfYears)}.
              </p>
              <MonthField monthly={bt.monthly} />
            </div>
            <div className="mt-10 grid gap-10 md:grid-cols-2">
              <table className="tbl">
                <caption className="sr-only">Backtest figures</caption>
                <tbody>
                  <tr><td>Total return</td><td className="n">{pct(perf.total_return)}</td></tr>
                  <tr><td>Annual volatility</td><td className="n">{pct(perf.annual_vol, 2, false)}</td></tr>
                  <tr><td>Annual turnover</td><td className="n">{perf.annual_turnover.toFixed(1)}×</td></tr>
                  <tr><td>Trading costs</td><td className="n">{usd(perf.trading_costs)}</td></tr>
                  <tr><td>Borrow costs</td><td className="n">{usd(perf.borrow_costs)}</td></tr>
                  <tr><td>Configurations tried</td><td className="n">{perf.trials}</td></tr>
                  <tr className="hi"><td>Deflated Sharpe</td><td className="n">{perf.deflated_sharpe.toFixed(3)}</td></tr>
                </tbody>
              </table>
              <div>
                <table className="tbl">
                  <caption className="sr-only">By period</caption>
                  <thead>
                    <tr><th>Period</th><th className="n">A year</th><th className="n">Sharpe</th></tr>
                  </thead>
                  <tbody>
                    {bt.windows.map((w) => (
                      <tr key={w.start}>
                        <td>{w.start.slice(0, 4)}–{w.end.slice(0, 4)}</td>
                        <td className="n">{pct(w.annual_return)}</td>
                        <td className="n">{num(w.sharpe)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="prose-mute mt-6 text-sm">
                  A deflated Sharpe ratio is the probability that the true Sharpe ratio beats the best one luck alone
                  would give across every configuration tried. Below 0.95, the result is not distinguishable from
                  luck, and this one is not.
                </p>
              </div>
            </div>
          </section>

          <section id="exposures" aria-labelledby="exposures-h">
            <div id="exposures-h">
              <SectionHead n="04" title="Exposures, turnover and costs">
                Where the backtest&apos;s return came from, the book at its last rebalance, and what trading cost each
                year.
              </SectionHead>
            </div>
            <div className="mt-8 grid gap-10 md:grid-cols-2">
              <table className="tbl">
                <caption className="caption-bottom pt-3 text-left text-xs text-muted">
                  Hypothetical: the target weights&apos; close-to-close returns, before costs and without missed fills,
                  so the total differs from the net return.
                </caption>
                <thead>
                  <tr><th>Return by source (target weights)</th><th className="n">{bt.attribution.periods} months</th></tr>
                </thead>
                <tbody>
                  <tr><td>Market</td><td className="n">{pct(bt.attribution.market)}</td></tr>
                  {Object.entries(bt.attribution.factors).map(([f, v]) => (
                    <tr key={f}><td>{factorName(f)}</td><td className="n">{pct(v)}</td></tr>
                  ))}
                  <tr><td>Stock-specific</td><td className="n">{pct(bt.attribution.specific)}</td></tr>
                  <tr className="hi"><td>Total</td><td className="n">{pct(bt.attribution.total)}</td></tr>
                </tbody>
              </table>
              {bt.exposures && (
                <div>
                  <p className="font-data text-xs uppercase tracking-[0.08em] text-muted">
                    Last rebalance, {day(bt.exposures.session)} · {bt.exposures.names} names
                  </p>
                  <div className="mt-4 grid grid-cols-3 gap-4">
                    <Stat value={bt.exposures.gross.toFixed(2)} label="Gross" />
                    <Stat value={num(bt.exposures.net, 3)} label="Net" />
                    <Stat value={num(bt.exposures.beta, 3)} label="Beta" />
                  </div>
                  <table className="tbl mt-8">
                    <caption className="sr-only">Turnover and costs by year</caption>
                    <thead>
                      <tr><th>Year</th><th className="n">Turnover</th><th className="n">Costs</th></tr>
                    </thead>
                    <tbody>
                      {bt.byYear.map((y) => (
                        <tr key={y.year}>
                          <td>{y.year}</td>
                          <td className="n">{y.turnover.toFixed(1)}×</td>
                          <td className="n">{usd(y.costs)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </section>

          <section id="factors" aria-labelledby="factors-h">
            <div id="factors-h">
              <SectionHead n="05" title="Factors">
                How well each factor ranked next month&apos;s returns across S&amp;P 500 members from 2017 to 2025: the mean
                rank correlation (IC), its t-statistic, and the monthly return of the top fifth over the bottom fifth.
              </SectionHead>
            </div>
            <div className="mt-8" data-testid="factor-field">
              <FactorField decay={data.decay} accent={significant} />
              <p className="prose-mute mt-4 max-w-[68ch] text-sm">
                {significant.length
                  ? `${significant.map(factorName).join(" and ")}, in orange, ${significant.length === 1 ? "is the only factor" : "are the only factors"} whose one-month rank IC has a t-statistic of 2 or more.`
                  : "No factor's one-month rank IC has a t-statistic of 2 or more."}{" "}
                A factor that grows toward the back predicts slowly; a blue-grey one predicted the wrong way.
              </p>
            </div>
            <table className="tbl mt-8">
              <caption className="sr-only">Factor research</caption>
              <thead>
                <tr><th>Factor</th><th className="n">Months</th><th className="n">Rank IC</th><th className="n">t</th><th className="n">Top − bottom</th></tr>
              </thead>
              <tbody>
                {data.factors.map((f) => (
                  <tr key={f.factor} className={Math.abs(f.t) >= 2 ? "hi" : undefined}>
                    <td>{factorName(f.factor)}</td>
                    <td className="n">{f.periods}</td>
                    <td className="n">{num(f.meanRankIc, 4)}</td>
                    <td className="n">{num(f.t)}</td>
                    <td className="n">{pct(f.spread)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>

          {data.orderBook && <OrderBooks ob={data.orderBook} />}

          <section id="method" aria-labelledby="method-h">
            <div id="method-h">
              <SectionHead n={data.orderBook ? "07" : "06"} title="Method" />
            </div>
            <div className="prose mt-6">
              <p>
                <b>No look-ahead.</b> Every stored row carries the time it became available: index membership from the
                day it changed, prices adjusted only for splits and dividends known by the decision date, and company
                filings from the first close after the SEC accepted them. A guard refuses any read of later data.
              </p>
              <p>
                <b>The portfolio.</b> Eight factor scores are ranked within sectors and averaged. An optimiser turns
                them into a book that is dollar-, beta- and sector-neutral, with caps on each position and on leverage,
                and a cost for trading. It rebalances at each month end.
              </p>
              <p>
                <b>Honest evaluation.</b> Every configuration run is recorded in an append-only registry before its
                result is seen, and the backtest&apos;s Sharpe ratio is deflated by how many were tried.
              </p>
              <p>
                <b>Trading.</b> After each close a scheduled job sizes the book in whole shares, checks every order
                through{" "}
                <a className="underline" href="https://fulcrum.adityapanda.dev/">Fulcrum</a>&apos;s C++ risk engine, journals
                it, and sends it before the next open as a limit order at the checked price, good for that day. Each
                order is sent exactly once, and
                every position is reconciled the next day. Anything unexplained stops trading until a person looks.
              </p>
              <p>
                <b>Limits.</b> Free data only: prices from Alpaca from 2016, filings from SEC EDGAR. The backtest
                fills an order at the opening-auction price when that price is inside the order&apos;s limit, and the
                paper account simulates its fills too, so neither tests a real place in the queue. Until 15 December
                2026 the paper account was sent opening-auction orders, which it fills at random and cancels 30
                seconds after the open: the first session filled 14 of 88. From 16 December it gets day limit orders
                at the same prices, which can fill at the quote whenever it is inside the limit during the session, or
                partly, or not at all. The backtest sends a
                long-to-short flip as one order and leaves a missed order until the next rebalance; the paper account
                flips over two sessions and tops missed orders up for five. See the{" "}
                <a className="underline" href={`${BLOB}/README.md`} target="_blank" rel="noopener noreferrer">
                  README
                </a>{" "}
                for the rest.
              </p>
            </div>
          </section>
        </div>
      </main>
      <Footer />
    </>
  );
}

function Hero({ ret }: { ret: number | null }) {
  return (
    <section className="relative mx-auto w-full max-w-[1100px] px-[var(--pad)] pb-14 pt-20 sm:pt-28" aria-labelledby="headline">
      <p className="kick">
        <span>
          <span className="n">Praxis</span> · S&amp;P 500 · long-short · paper trading
        </span>
      </p>
      <h1 id="headline" className="display mt-5 max-w-[20ch] text-[clamp(40px,6vw,92px)]">
        A factor portfolio, traded every session on paper and never reset<b>.</b>
      </h1>
      <p className="mt-6 max-w-[62ch] text-[clamp(16px,1.3vw,20px)] leading-normal">
        Praxis builds a market-neutral book of S&amp;P 500 stocks from point-in-time data, checks every order through a
        C++ risk engine, and sends it to an Alpaca paper account for the next open. The live record starts on{" "}
        {live.start ? day(live.start) : "its first session"}; the backtest beside it is scored against every
        configuration tried.
      </p>
      <ul className="chips mt-7" aria-label="Figures">
        <li className="hi">
          Live since {live.start ? day(live.start) : "its first session"}
          {ret === null ? "" : `: ${pct(ret)}`}
        </li>
        <li>Backtest Sharpe {num(perf.sharpe)} net</li>
        <li>Deflated Sharpe {perf.deflated_sharpe.toFixed(3)}</li>
        <li>{data.trials.configurations} configurations tried</li>
        <li>Paper money only</li>
      </ul>
    </section>
  );
}

const MODEL_NAMES: Record<string, string> = {
  majority: "Majority class",
  logistic: "Logistic regression",
  boosted_trees: "Boosted trees",
  deeplob: "Deep network",
};

function money(x: number) {
  const s = Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return `${x < 0 ? "−" : ""}$${s}`;
}

function MarketMakingRow({ label, t }: { label: string; t: MarketMakingTotal }) {
  return (
    <tr>
      <td>{label}</td>
      <td className="n">{t.days}</td>
      <td className="n">{t.quotes ? `${((100 * t.filledQuotes) / t.quotes).toFixed(1)}%` : "n/a"}</td>
      <td className="n">{t.shares.toLocaleString("en-US")}</td>
      <td className="n">{money(t.spread)}</td>
      <td className="n">{money(t.adverse)}</td>
      <td className="n">{money(t.inventory)}</td>
      <td className="n">{money(t.total)}</td>
    </tr>
  );
}

function OrderBooks({ ob }: { ob: OrderBook }) {
  const test = (ob.splits.test ?? []).length;
  const all = Object.values(ob.splits).reduce((a, d) => a + d.length, 0);
  return (
    <section id="orderbooks" aria-labelledby="orderbooks-h">
      <div id="orderbooks-h">
        <SectionHead n="06" title="Order books">
          Historical simulation on Nasdaq TotalView-ITCH sample days: {all} days, each stock&apos;s visible book rebuilt
          order by order. Days are split whole before any result: 2019 and 2020 train, 2021 validates, and the {test}{" "}
          days from 2025 and 2026 test.
        </SectionHead>
      </div>
      <h3 className="mt-10 text-lg">Predicting the next move of the mid</h3>
      <p className="prose-mute mt-2 max-w-[68ch] text-sm">
        Up, flat or down over the next k book events, on the test days, averaged over the five stocks. Macro F1 weighs
        the three classes equally, so always guessing the commonest class scores low.
      </p>
      <div className="mt-4 overflow-x-auto">
      <table className="tbl">
        <caption className="sr-only">Order-book prediction on the test days</caption>
        <thead>
          <tr>
            <th>Model</th>
            {ob.prediction.map((h) => (
              <th key={h.k} className="n">k = {h.k}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {ob.prediction[0]?.models.map((m, i) => (
            <tr key={m.model}>
              <td>{MODEL_NAMES[m.model] ?? m.model}</td>
              {ob.prediction.map((h) => (
                <td key={h.k} className="n">{num(h.models[i].macroF1, 3)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      </div>
      <h3 className="mt-12 text-lg">A market maker inside Fulcrum</h3>
      <p className="prose-mute mt-2 max-w-[68ch] text-sm">
        {ob.params.lot} shares at the best bid and ask, moved back one tick per {ob.params.lot} shares held, at most{" "}
        {ob.params.max_inventory} shares either way. Its orders hold a modelled place in each price&apos;s queue and
        never change the recorded book. Profit splits exactly into spread capture, adverse selection (the mid&apos;s
        move over {ob.params.horizon_ns / 1e9} seconds after each fill) and inventory, marked at each day&apos;s last mid.
      </p>
      <div className="mt-4 overflow-x-auto">
      <table className="tbl">
        <caption className="sr-only">Market making, every day</caption>
        <thead>
          <tr>
            <th>Stock</th><th className="n">Days</th><th className="n">Quotes filled</th><th className="n">Shares</th>
            <th className="n">Spread</th><th className="n">Adverse selection</th><th className="n">Inventory</th>
            <th className="n">Total</th>
          </tr>
        </thead>
        <tbody>
          {ob.stocks.map((s) => (
            <MarketMakingRow key={s.symbol} label={s.symbol} t={s.all} />
          ))}
        </tbody>
      </table>
      </div>
      <p className="prose-mute mt-8 max-w-[68ch] text-sm">
        On the test days, with and without the k = {ob.signalK} logistic signal, which withdraws the bid when it predicts
        the mid falls and the ask when it predicts a rise.
      </p>
      <div className="mt-4 overflow-x-auto">
      <table className="tbl">
        <caption className="sr-only">Market making on the test days, with and without the signal</caption>
        <thead>
          <tr>
            <th>Stock</th><th className="n">Days</th><th className="n">Quotes filled</th><th className="n">Shares</th>
            <th className="n">Spread</th><th className="n">Adverse selection</th><th className="n">Inventory</th>
            <th className="n">Total</th>
          </tr>
        </thead>
        <tbody>
          {ob.stocks.flatMap((s) => [
            <MarketMakingRow key={`${s.symbol}-b`} label={`${s.symbol}, without`} t={s.testBase} />,
            <MarketMakingRow key={`${s.symbol}-s`} label={`${s.symbol}, with signal`} t={s.testSignal} />,
          ])}
        </tbody>
      </table>
      </div>
      <p className="prose-mute mt-6 max-w-[68ch] text-sm">
        Limits: about twenty sample days cannot support claims about market regimes. No market impact and no latency are
        modelled, and hidden orders and auctions fill nothing. Nasdaq&apos;s sample files are used for non-commercial
        research; only summary results are published, never the data.
      </p>
    </section>
  );
}
