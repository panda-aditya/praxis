# Praxis v1: S&P 500 factor portfolio

The first version of Praxis, ended on 22 December 2026. Its records are kept here unchanged. The full code is at the tag `v1-factor-portfolio`.

Paper trading and historical simulation only. No real money was traded.

## What it was

- A monthly market-neutral portfolio of about 90 S&P 500 stocks, ranked by an equal-weight blend of eight published factors, backtested on point-in-time data.
- Daily trading of that portfolio on an Alpaca paper account from the 14 December 2026 open, with every order checked by Fulcrum's risk engine.
- Order-book research on 22 Nasdaq TotalView-ITCH sample days for five stocks: predicting the next price move, and a simulated market maker.

## Results

Backtest, 2017 to 2025, net of trading costs and borrow ([`reports/portfolio.md`](reports/portfolio.md)):

| | |
|---|---|
| Annual return | +0.87% |
| Annual volatility | 3.88% |
| Sharpe ratio | 0.23 |
| Worst drawdown | −8.74% |
| Registered configurations | 23 |
| Deflated Sharpe ratio | 0.196 |

- **Improvement round:** ten further configurations were fixed in advance and tested. No challenger passed the rules set for it ([`reports/p12a.md`](reports/p12a.md)).
- **Price-move prediction:** the neural network had the best average score at every horizon, but won only 8 of 15 stock-horizon pairs ([`reports/deeplob.md`](reports/deeplob.md)).
- **Market making:** the simulated market maker lost money on all five stocks ([`reports/market_making.md`](reports/market_making.md)).
- **Paper account:** all 88 positions were closed on 22 December 2026, leaving $99,158.11 in cash and no open orders ([`final-account.json`](final-account.json)).

## Why it ended

The result can't be told apart from luck. A deflated Sharpe ratio below 0.95 fails that test, and this one is 0.196. The live record is about a week long, far too short to say anything about returns. Praxis moved to a different question instead of more tuning of this one.

## Shadow test: cancelled before it began

Three challengers and the live strategy were set up as simulated books from 16 December 2026, to be judged on 2027. Their first decision was due at the 31 December 2026 close. The test was cancelled before that, so it has **no result**: it neither passed nor failed.

## Known issues

- **Wrong market values.** About 5% of member-months have a missing or wrong market value. Alphabet and Meta have none. Viacom, Edison International, Gallagher and others are too large by roughly a thousand to a million times in some or all months. Berkshire Hathaway's is far too small. Dropping the affected values left the value factors' information coefficients almost unchanged, but the error was in the live strategy. It was not fixed.
- **Unregistered exploration.** On 22 December 2026, 47 exploratory signal variants were run outside the trial registry. None of the market-neutral ones came close to a Sharpe of 1. The 23 registered configurations, and the deflated Sharpe above, do not count them.
- **Out-of-date membership.** The S&P 500 membership files were not updated after 21 December 2026.

## Files

| Path | Contents |
|---|---|
| `registry/trials.jsonl` | Every registered trial, hash-chained |
| `journal/live.jsonl` | Every live paper-trading event, hash-chained |
| `journal/shadow.jsonl` | The simulated books, up to the cancellation |
| `reports/` | Every published report |
| `account-before-closeout.json` | The paper account before its positions were closed |
| `closeout.jsonl` | Every closing order, logged before it was sent, hash-chained |
| `final-account.json` | The paper account afterwards |

The registry, journals and reports are byte-identical to the tagged commit. Links inside them point to paths as they were at the tag.
