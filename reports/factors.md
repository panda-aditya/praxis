# Factor research

Month ends 2017-01-31 to 2025-12-31 (108 dates). Scores are winsorised, ranked and sector-neutralised; returns are total returns to the next month end.

| factor | periods | mean IC | mean rank IC | t | rank IC > 0 | top - bottom |
|---|---|---|---|---|---|---|
| momentum | 107 | -0.0004 | -0.0008 | -0.05 | 49% | -0.06% |
| reversal | 107 | +0.0044 | +0.0059 | +0.41 | 51% | +0.07% |
| earnings_yield | 107 | +0.0072 | +0.0129 | +1.05 | 54% | +0.07% |
| book_to_price | 107 | -0.0108 | -0.0122 | -0.84 | 46% | -0.23% |
| gross_profitability | 107 | +0.0133 | +0.0188 | +2.16 | 57% | +0.26% |
| low_accruals | 107 | +0.0009 | -0.0023 | -0.37 | 46% | +0.04% |
| low_leverage | 107 | -0.0135 | -0.0130 | -1.60 | 38% | -0.20% |
| low_volatility | 107 | -0.0037 | +0.0011 | +0.05 | 50% | -0.28% |

## Decay (mean rank IC by horizon in months)

| factor | 1m | 3m | 6m | 12m |
|---|---|---|---|---|
| momentum | -0.0008 | +0.0008 | +0.0089 | +0.0127 |
| reversal | +0.0059 | -0.0042 | -0.0066 | -0.0035 |
| earnings_yield | +0.0129 | +0.0146 | +0.0181 | +0.0069 |
| book_to_price | -0.0122 | -0.0278 | -0.0418 | -0.0652 |
| gross_profitability | +0.0188 | +0.0310 | +0.0418 | +0.0552 |
| low_accruals | -0.0023 | -0.0053 | -0.0071 | +0.0014 |
| low_leverage | -0.0130 | -0.0183 | -0.0272 | -0.0358 |
| low_volatility | +0.0011 | +0.0077 | +0.0194 | +0.0505 |

## Coverage (scored member-months)

| factor | share |
|---|---|
| momentum | 99% |
| reversal | 100% |
| earnings_yield | 94% |
| book_to_price | 95% |
| gross_profitability | 61% |
| low_accruals | 98% |
| low_leverage | 99% |
| low_volatility | 100% |

gross_profitability is defined only for companies that report a cost of revenue or gross profit. Banks, insurers, utilities, telecoms, railroads, REITs and hospital operators mostly report operating costs by type instead, so the factor is missing for them by construction (about 72% coverage outside financials). The portfolio still scores those stocks: a stock needs 3 of the 8 factors.
