# Do the forced trades of leveraged ETFs predict returns?

A test with its rules fixed in advance. US index ETFs, 2017 to 2026.

## Summary

Leveraged and inverse ETFs must trade near every close, in the direction the market moved that day and in an amount that can be calculated beforehand. This project asks whether that forced trading predicts returns beyond what the day's own move already says.

- **Last half hour:** on 2017-2023 data, forced trading one standard deviation above usual changed the return of a trade in the day's direction by -0.91 basis points (95% interval -3.10 to +1.29). On the holdout, 2024-2026, the change was +0.35 (-0.73 to +1.43). A basis point (bp) is a hundredth of a percent.
- **Reversal afterwards:** not found. The estimates point the wrong way in both periods.
- **Verdict:** none of the hypotheses passed the rules set for them, so no trading strategy was built or traded. There is no Sharpe ratio or profit to report.
- **Precision:** the test would usually have missed an effect of about 2 bp. The result is inconclusive at that size. It isn't proof that there is no effect.

## 1. The question and why it matters

If large trades can be predicted to the dollar, others can trade ahead of them. Either prices move predictably near the close, which would be an opportunity and a cost to the funds' holders, or competition has already removed the pattern. The question has a practical edge too: the amounts have grown. For a 1% move of the Nasdaq-100, the ProShares funds that track it had to trade about $175 million at the end of 2016 and about $2,495 million on 22 December 2026.

Two hypotheses were tested:

- **H1, pressure:** larger forced trading, relative to normal trading, pushes the price further in the day's direction during the last half hour.
- **H2, reversal:** part of that push is temporary and reverses by the next open or the next close.

## 2. How leveraged ETFs rebalance

A fund that promises `L` times an index's daily return has to reset its exposure every day. After an index return of `r`, a fund with assets `A` must trade

```
A * (L^2 - L) * r
```

(Cheng and Madhavan, 2009). The multiplier is positive for bull and inverse funds alike, so both buy after an up day and sell after a down day.

| Fund's multiple | +3 | +2 | -1 | -2 | -3 |
|---|---|---|---|---|---|
| `L^2 - L` | 6 | 2 | 2 | 6 | 12 |

## 3. Related work

- **For the hypotheses.** Baltussen, Da, Lammers and Martens (2021) find across more than 60 futures that the return up to the last half hour predicts the last half hour, that this reverses over the following days, and that it is linked to the hedging of options and leveraged ETFs. Tuzun (2013) estimates large rebalancing flows and links them to price impact. Zhao (2026) finds that Korean stocks tracked by leveraged ETFs reverse about 75% of their first-day response to overnight US news by the next close. Concretum (2026) reports that US intraday momentum works better where leveraged-ETF activity is intense.
- **Against.** Barbon, Beckmeyer, Buraschi and Moerke find that the effects of leveraged ETFs have fallen over time, and that their predictable flows attract more liquidity. A replication of the simpler rule of Gao, Han, Li and Zhou (2018), in which the first half hour predicts the last, loses money after costs on SPY, QQQ, IWM and DIA in recent data.

What this project adds is a public, reproducible US test that uses the calculated dollar flow and separates it from the day's return.

## 4. Data and point-in-time rules

| Data | Source | Used for |
|---|---|---|
| Daily assets of 25 ProShares funds | ProShares | The main test |
| Quarterly holdings of six Direxion funds | SEC filings | A side check |
| Minute bars and closing and opening auctions of nine ETFs | Alpaca | Returns and trading volume |
| Splits and dividends | Alpaca, corrected against a second source | Returns |
| Sampled quotes | Alpaca | Trading costs |

- **Nothing from the future.** Every stored value carries the time it became public, and reading one earlier raises an error. A corrected value never replaces the one known before it.
- **Late on purpose.** ProShares doesn't say when it publishes a day's assets. The signal therefore uses assets from two sessions earlier.
- **Checked against second sources.** Fund assets match the funds' own SEC filings ([`fund_data.md`](../reports/fund_data.md)). Prices were compared with a second source for both periods, with no unexplained differences ([`prices.md`](../reports/prices.md), [`prices_holdout.md`](../reports/prices_holdout.md)).
- **The holdout.** Prices from 2 January 2024 on were locked in code until everything was final. The unlock is an entry in the registry, together with a hash of the code allowed to run.

## 5. The test

**Signal.** For each traded ETF, forced trading per unit of return is the sum of `A * (L^2 - L)` over its funds. Dividing by the ETF's usual dollar volume in the last half hour, the median of the previous 20 sessions, gives the intensity `I`. It is standardised over the previous 252 sessions as `z(I)`.

**Timing.** The day's return is read 30 minutes before the close. The trade enters one minute later and leaves in the closing auction.

**Regression.** On QQQ, SPY, IWM and DIA together:

```
return = a_etf + b_etf * r_day + d_year * r_day + e * z(I) + c * z(I) * r_day
```

Standard errors are clustered by day. `c` is the coefficient of interest: it asks whether the day's move carries further when forced trading is unusually large. The effect in the tables is `c` times the average size of the day's return. It leaves out `e`, so it isn't the whole return of a trade.

**To pass**, a hypothesis needed all three:

1. the predicted sign, with a one-sided p-value below 0.05 for H1 and below 0.025 for each of H2's two windows;
2. the predicted sign in at least 5 of the 7 years;
3. clean placebos: none significant, and none larger than the real effect. The placebos repeat the test in the early afternoon, on ETFs with no such funds, and on MDY, where the flow is small.

All of this is in [`spec.py`](../praxis/study/spec.py), whose fingerprint `01b447e6ff970b88` is stored with every result.

### Could the test find an effect?

Before any result was read, effects of a known size were added to the real days with the direction of each day's outcome drawn at random, 1,000 times ([`power.md`](../reports/power.md)). The share of simulations that passed every rule:

| True effect | Last half hour | Close to next open | Close to next close |
|---|---|---|---|
| 2 bp | 39% | 7% | 2% |
| 3 bp | 69% | 17% | 8% |
| 5 bp | 81% | 46% | 23% |

### Result, 2017-2023

| | Effect, bp | 95% interval | One-sided p | Years with the predicted sign | Passes |
|---|---|---|---|---|---|
| H1, last half hour | -0.91 | -3.10 to +1.29 | 0.791 | 2 of 7 | no |
| H2, to the next open | +4.48 | +0.02 to +8.95 | 0.976 | 2 of 7 | no |
| H2, to the next close | +5.79 | +0.11 to +11.47 | 0.977 | 1 of 7 | no |

H1 should be positive and H2 negative. All three have the wrong sign. The placebos moved by similar amounts: on ETFs with no such funds, the effect to the next open was +4.70 bp, about the same as the real one. That suggests a feature of these years rather than of leveraged ETFs. All samples are in [`signal_test.md`](../reports/signal_test.md).

This is a corrected run. In the first, 51 opening prices came from an exchange the ETF isn't listed on, and one valid session was left out. The correction changed no verdict and no estimate by more than 0.01 bp.

The half hour before the last one was looked at as a description only, in case others trade early. The effect there was -0.90 bp (-1.77 to -0.02), so there is no sign of it ([`earlier.md`](../reports/earlier.md)).

## 6. Strategy, costs and backtest

A strategy was to be backtested only for a hypothesis that passed. None did, so none was built. A trade that follows the day's move after the close would look profitable on 2017-2023, but only because its direction would be chosen after seeing the result.

Costs were measured before that, from quotes sampled every tenth session, plus 1 bp ([`costs.json`](../reports/costs.json)). In 2023 buying and selling once cost 1.33 bp in QQQ, 1.25 in SPY, 1.56 in IWM and 1.58 in DIA. The top of H1's interval, for one standard deviation of forced trading, is +1.29 bp on 2017-2023 and +1.43 bp on the holdout. Even that hopeful reading is about one round trip's cost.

## 7. The holdout, 2 January 2024 to 22 December 2026

Opened once, on 23 December 2026, with the frozen code ([`holdout.md`](../reports/holdout.md)).

| | 2017-2023, bp | Holdout, bp | 95% interval | One-sided p | Years with the predicted sign |
|---|---|---|---|---|---|
| H1, last half hour | -0.91 | +0.35 | -0.73 to +1.43 | 0.262 | 2 of 3 |
| H2, to the next open | +4.48 | +0.97 | -2.90 to +4.83 | 0.688 | 1 of 3 |
| H2, to the next close | +5.79 | +2.16 | -2.76 to +7.07 | 0.805 | 1 of 3 |

H1's estimate changed sign, and both periods' intervals include zero. Two of its three placebos were larger than the real effect; MDY's was +1.01 bp. H2 kept the wrong sign but shrank, and its intervals now include zero. No hypothesis is supported, and no strategy met the rules set in advance. Effects of about 2 bp or less remain unresolved.

## 8. Paper trading

Not reached. The plan allowed it only for a strategy that passed the backtest and the holdout.

## 9. Limits and other explanations

- **Small effects can't be ruled out**, as the simulations show.
- **ProShares only.** Direxion publishes no daily history of its assets, so the main test understates the flow in SPY and IWM. Adding estimates from Direxion's quarterly filings changed no conclusion, but those rows only start around December 2020 for SPY and IWM.
- **Investor flows are left out.** Money added or withdrawn on the day can add to or offset the forced trade.
- **Intensity is a proxy.** The trade is compared with the ETF's own volume. The funds mostly use swaps and futures, whose markets are far larger.
- **Timing.** Using assets from two sessions earlier loses some precision. Using one session instead gave nearly the same answers.
- **Options.** Hedging by options dealers may explain more of the last half hour. Free data can't test it.
- **Competition.** A flow that everyone can calculate attracts traders willing to take the other side. That would fit both this result and the decline Barbon et al. report, but this test can't tell it apart from there never having been an effect.

## 10. Everything that was tried

The [registry](../registry/flow_trials.jsonl) is append-only and hash-chained. It holds 12 rows: three signal tests, their three corrections, the description of 15:00 to 15:30, the holdout's unlock, one amendment to the price check made before any holdout result, and three holdout results. No strategy configuration was run.

**Version 1.** Until 22 December 2026 this project was a market-neutral portfolio of S&P 500 stocks built from published factors. Over 23 registered configurations it ended with a Sharpe ratio of 0.23 after costs and a deflated Sharpe ratio of 0.196, which can't be told apart from luck. It was ended rather than tuned further. Its records are in [`archive/v1/`](../archive/v1/README.md).

## Reproducing it

The code, the frozen rules and every result are in this repository. Raw vendor data isn't, so a rerun needs free Alpaca keys and the public fund files. `jobs/check_records.py` checks the registry's hash chain, and the test suite checks the tables above against the results files.

## References

- Baltussen, G., Da, Z., Lammers, S., Martens, M. (2021). [Hedging demand and market intraday momentum](https://academicweb.nd.edu/~zda/intramom.pdf). *Journal of Financial Economics* 142(1), 377-403.
- Barbon, A., Beckmeyer, H., Buraschi, A., Moerke, M. (2022). [Liquidity provision to leveraged ETFs and equity options rebalancing flows](https://ssrn.com/abstract=3925725). Working paper.
- Cheng, M., Madhavan, A. (2009). The dynamics of leveraged and inverse exchange-traded funds. *Journal of Investment Management* 7(4).
- Concretum Group (2026). [Do leveraged ETFs fuel intraday trends?](https://concretumgroup.com/do-leveraged-etfs-fuel-intraday-trends/) Only the public part was read.
- Gao, L., Han, Y., Li, S. Z., Zhou, G. (2018). Market intraday momentum. *Journal of Financial Economics* 129(2), 394-414. Replication: [Dead Signals Lab](https://deadsignalslab.substack.com/p/replication-intraday-momentum-eight).
- Tuzun, T. (2013). [Are leveraged and inverse ETFs the new portfolio insurers?](https://www.federalreserve.gov/pubs/feds/2013/201348/) Federal Reserve Board, FEDS 2013-48.
- Zhao, Y. (2026). [Preying on leveraged ETFs](https://arxiv.org/abs/2608.03703). arXiv:2608.03703.
