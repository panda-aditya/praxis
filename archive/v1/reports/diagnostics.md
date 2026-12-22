# Diagnostics of the live strategy

The registered baseline (equal-weight composite of 8 factors, monthly, dollar-, beta- and sector-neutral), 2017-01-01 to 2025-12-31, 107 decisions. This report measures the incumbent; it records no trial and selects nothing.

## 0. The backtest by year

The actual backtest equity, with costs, by calendar year.

| year | return |
|---|---|
| 2017 | +1.55% |
| 2018 | +0.77% |
| 2019 | -2.72% |
| 2020 | -2.44% |
| 2021 | +9.43% |
| 2022 | -3.65% |
| 2023 | -0.88% |
| 2024 | +1.89% |
| 2025 | +3.86% |

Final equity 107,420 on 100,000.

## 1. What the scores forecast

Mean monthly rank IC (t-statistic) of each factor's score at the month-end decision.
*Close to close* starts at the decision close, as the factor report does. *Executable* starts at the next session's opening auction, the first price the strategy can trade, and ends at the opening auction after the next decision. *Month k* is the executable return of the k-th month after the decision, for the same score: how long the forecast lasts.

| score | close to close, 1m | executable, 1m | executable, month 2 | executable, month 3 | executable, month 4 |
|---|---|---|---|---|---|
| momentum | -0.0002 (-0.01) | +0.0001 (+0.01) | -0.0004 (-0.02) | -0.0003 (-0.02) | +0.0019 (+0.12) |
| reversal | +0.0061 (+0.42) | +0.0053 (+0.36) | -0.0068 (-0.57) | -0.0027 (-0.18) | +0.0093 (+0.70) |
| earnings_yield | +0.0120 (+0.97) | +0.0135 (+1.09) | +0.0097 (+0.80) | +0.0125 (+1.05) | +0.0103 (+0.85) |
| book_to_price | -0.0139 (-0.96) | -0.0129 (-0.90) | -0.0146 (-1.02) | -0.0135 (-0.95) | -0.0126 (-0.89) |
| gross_profitability | +0.0187 (+2.13) | +0.0184 (+2.08) | +0.0178 (+1.98) | +0.0193 (+2.10) | +0.0181 (+1.95) |
| low_accruals | -0.0024 (-0.37) | -0.0029 (-0.45) | +0.0000 (+0.01) | -0.0021 (-0.34) | -0.0015 (-0.23) |
| low_leverage | -0.0129 (-1.57) | -0.0122 (-1.47) | -0.0112 (-1.35) | -0.0125 (-1.51) | -0.0131 (-1.58) |
| low_volatility | +0.0032 (+0.15) | +0.0025 (+0.12) | +0.0019 (+0.09) | +0.0019 (+0.09) | +0.0012 (+0.06) |
| composite | +0.0001 (+0.01) | +0.0005 (+0.05) | -0.0075 (-0.76) | -0.0055 (-0.57) | +0.0028 (+0.27) |

106 months. 1280 stock-months were left out of the executable labels because a split or payout went ex at their entry or exit open.

## 2. From scores to holdings

- Rank correlation of the composite score with the target weight, over the names the risk model kept (zero weights included): mean +0.556 over 107 rebalances.
- Share of long gross in the top composite quintile: +77.8%; share of short gross in the bottom quintile: +92.8%.
- Realised gross exposure: mean +94.2% of equity; net exposure: mean +0.37%, mean absolute +1.31%.

Orders filled and not filled, by year:

| year | filled | no bar | open beyond limit | fill rate |
|---|---|---|---|---|
| 2017 | 833 | 1 | 4 | +99.4% |
| 2018 | 862 | 0 | 2 | +99.8% |
| 2019 | 849 | 1 | 3 | +99.5% |
| 2020 | 941 | 0 | 20 | +97.9% |
| 2021 | 936 | 0 | 4 | +99.6% |
| 2022 | 885 | 0 | 5 | +99.4% |
| 2023 | 822 | 1 | 7 | +99.0% |
| 2024 | 844 | 0 | 7 | +99.2% |
| 2025 | 913 | 0 | 3 | +99.7% |

## 3. What the book is exposed to

Exposure to a score is the sum of weight times z-score across the target book, so +0.10 means the book leans 0.1 standard deviations of that score per unit of equity. Volatility exposure is the low_volatility row (positive means low volatility is held long). Yearly means of the month-end target books, and the last one.

| exposure | 2017 | 2018 | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | last |
|---|---|---|---|---|---|---|---|---|---|---|
| book_to_price | +0.90 | +0.64 | +0.65 | +0.91 | +0.82 | +0.92 | +0.93 | +0.76 | +0.64 | +0.70 |
| earnings_yield | +0.56 | +0.47 | +0.49 | +0.71 | +0.63 | +0.62 | +0.78 | +0.59 | +0.55 | +0.61 |
| gross_profitability | +0.41 | +0.42 | +0.42 | +0.24 | +0.30 | +0.39 | +0.22 | +0.26 | +0.32 | +0.20 |
| low_accruals | +0.43 | +0.47 | +0.64 | +0.50 | +0.52 | +0.42 | +0.31 | +0.48 | +0.60 | +0.79 |
| low_leverage | +1.00 | +1.01 | +0.85 | +0.84 | +0.89 | +0.87 | +0.94 | +0.80 | +0.77 | +0.73 |
| low_volatility | +0.28 | +0.41 | +0.27 | +0.17 | +0.15 | +0.13 | +0.22 | +0.40 | +0.28 | +0.20 |
| momentum | +0.31 | +0.46 | +0.32 | +0.24 | +0.32 | +0.28 | +0.31 | +0.39 | +0.28 | +0.26 |
| reversal | +0.34 | +0.28 | +0.34 | +0.38 | +0.29 | +0.36 | +0.27 | +0.28 | +0.33 | +0.26 |
| size (log market cap) | -0.41 | -0.24 | -0.42 | -0.25 | -0.31 | -0.27 | -0.28 | -0.25 | -0.32 | -0.45 |
| beta (model) | -0.00 | +0.00 | -0.00 | -0.00 | -0.00 | +0.00 | -0.00 | -0.00 | -0.00 | +0.00 |
| net | -0.00 | +0.00 | -0.00 | -0.00 | -0.00 | +0.00 | -0.00 | -0.00 | -0.00 | +0.00 |
| gross | +1.00 | +1.00 | +1.00 | +1.00 | +1.00 | +1.00 | +1.00 | +1.00 | +1.00 | +1.00 |
| weight with no market cap | +0.09 | +0.13 | +0.14 | +0.10 | +0.11 | +0.07 | +0.06 | +0.13 | +0.16 | +0.19 |

## 4. Where the target book earned and lost (hypothetical)

Each month-end target book held from the next opening auction to the one after the next decision, at the executable labels, with no costs, fills or carried positions: a measure of what the forecasts were worth, not the backtest. Monthly contributions are summed, in percent of equity.

- Sum over all months: executable +11.32%, close to close +9.98%. The difference is the overnight move from each decision close to the next opening auction.

| year | long side | short side | total |
|---|---|---|---|
| 2017 | +7.78% | -5.88% | +1.89% |
| 2018 | -0.53% | -0.15% | -0.68% |
| 2019 | +2.98% | -3.65% | -0.67% |
| 2020 | +13.50% | -14.68% | -1.18% |
| 2021 | +19.93% | -9.37% | +10.56% |
| 2022 | +1.98% | -6.38% | -4.40% |
| 2023 | +5.45% | -3.69% | +1.76% |
| 2024 | +9.05% | -6.72% | +2.33% |
| 2025 | +10.03% | -8.32% | +1.71% |

| sector | long side | short side | total |
|---|---|---|---|
| NoDur | +3.54% | +2.14% | +5.68% |
| Manuf | +9.63% | -5.97% | +3.66% |
| Money | +8.04% | -4.64% | +3.40% |
| Enrgy | +8.32% | -4.92% | +3.40% |
| Other | +16.96% | -14.58% | +2.39% |
| Telcm | +1.23% | +0.97% | +2.21% |
| Shops | +6.06% | -4.57% | +1.48% |
| Chems | +2.63% | -1.29% | +1.33% |
| unknown | -0.28% | +0.44% | +0.16% |
| Utils | +1.98% | -3.58% | -1.60% |
| Durbl | -0.10% | -1.54% | -1.63% |
| Hlth | +0.09% | -4.11% | -4.02% |
| BusEq | +12.06% | -17.21% | -5.15% |

| names | total |
|---|---|
| with gross profitability | +0.35% |
| without | +10.96% |

## 5. Does the risk model forecast the book's volatility?

At each rebalance, the risk model's annualised volatility for the target book (Ledoit-Wolf on the last 252 sessions, as the strategy uses), against the realised annualised volatility of daily equity until the next rebalance. Missing returns are counted as zero by the risk model; the last column is their weight-weighted share for the names held.

| year | forecast | realised | realised / forecast | missing returns |
|---|---|---|---|---|
| 2017 | +3.3% | +3.3% | 0.99 | +0.00% |
| 2018 | +3.2% | +3.6% | 1.13 | +0.05% |
| 2019 | +3.0% | +3.2% | 1.07 | +0.00% |
| 2020 | +3.7% | +4.8% | 1.28 | +0.02% |
| 2021 | +3.6% | +3.5% | 0.97 | +0.00% |
| 2022 | +3.4% | +3.8% | 1.12 | +0.00% |
| 2023 | +3.4% | +3.6% | 1.05 | +0.00% |
| 2024 | +3.4% | +4.1% | 1.20 | +0.00% |
| 2025 | +3.6% | +4.1% | 1.12 | +0.02% |

Across 107 rebalances: mean forecast +3.4%, mean realised +3.8%, correlation of forecast with realised +0.25.

## 6. Beta to the S&P 500 (SPY)

Daily strategy returns regressed on SPY's daily price returns.

- Whole period: beta +0.016, correlation +0.07, 2261 days.

| year | beta | correlation |
|---|---|---|
| 2017 | +0.011 | +0.02 |
| 2018 | +0.001 | +0.00 |
| 2019 | +0.036 | +0.13 |
| 2020 | +0.025 | +0.16 |
| 2021 | +0.031 | +0.12 |
| 2022 | +0.002 | +0.01 |
| 2023 | -0.003 | -0.01 |
| 2024 | +0.001 | +0.00 |
| 2025 | +0.022 | +0.10 |
