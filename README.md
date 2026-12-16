# Praxis

A systematic trading research platform for S&P 500 stocks: point-in-time data, a backtester that can't see the future, factor research scored against every configuration tried, and a market-neutral portfolio traded every session on an Alpaca **paper** account, with every order checked by [Fulcrum](https://github.com/panda-aditya/fulcrum)'s C++ risk engine first.

The report is at [praxis.adityapanda.dev](https://praxis.adityapanda.dev/). It shows the live paper record from its first session, never reset, beside the backtest.

Paper trading and historical simulation only. No real money is traded, and nothing here is a claim of alpha.

## Results so far

**Live paper trading** started with the 14 December 2026 open: an equal-weight composite of eight factors, optimised into a dollar-, beta- and sector-neutral book of about 90 names. Its record is on the report and in [`journal/live.jsonl`](journal/live.jsonl).

**Backtest**, 2017 to 2025, net of trading costs and short borrow ([`reports/portfolio.md`](reports/portfolio.md)):

| | |
|---|---|
| Annual return | +0.87% |
| Annual volatility | 3.88% |
| Sharpe ratio | 0.23 |
| Worst drawdown | −8.74% |
| Annual turnover | 4.2× |
| Configurations tried | 23 |
| Deflated Sharpe ratio | 0.196 |

A deflated Sharpe ratio below 0.95 means the result can't be told apart from the best of the configurations tried by luck, and this one can't (it was 0.305 when ten had been tried). It is traded anyway, to test the machinery end to end and to measure the gap between the backtest and real fills. A variant that weighted the factors by their trailing information coefficient failed both tests set for it before it ran (Sharpe 0.15 over the same years), and was not adopted.

**A pre-declared improvement round** ([`reports/p12a.md`](reports/p12a.md)) tried four new signals (quality, accounting revisions, the price reaction to earnings releases and how much a company rewrites its Risk Factors), blends of them, and a ridge model, under rules fixed before any ran. None passed, so the live strategy is unchanged. The next model is chosen on sessions nobody has seen: three candidates run beside the incumbent as simulated books from 16 December 2026 and are judged on 2027 by a rule fixed in advance ([`praxis/research/shadow.py`](praxis/research/shadow.py)).

**Factors**, month ends 2017 to 2025 ([`reports/factors.md`](reports/factors.md)): only gross profitability's rank IC is significant (+0.019, t = 2.15). Book-to-price was negative at every horizon over this period, and momentum showed nothing at one month.

**Order books** (Track 2), on 22 Nasdaq TotalView-ITCH sample days for AAPL, AMZN, GOOG, INTC and MSFT, split by whole days (2019-20 train, 2021 validates, 2025-26 test):

- Predicting whether the mid moves up, stays flat or moves down over the next k book events ([`reports/lob_baselines.md`](reports/lob_baselines.md), [`reports/deeplob.md`](reports/deeplob.md)), the DeepLOB-style network has the best macro F1 averaged over the five stocks at every horizon: 0.436 at k = 10 against 0.384 for boosted trees and 0.212 for always guessing the commonest class. It wins only 8 of the 15 stock-horizon pairs, though, and its lead is gone by k = 100 (0.345 against 0.343).
- A market maker quoting 100 shares at the best bid and ask inside Fulcrum, with its place in each queue modelled order by order ([`reports/market_making.md`](reports/market_making.md)), loses money on every stock over the 22 days: it earns the spread, but the price moving against it within 10 seconds of a fill costs more. On the test days, withdrawing the quote on the side the k = 10 classifier expects to lose cut the loss on all five stocks (MSFT from -$24.3k to -$7.7k), but none turned a profit. No latency or market impact is modelled.

## How it works

- **Point-in-time data.** S&P 500 membership since 2010 from dated additions and removals; daily prices stored raw, with splits, dividends and spin-offs applied as of each decision date; SEC XBRL fundamentals usable only from the first close after EDGAR accepted the filing; sectors from each filing's own SIC code. Every stored row carries the time it became available, and a guard raises if anything reads a later one.
- **Backtester.** Limit-on-open orders filled at the opening-auction price when it is inside the limit, trading costs, short borrow, corporate actions, ticker changes and delistings. A pinned hash of each result checks that the same inputs give the same output.
- **Factors.** Momentum, short-term reversal, earnings yield, book-to-price, gross profitability, accruals, leverage and low volatility: winsorised, ranked and neutralised within sectors, with IC, decay and quantile-spread research.
- **Evaluation.** Walk-forward and purged k-fold splits with an embargo, the deflated Sharpe ratio and the probability of backtest overfitting. Every configuration run is written to an append-only, hash-chained registry ([`registry/trials.jsonl`](registry/trials.jsonl)) before its result is used; a correction is a new row that refers to the old one.
- **Portfolio construction.** A Ledoit-Wolf shrinkage risk model and an optimiser that keeps the book dollar-, beta- and sector-neutral, with position and leverage caps and a cost for trading, plus factor and sector attribution of every holding period.
- **Pre-trade risk.** Fulcrum's risk engine, built into Praxis with pybind11. Every order is checked as a limit at the protection price that is then sent to the broker. Dollars and shares become Fulcrum's integer ticks in one audited module ([`praxis/risk.py`](praxis/risk.py)) and nowhere else.
- **Live trading.** A scheduled job ([`.github/workflows/trade.yml`](.github/workflows/trade.yml), [`praxis/live/`](praxis/live/)) runs after each session's close. It reconciles the previous session's fills against the journal, sizes the book in whole shares, checks every order, records it in the journal and pushes the journal before sending anything. Order ids are deterministic, so a retry after a crash finds an order already sent instead of sending it again. A failure, or a position the journal can't explain, stops trading until a person looks.
- **Shadow books.** A second scheduled job ([`.github/workflows/shadow.yml`](.github/workflows/shadow.yml)) runs the incumbent and three challengers as simulated books from 16 December 2026 and appends each session to a hash-chained journal ([`journal/shadow.jsonl`](journal/shadow.jsonl), [`reports/shadow.md`](reports/shadow.md)). Each night every book is recomputed from the start; a recorded session that comes out differently is never rewritten, the difference is recorded and the job fails until a person looks. The rule that judges them on 2027 was committed before their first decision ([`praxis/research/shadow.py`](praxis/research/shadow.py)).
- **Scheduling.** GitHub often skips scheduled runs, so a Cloudflare Worker ([`ops/scheduler/`](ops/scheduler/)) checks every 15 minutes during each job's window and starts the trade or shadow job if it hasn't run that day. GitHub's own schedules remain as backups; a second run finds the session's work done and stops. A failed run is never restarted automatically.
- **Membership upkeep.** A weekly job ([`.github/workflows/membership.yml`](.github/workflows/membership.yml)) checks the membership against the current list and moves its anchor date when nothing changed. A change opens an issue for a reviewed update, because the live job refuses membership data more than 35 days old.
- **Report.** A static site ([`site/`](site/)) rebuilt after every trading run from the journal, the paper account's daily equity, the backtest and the registry ([`.github/workflows/pages.yml`](.github/workflows/pages.yml)).

Also in the repository, for work after the first release:

- **Filing text.** The MD&A and Risk Factors of every member's 10-K and 10-Q, scored sentence by sentence with FinBERT; tone, its change since the previous filing, and how much Risk Factors changed, each usable from the first close after acceptance.
- **Order books.** Nasdaq TotalView-ITCH files parsed and each stock's visible book rebuilt order by order; baseline classifiers and a DeepLOB-style network for the mid's next move; and Fulcrum's order book and matching engine driven from Python, with a market maker's own orders holding a modelled place in the queue so they never change the historical book.

## Running it

Every job is in [`jobs/`](jobs/) and documents its own options. The usual order:

```
uv run python jobs/ingest_prices.py            # prices and corporate actions (Alpaca paper keys)
uv run python jobs/ingest_auctions.py          # opening-auction prices
uv run python jobs/ingest_fundamentals.py      # SEC filings and XBRL facts
uv run python jobs/factor_report.py            # reports/factors.md
uv run python jobs/portfolio_backtest.py       # reports/portfolio.md and .json
uv run python jobs/export_live.py              # reports/live.json, for the site
cd site && npm ci && npm run build             # the report, in site/out
```

Track 2, after the equity jobs (the ITCH days are large: about 5-10 GB each to download):

```
uv run python jobs/ingest_itch.py              # Nasdaq ITCH sample days, reduced to the five stocks
uv run python jobs/lob_baselines.py            # reports/lob_baselines.md
uv run python jobs/deeplob.py --device cuda    # reports/deeplob.md (needs the text group's PyTorch)
uv run python jobs/market_making.py            # reports/market_making.md
```

The data store (`data/praxis.sqlite`) is built locally and never committed. Keys go in a local `.env` (`APCA_API_KEY_ID`, `APCA_API_SECRET_KEY`, and `SEC_USER_AGENT` with a name and contact address for EDGAR) and, for the scheduled jobs, in GitHub Actions secrets.

## Data sources

- **S&P 500 membership** (`praxis/data/`), rebuilt from 2010 onward from dated additions, removals and ticker renames. It combines Wikipedia's [List of S&P 500 companies](https://en.wikipedia.org/wiki/List_of_S%26P_500_companies) and [Historical components of the S&P 500](https://en.wikipedia.org/wiki/Historical_components_of_the_S%26P_500) (CC BY-SA 4.0) with the constituent snapshots in [fja05680/sp500](https://github.com/fja05680/sp500) (MIT). [`SP500_SOURCES.md`](praxis/data/SP500_SOURCES.md) describes the method, the corrections and how well the two sources agree. `jobs/build_sp500_universe.py` regenerates the files.
- **Fundamentals**: company filings and XBRL facts from [SEC EDGAR](https://www.sec.gov/edgar), mapped to index members by `jobs/build_sp500_ciks.py` (`praxis/data/sp500_cik.csv`). The parsing rules are adapted from [Lumina](https://github.com/panda-aditya/lumina-engine) (MIT).
- **Sectors**: the Fama-French 12-industry SIC definitions from [Kenneth French's data library](https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/data_library.html).
- **Prices, corporate actions and opening auctions**: [Alpaca](https://alpaca.markets/) market data, from January 2016. With a year of history needed for the factors, backtests start in 2017.
- **Sentence tone**: [FinBERT](https://huggingface.co/ProsusAI/finbert) by Prosus (Araci, 2019), CC BY-NC-SA 4.0, downloaded at run time and not redistributed. Install it with `uv sync --group text`.
- **Order books**: Nasdaq's public [TotalView-ITCH sample files](https://emi.nasdaq.com/ITCH/Nasdaq%20ITCH/), used for non-commercial research. Only summary results are published; the data is never committed or redistributed.
- **Trading calendar**: NYSE sessions, holidays and early closes from [exchange_calendars](https://github.com/gerrymanoim/exchange_calendars).

## Limits

- Free data only. Prices start in 2016, so the backtest covers nine years and one rate cycle.
- The backtest fills an order at the opening-auction price when that price is inside the order's limit. Alpaca's paper account simulates its fills too, so neither tests a real place in the queue or market impact. Until 15 December 2026 the live job sent opening-auction (limit-on-open) orders. The paper account treats those as market orders at the opening quote, cancels them 30 seconds after the open and decides at random whether and how much they fill: on the first session only 14 of 88 filled at all, against about 99% in the backtest. From 16 December 2026 it sends day limit orders at the same checked prices. On the paper account these can fill at the simulated quote whenever it is inside the limit during regular hours, in full, in part or not at all, and never beyond the limit; a fill at the opening quote can differ from the auction price the backtest assumes. Intents journalled from that date record their time in force; earlier ones were limit-on-open.
- A short sale whose price moves past its 5% band, at the open or later in the session, can't be capped by its limit order; the worst-case exposure check documents this.
- When Alpaca revises a past daily bar, every version is kept and the signals read the version stored at each decision. The backtest's order sizes and marks still use the latest stored version, so a later revision could change an earlier order's size. No stored bar has been revised so far, so no reported result is affected. The first version downloaded is taken as known from the bar's close: no earlier vintage exists to check it against.
- A dividend or split first seen in the same download as an unrelated correction can be hidden until that download, rather than from its own availability time. No stored action has been revised so far.
- The shadow books publish their target weights before each open, not the exact orders, and their price history lives in a workflow cache. A later price correction could change a shadow order's size, and a lost cache is rebuilt from the vendor's current history rather than the prices first seen.
- The backtest and the paper account execute differently in two ways. The backtest sends a position flip (long to short) as one order; the live job closes the position first and opens the short on a later session, because Alpaca won't short while long. The backtest leaves an order that missed its limit unfilled until the next rebalance; the live job tops it up for five sessions.
- The return-by-source table attributes the target weights' close-to-close returns before costs, so it doesn't add up to the backtest's net return.

## Development

Requires Python 3.12, [uv](https://docs.astral.sh/uv/), a C++20 compiler (MSVC on Windows, GCC or Clang elsewhere; `uv sync` builds the risk-engine extension) and, for the report, Node 24.

```
uv sync
uv run ruff check . && uv run ruff format --check . && uv run mypy praxis tests jobs && uv run pytest -q
cd site && npm ci && npm run lint && npm test && npm run build && npm run check-links && npm run smoke
```

CI runs the Python gate on Ubuntu and Windows, and checks that the trial registry and the live journal were only ever appended to.

## Licence

MIT. See [LICENSE](LICENSE).
