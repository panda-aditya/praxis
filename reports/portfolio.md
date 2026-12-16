# factor-portfolio: backtest 2017-01-03 to 2025-12-31

Net of trading costs and borrow. Paper simulation, not real money.

| measure | value |
|---|---|
| total return | +7.42% |
| annual return | +0.87% |
| annual volatility | 3.88% |
| Sharpe (annualised, net) | 0.23 |
| max drawdown | -8.74% |
| annual turnover | 4.2x |
| trading costs | $1,914 |
| borrow costs | $2,186 |
| configurations tried (trial registry) | 23 |
| Sharpe the best of them would show by luck (daily) | 0.0321 |
| deflated Sharpe | 0.196 |

## By period

| period | days | annual return | Sharpe |
|---|---|---|---|
| 2017-01-01 to 2022-12-31 | 1509 | +0.47% | 0.12 |
| 2023-01-01 to 2025-12-31 | 752 | +1.68% | 0.42 |

## Return by source (106 holding periods, at start-of-period weights)

Hypothetical: the target weights' close-to-close returns, before costs and without missed fills or the overnight move before the first fill, so it does not add up to the net return above.

| source | return |
|---|---|
| market | -0.00% |
| factor: book_to_price | -6.29% |
| factor: earnings_yield | +0.66% |
| factor: gross_profitability | +2.28% |
| factor: low_accruals | -1.82% |
| factor: low_leverage | -1.51% |
| factor: low_volatility | +0.77% |
| factor: momentum | +3.54% |
| factor: reversal | +0.02% |
| specific | +12.31% |
| **total** | +9.98% |

## Return by sector

| sector | return |
|---|---|
| BusEq | -6.71% |
| Chems | +1.71% |
| Durbl | -1.25% |
| Enrgy | +2.73% |
| Hlth | -3.51% |
| Manuf | +4.05% |
| Money | +3.24% |
| NoDur | +5.06% |
| Other | +2.71% |
| Shops | +1.37% |
| Telcm | +2.84% |
| Utils | -2.44% |
| unknown | +0.17% |

## Exposures at the last rebalance (2025-11-28)

Gross 1.00, net +0.0000, beta +0.0000.

| factor | exposure |
|---|---|
| book_to_price | +0.702 |
| earnings_yield | +0.605 |
| gross_profitability | +0.202 |
| low_accruals | +0.788 |
| low_leverage | +0.727 |
| low_volatility | +0.200 |
| momentum | +0.263 |
| reversal | +0.261 |

| sector | net weight |
|---|---|
| BusEq | +0.0000 |
| Chems | +0.0000 |
| Enrgy | -0.0000 |
| Hlth | +0.0000 |
| Manuf | -0.0000 |
| Money | -0.0000 |
| NoDur | +0.0000 |
| Other | +0.0000 |
| Shops | -0.0000 |
| Telcm | -0.0000 |
| Utils | -0.0000 |
