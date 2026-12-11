# Praxis

A systematic trading research platform, in early development. Only the repository skeleton exists so far: there are no signals, backtests or results yet.

## What it will do

- **Track 1, daily equities.** Research factor and filing-text signals on S&P 500 stocks using point-in-time membership, prices and fundamentals. Evaluate them with walk-forward splits, a log of every configuration tried, and the deflated Sharpe ratio. Trade a market-neutral long-short portfolio every day on an Alpaca **paper** account, with every order passing [Fulcrum](https://github.com/panda-aditya/fulcrum)'s pre-trade risk checks first.
- **Track 2, market making.** Predict short-horizon mid-price moves from LOBSTER order-book data, and simulate a market-making strategy inside Fulcrum's matching engine.

No real money is traded, and nothing here is a claim of alpha. Results will be reported as they come out, including losses.

## Development

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run ruff check . && uv run ruff format --check . && uv run mypy praxis tests && uv run pytest -q
```

## Licence

MIT. See [LICENSE](LICENSE).
