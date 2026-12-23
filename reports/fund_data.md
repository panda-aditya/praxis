# Fund data checks

Made by `jobs/fund_report.py`. Assets only: no return is calculated here.

## ProShares (daily, the primary sample)

- **Coverage:** 25 funds, every session from 2015-12-01 to 2026-12-22; 0 missing.
- **Assets against NAV times shares:** at most 0.63% apart (SMDD).
- **Assets against the funds' SEC filings:** 532 quarterly reports from 19 funds, at most 0.08% apart (SMDD, 2019-11-30).

  A filing leaves out shares created or redeemed on its own date, so it is compared with that day's NAV times the previous session's shares. 175 of the reports fall on a day when shares changed by more than 1%. On those, the earlier shares match within 0.02%, and the same day's shares are never closer than 1.02%.

  The daily file includes those new shares at once. The signal assumes the fund rebalances that larger amount the next session. No filing confirms it.

Forced trading for a 1% index move, in $ millions:

| Traded ETF | 2016-01-04 | 2019-12-31 | 2023-12-29 |
|---|---|---|---|
| QQQ | 173.5 | 460.9 | 1,756.7 |
| SPY | 272.2 | 319.3 | 453.6 |
| DIA | 53.3 | 76.1 | 111.9 |
| IWM | 34.7 | 27.2 | 53.5 |
| MDY | 5.7 | 5.2 | 5.4 |

## Direxion (quarterly, the secondary sample)

| Fund | Filings | First quarter | Last quarter | Days until public |
|---|---|---|---|---|
| SOXL | 28 | 2019-10-31 | 2026-07-31 | 56 to 63 |
| SOXS | 28 | 2019-10-31 | 2026-07-31 | 56 to 63 |
| SPXL | 28 | 2019-10-31 | 2026-07-31 | 56 to 63 |
| SPXS | 28 | 2019-10-31 | 2026-07-31 | 56 to 63 |
| TNA | 28 | 2019-10-31 | 2026-07-31 | 56 to 63 |
| TZA | 28 | 2019-10-31 | 2026-07-31 | 56 to 63 |

## Leverage and index of each fund

395 of the 395 prospectuses since 2015 that state an objective agree with `praxis/funds/leverage.csv`. Each one is listed in `leverage_evidence.json`, with the filing that states the date of each change.

## When ProShares publishes

**Still open.** Measuring it needs saved copies from at least two days. Until then, no row's publication time is proven, and reading one requires stating how many sessions to wait.
