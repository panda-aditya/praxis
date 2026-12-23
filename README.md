# Praxis

Does the forced end-of-day trading of leveraged ETFs predict returns in the last half hour, beyond what the day's return alone predicts, and does anything survive trading costs?

A fund that promises a multiple of an index's daily return has to buy after an up day and sell after a down day, near the close, in an amount that can be calculated beforehand. This project tests whether that flow is worth anything, on free data, with the rules fixed before the results are seen. A clear "no" is a valid answer.

**Answer: no edge was found.** None of the hypotheses passed, on 2017-2023 or on three further years held back until the end. So no strategy was built, and nothing is traded.

| Return over | Predicted | 2017-2023, bp | Holdout 2024-2026, bp (95% interval) |
|---|---|---|---|
| Last half hour | positive | -0.91 | +0.35 (-0.73 to +1.43) |
| Close to next open | negative | +4.48 | +0.97 (-2.90 to +4.83) |
| Close to next close | negative | +5.79 | +2.16 (-2.76 to +7.07) |

Each figure is how much more a trade in the day's direction earns when forced trading is one standard deviation above usual, in basis points (hundredths of a percent). The test would usually have missed an effect of about 2 bp, so this is inconclusive at that size, not proof that there is none.

Read the [full report](docs/report.md), or the short version with interactive figures at [praxis.adityapanda.dev](https://praxis.adityapanda.dev/).

Paper trading and historical simulation only. No real money is traded, and nothing here is a claim of alpha.

## Version 1

Until 22 December 2026 Praxis was a market-neutral S&P 500 factor portfolio with order-book research. It ended with a net Sharpe ratio of 0.23, which can't be told apart from luck. It has [its own page](https://praxis.adityapanda.dev/v1/) on the site. Its results, records and known issues are in [`archive/v1/`](archive/v1/), and its full code is at the tag [`v1-factor-portfolio`](https://github.com/panda-aditya/praxis/tree/v1-factor-portfolio).

## What is here now

- **Fund data** ([`praxis/funds/`](praxis/funds/)): daily assets of 25 ProShares funds, quarterly SEC filings for six Direxion funds, and each fund's leverage and index with the dates they applied, checked against its prospectuses. Every value is stored with the time it became public; for daily assets from before the first saved copy, that time is an assumption. A corrected value never replaces the one known earlier. [`reports/fund_data.md`](reports/fund_data.md) has the checks. A small Cloudflare Worker ([`ops/recorder/`](ops/recorder/)) copied the fund files once a day until 23 December 2026, because Direxion replaces its files daily and ProShares doesn't say when a figure was published.
- **Pre-trade risk** ([`praxis/risk.py`](praxis/risk.py), [`bindings/`](bindings/)): every order is checked by [Fulcrum](https://github.com/panda-aditya/fulcrum)'s C++ risk engine, as a limit at the price that is then sent.
- **Order handling** ([`praxis/live/`](praxis/live/)), kept from version 1 and unused since no strategy passed: intents are journalled before anything is sent, and order ids are deterministic, so a retry can't send an order twice.
- **Evaluation** ([`praxis/evaluation/`](praxis/evaluation/)): the deflated Sharpe ratio, the probability of backtest overfitting, and an append-only, hash-chained registry of everything tried.
- **Signal test** ([`praxis/flow/`](praxis/flow/), [`praxis/study/`](praxis/study/)): the forced-flow signal, and a regression that asks whether it says anything beyond the day's own return. The rules for passing were fixed before the result was read ([`praxis/study/spec.py`](praxis/study/spec.py)), and [`reports/power.md`](reports/power.md) shows how large an effect the test could find. Results: [`reports/signal_test.md`](reports/signal_test.md) and [`reports/holdout.md`](reports/holdout.md).
- **Market data** ([`praxis/market/`](praxis/market/)): minute bars, official closing auctions and measured spreads for nine ETFs, checked against a second source in [`reports/prices.md`](reports/prices.md) and [`reports/prices_holdout.md`](reports/prices_holdout.md). [`praxis/holdout.py`](praxis/holdout.py) refused any price from 2024 on until the one registered unlock.
- **Prices** ([`praxis/ingest/`](praxis/ingest/), [`praxis/store/`](praxis/store/)): raw prices, splits and dividends from [Alpaca](https://alpaca.markets/), each row stored with the time it became available. NYSE sessions come from [exchange_calendars](https://github.com/gerrymanoim/exchange_calendars).

- **Report site** ([`site/`](site/)): one page for each version, with every figure read from the results files at build time.

## Development

Requires Python 3.12, [uv](https://docs.astral.sh/uv/) and a C++20 compiler (MSVC on Windows, GCC or Clang elsewhere; `uv sync` builds the risk-engine extension).

```
uv sync
uv run ruff check . && uv run ruff format --check . && uv run mypy praxis tests jobs && uv run pytest -q
```

CI runs this on Ubuntu and Windows, checks that `archive/v1/` still matches its tag, and checks that the registry and the journal only grow.

## Licence

MIT. See [LICENSE](LICENSE).
