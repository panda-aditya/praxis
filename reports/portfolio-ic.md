# factor-portfolio: backtest 2017-01-03 to 2025-12-31

Net of trading costs and borrow. Paper simulation, not real money.

| measure | value |
|---|---|
| total return | +5.34% |
| annual return | +0.68% |
| annual volatility | 4.48% |
| Sharpe (annualised, net) | 0.15 |
| max drawdown | -15.95% |
| annual turnover | 6.0x |
| trading costs | $2,944 |
| borrow costs | $2,374 |
| configurations tried (trial registry) | 10 |
| Sharpe the best of them would show by luck (daily) | 0.0250 |
| deflated Sharpe | 0.231 |

## By period

| period | days | annual return | Sharpe |
|---|---|---|---|
| 2017-01-01 to 2022-12-31 | 1509 | +2.66% | 0.59 |
| 2023-01-01 to 2025-12-31 | 752 | -3.29% | -0.76 |

## Return by source (106 holding periods, at start-of-period weights)

| source | return |
|---|---|
| market | -0.00% |
| factor: book_to_price | -2.03% |
| factor: earnings_yield | +3.11% |
| factor: gross_profitability | +4.69% |
| factor: low_accruals | -1.74% |
| factor: low_leverage | +0.94% |
| factor: low_volatility | -0.52% |
| factor: momentum | +2.42% |
| factor: reversal | +2.12% |
| specific | +1.60% |
| **total** | +10.59% |

## Return by sector

| sector | return |
|---|---|
| BusEq | -2.77% |
| Chems | -5.17% |
| Durbl | -0.15% |
| Enrgy | +3.90% |
| Hlth | +0.15% |
| Manuf | +3.80% |
| Money | +5.87% |
| NoDur | +3.28% |
| Other | -0.22% |
| Shops | +4.06% |
| Telcm | -1.26% |
| Utils | -0.79% |
| unknown | -0.11% |

## Exposures at the last rebalance (2025-11-28)

Gross 1.00, net +0.0000, beta +0.0000.

| factor | exposure |
|---|---|
| book_to_price | +0.050 |
| earnings_yield | +0.909 |
| gross_profitability | +0.555 |
| low_accruals | -0.108 |
| low_leverage | -0.266 |
| low_volatility | +0.092 |
| momentum | +0.734 |
| reversal | -0.064 |

| sector | net weight |
|---|---|
| BusEq | +0.0000 |
| Chems | +0.0000 |
| Durbl | -0.0000 |
| Enrgy | -0.0000 |
| Hlth | -0.0000 |
| Manuf | -0.0000 |
| Money | +0.0000 |
| NoDur | -0.0000 |
| Other | +0.0000 |
| Shops | +0.0000 |
| Telcm | +0.0000 |

| factor | composite weight (trailing IC) |
|---|---|
| momentum | 0.405 |
| reversal | 0.000 |
| earnings_yield | 0.311 |
| book_to_price | 0.000 |
| gross_profitability | 0.284 |
| low_accruals | 0.000 |
| low_leverage | 0.000 |
| low_volatility | 0.000 |
