# Praxis

A systematic trading research platform, in development. The point-in-time data layer, the backtester, the factor library, the evaluation harness, portfolio construction and the pre-trade risk bindings are built and tested. No results are published yet, and nothing has traded.

## What exists so far

- **Point-in-time data.** S&P 500 membership since 2010; daily prices stored raw with splits and dividends, adjusted as of each decision date; SEC XBRL fundamentals usable only from the first close after EDGAR accepted the filing; sectors from each filing's own SIC code. A guard raises if anything reads data from after the decision time.
- **Backtester.** Daily and event-driven: limit-on-open orders at a protection price, costs, short borrow, corporate actions, ticker changes and delistings, with a pinned result hash for reproducibility.
- **Factors.** Momentum, short-term reversal, earnings yield, book-to-price, gross profitability, accruals, leverage and low volatility, sector-neutralised, with IC and quantile-spread research.
- **Evaluation.** Walk-forward and purged k-fold splits with an embargo, the deflated Sharpe ratio, the probability of backtest overfitting, and an append-only, hash-chained registry of every configuration tried.
- **Portfolio construction.** A Ledoit-Wolf shrinkage risk model and a dollar-, beta- and sector-neutral optimiser with position and leverage caps and a turnover cost, plus factor and sector attribution.
- **Pre-trade risk.** [Fulcrum](https://github.com/panda-aditya/fulcrum)'s C++ risk engine, built into Praxis through pybind11. Every order is checked as a limit order at the protection price that is then sent to the broker, and dollars and shares become Fulcrum's integer ticks in one audited module (`praxis/risk.py`).
- **Filing text.** The MD&A and Risk Factors of every member's 10-K and 10-Q, scored sentence by sentence with FinBERT on CPU. Features (MD&A tone, its change since the company's previous filing of the same form, and how much Risk Factors changed) are usable only from the first close after EDGAR accepted the filing.
- **Order-book replay.** Fulcrum's order book, matching engine and LOBSTER replay, driven one message at a time from Python. A strategy's own orders hold a virtual place in the queue under a written rule (cancels ahead move them up, executions fill the queue ahead first), so they never change the historical book: the replay gives Fulcrum's own hash with or without them.
- **Crypto order-book recorder.** Records Kraken's order-by-order book and trades for BTC/USD and ETH/USD to hourly files, checking Kraken's checksum after every message and marking every gap (`praxis/crypto/`, run as a service from `deploy/recorder/`).
- **Live paper trading (not yet switched on).** A daily job (`praxis/live/`, `.github/workflows/trade.yml`) that sizes the portfolio at the close, sends limit-on-open orders to an Alpaca **paper** account and checks the next day's fills against them. Every order is recorded in an append-only, hash-chained journal and pushed before it is sent, with deterministic order ids so a retry never sends an order twice. A failure, or a position the journal cannot explain, stops trading until a person looks.

## What it will do

- **Track 1, daily equities.** Research factor and filing-text signals on S&P 500 stocks using point-in-time membership, prices and fundamentals. Evaluate them with walk-forward splits, a log of every configuration tried, and the deflated Sharpe ratio. Trade a market-neutral long-short portfolio every day on an Alpaca **paper** account, with every order passing [Fulcrum](https://github.com/panda-aditya/fulcrum)'s pre-trade risk checks first.
- **Track 2, market making.** Predict short-horizon mid-price moves from LOBSTER order-book data, and simulate a market-making strategy inside Fulcrum's matching engine.

No real money is traded, and nothing here is a claim of alpha. Results will be reported as they come out, including losses.

## Data sources

- **S&P 500 membership** (`praxis/data/`), rebuilt from 2010 onward from dated additions, removals and ticker renames. It combines Wikipedia's [List of S&P 500 companies](https://en.wikipedia.org/wiki/List_of_S%26P_500_companies) and [Historical components of the S&P 500](https://en.wikipedia.org/wiki/Historical_components_of_the_S%26P_500) (CC BY-SA 4.0) with the constituent snapshots in [fja05680/sp500](https://github.com/fja05680/sp500) (MIT). [`SP500_SOURCES.md`](praxis/data/SP500_SOURCES.md) describes the method, the corrections and how well the two sources agree. `jobs/build_sp500_universe.py` regenerates the files.
- **Fundamentals**: company filings and XBRL facts from [SEC EDGAR](https://www.sec.gov/edgar), mapped to index members by `jobs/build_sp500_ciks.py` (`praxis/data/sp500_cik.csv`). The parsing rules are adapted from [Lumina](https://github.com/panda-aditya/lumina-engine) (MIT).
- **Sectors**: the Fama-French 12-industry SIC definitions from [Kenneth French's data library](https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/data_library.html).
- **Prices and corporate actions**: [Alpaca](https://alpaca.markets/) market data, from January 2016.
- **Sentence tone**: [FinBERT](https://huggingface.co/ProsusAI/finbert) by Prosus AI (Araci, 2019), CC BY-NC-SA 4.0, downloaded at run time and not redistributed. Install it with `uv sync --group text`.
- **Trading calendar**: NYSE sessions, holidays and early closes from [exchange_calendars](https://github.com/gerrymanoim/exchange_calendars).

## Development

Requires Python 3.12, [uv](https://docs.astral.sh/uv/) and a C++20 compiler (MSVC on Windows, GCC or Clang elsewhere); `uv sync` builds the risk-engine extension.

```
uv sync
uv run ruff check . && uv run ruff format --check . && uv run mypy praxis tests jobs && uv run pytest -q
```

## Licence

MIT. See [LICENSE](LICENSE).
