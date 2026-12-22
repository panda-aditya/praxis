# Factor research

Month ends 2017-01-31 to 2025-12-31 (108 dates). Scores are winsorised, ranked and sector-neutralised; returns are total returns to the next month end.

| factor | periods | mean IC | mean rank IC | t | rank IC > 0 | top - bottom |
|---|---|---|---|---|---|---|
| momentum | 107 | -0.0006 | -0.0010 | -0.06 | 49% | -0.06% |
| reversal | 107 | +0.0046 | +0.0060 | +0.42 | 51% | +0.08% |
| earnings_yield | 107 | +0.0071 | +0.0128 | +1.05 | 54% | +0.07% |
| book_to_price | 107 | -0.0107 | -0.0121 | -0.83 | 46% | -0.23% |
| gross_profitability | 107 | +0.0132 | +0.0187 | +2.15 | 57% | +0.26% |
| low_accruals | 107 | +0.0009 | -0.0024 | -0.38 | 46% | +0.04% |
| low_leverage | 107 | -0.0136 | -0.0130 | -1.59 | 38% | -0.21% |
| low_volatility | 107 | -0.0035 | +0.0015 | +0.07 | 50% | -0.27% |

## Decay (mean rank IC by horizon in months)

| factor | 1m | 3m | 6m | 12m |
|---|---|---|---|---|
| momentum | -0.0010 | +0.0007 | +0.0087 | +0.0128 |
| reversal | +0.0060 | -0.0041 | -0.0065 | -0.0036 |
| earnings_yield | +0.0128 | +0.0145 | +0.0180 | +0.0069 |
| book_to_price | -0.0121 | -0.0279 | -0.0420 | -0.0655 |
| gross_profitability | +0.0187 | +0.0311 | +0.0419 | +0.0555 |
| low_accruals | -0.0024 | -0.0053 | -0.0072 | +0.0011 |
| low_leverage | -0.0130 | -0.0183 | -0.0274 | -0.0362 |
| low_volatility | +0.0015 | +0.0086 | +0.0205 | +0.0516 |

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
