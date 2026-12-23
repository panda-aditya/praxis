# Step A: could the test find an effect?

Written before any result was read. Each day's outcomes had their direction drawn at random, 1,000 times, and an effect of a known size was added. An effect of X bp means a trade earns X bp more when flow intensity is one standard deviation above usual.

6,956 rows on 1,739 days.

Share of simulations that pass all of G1 (in brackets: the significance mark alone):

| Effect | H1 | H2-open | H2-close |
|---|---|---|---|
| 0 bp | 0% (6%) | 0% (5%) | 0% (3%) |
| 1 bp | 10% (26%) | 2% (9%) | 1% (6%) |
| 2 bp | 39% (54%) | 7% (16%) | 2% (11%) |
| 3 bp | 69% (86%) | 17% (26%) | 8% (18%) |
| 5 bp | 81% (100%) | 46% (55%) | 23% (33%) |

The plan asks whether an effect of about 2 bp could be found. For H1, H2-open, H2-close it mostly could not, so a failure there is inconclusive and doesn't show that there is no effect.

How much flow intensity varies, and how closely the signal follows the day's return:

| ETF | Rows | Intensity, spread relative to its mean | Correlation of day's return and pressure |
|---|---|---|---|
| QQQ | 1,739 | 0.31 | 0.93 |
| SPY | 1,739 | 0.26 | 0.93 |
| IWM | 1,739 | 0.23 | 0.96 |
| DIA | 1,739 | 0.30 | 0.92 |

The other regressors leave 64% of `z(I) * r_day` unexplained.
