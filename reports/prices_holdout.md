# Price checks

Sessions from 2024-01-02 to 2026-12-22. Written by `jobs/check_prices.py`.

| ETF | Missing minutes | No trade in the 5 minutes before the signal | No closing auction | No opening auction | Auction vs last minute, median bp | Closes off by over 5 bp from a second source |
|---|---|---|---|---|---|---|
| QQQ | 0 (0.00%) | 0 | 1 | 1 | 0.69 | 0 of 746 (0 unexplained) |
| SPY | 0 (0.00%) | 0 | 1 | 0 | 0.71 | 0 of 746 (0 unexplained) |
| IWM | 0 (0.00%) | 0 | 1 | 0 | 0.97 | 0 of 746 (0 unexplained) |
| DIA | 1,008 (0.35%) | 0 | 1 | 0 | 0.62 | 0 of 746 (0 unexplained) |
| SOXX | 925 (0.32%) | 0 | 0 | 0 | 1.63 | 0 of 747 (0 unexplained) |
| XLP | 12 (0.00%) | 0 | 0 | 0 | 1.28 | 0 of 747 (0 unexplained) |
| VIG | 11,624 (4.01%) | 0 | 0 | 0 | 1.27 | 0 of 747 (0 unexplained) |
| USMV | 5,815 (2.00%) | 0 | 2 | 0 | 2.13 | 0 of 745 (0 unexplained) |
| MDY | 30,043 (10.36%) | 0 | 1 | 0 | 0.79 | 0 of 746 (0 unexplained) |

- A missing minute is one the vendor has no bar for. That normally means no trade, but a gap in the vendor's data would look the same. It is never filled in.
- A session without a listing auction has no official close here, so no trade can exit in it.
- Unexplained means a close that matches neither the second source nor the last trade on any exchange.
- Dividends the vendor missed or repeated are corrected in `praxis/market/dividend_fixes.csv`.

Failures: 0.
