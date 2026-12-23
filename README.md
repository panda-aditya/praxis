# Praxis

Does the forced end-of-day trading of leveraged ETFs predict returns in the last half hour, beyond what the day's return alone predicts, and does anything survive trading costs?

A fund that promises a multiple of an index's daily return has to buy after an up day and sell after a down day, near the close, in an amount that can be calculated beforehand. This project tests whether that flow is worth anything, on free data, with the rules fixed before the results are seen. A clear "no" is a valid answer.

**Status:** the fund data and the 2016-2023 prices are in place, and the signal test is written and frozen. Its result has not been read yet. Prices from 2 January 2024 on are locked until everything is final.

Paper trading and historical simulation only. No real money is traded, and nothing here is a claim of alpha.

## Version 1

Until 22 December 2026 Praxis was a market-neutral S&P 500 factor portfolio with order-book research. It ended with a net Sharpe ratio of 0.23, which can't be told apart from luck. Its results, records and known issues are in [`archive/v1/`](archive/v1/), and its full code is at the tag [`v1-factor-portfolio`](https://github.com/panda-aditya/praxis/tree/v1-factor-portfolio). The report at [praxis.adityapanda.dev](https://praxis.adityapanda.dev/) still describes version 1, and is built from that tag until its replacement is ready.

## What is here now

- **Fund data** ([`praxis/funds/`](praxis/funds/)): daily assets of 25 ProShares funds, quarterly SEC filings for six Direxion funds, and each fund's leverage and index with the dates they applied, checked against its prospectuses. Every value is stored with the time it became public; for daily assets from before the first saved copy, that time is an assumption. A corrected value never replaces the one known earlier. [`reports/fund_data.md`](reports/fund_data.md) has the checks. A small Cloudflare Worker ([`ops/recorder/`](ops/recorder/)) copies the fund files once a day, because Direxion replaces its files daily and ProShares doesn't say when a figure was published.
- **Pre-trade risk** ([`praxis/risk.py`](praxis/risk.py), [`bindings/`](bindings/)): every order is checked by [Fulcrum](https://github.com/panda-aditya/fulcrum)'s C++ risk engine, as a limit at the price that is then sent.
- **Order handling** ([`praxis/live/`](praxis/live/)): intents are journalled before anything is sent, and order ids are deterministic, so a retry can't send an order twice.
- **Evaluation** ([`praxis/evaluation/`](praxis/evaluation/)): the deflated Sharpe ratio, the probability of backtest overfitting, and an append-only, hash-chained registry of everything tried.
- **Signal test** ([`praxis/flow/`](praxis/flow/), [`praxis/study/`](praxis/study/)): the forced-flow signal, and a regression that asks whether it says anything beyond the day's own return. The rules for passing were fixed before the result was read ([`praxis/study/spec.py`](praxis/study/spec.py)), and [`reports/power.md`](reports/power.md) shows how large an effect the test could find.
- **Market data** ([`praxis/market/`](praxis/market/)): minute bars, official closing auctions and measured spreads for nine ETFs, 2016-2023, checked against a second source in [`reports/prices.md`](reports/prices.md). [`praxis/holdout.py`](praxis/holdout.py) refuses any price from 2024 on.
- **Prices** ([`praxis/ingest/`](praxis/ingest/), [`praxis/store/`](praxis/store/)): raw prices, splits and dividends from [Alpaca](https://alpaca.markets/), each row stored with the time it became available. NYSE sessions come from [exchange_calendars](https://github.com/gerrymanoim/exchange_calendars).

## Development

Requires Python 3.12, [uv](https://docs.astral.sh/uv/) and a C++20 compiler (MSVC on Windows, GCC or Clang elsewhere; `uv sync` builds the risk-engine extension).

```
uv sync
uv run ruff check . && uv run ruff format --check . && uv run mypy praxis tests jobs && uv run pytest -q
```

CI runs this on Ubuntu and Windows, checks that `archive/v1/` still matches its tag, and checks that the registry and the journal only grow.

## Licence

MIT. See [LICENSE](LICENSE).
