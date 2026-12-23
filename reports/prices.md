# Price checks

Sessions from 2016-01-04 to 2023-12-29. Written by `jobs/check_prices.py`.

| ETF | Missing minutes | No trade in the 5 minutes before the signal | No closing auction | No opening auction | Auction vs last minute, median bp | Closes off by over 5 bp from a second source |
|---|---|---|---|---|---|---|
| QQQ | 115 (0.01%) | 0 | 0 | 0 | 1.12 | 0 of 2012 (0 unexplained) |
| SPY | 74 (0.01%) | 0 | 0 | 0 | 0.92 | 11 of 2012 (0 unexplained) |
| IWM | 74 (0.01%) | 0 | 2 | 2 | 1.39 | 13 of 2010 (2 unexplained) |
| DIA | 3,707 (0.47%) | 0 | 1 | 0 | 0.85 | 2 of 2011 (0 unexplained) |
| SOXX | 100,620 (12.87%) | 2 | 1 | 1 | 3.21 | 1 of 2011 (1 unexplained) |
| XLP | 348 (0.04%) | 0 | 2 | 2 | 1.78 | 36 of 2010 (0 unexplained) |
| VIG | 34,136 (4.37%) | 0 | 3 | 0 | 1.24 | 0 of 2009 (0 unexplained) |
| USMV | 14,593 (1.87%) | 0 | 3 | 1 | 1.94 | 4 of 2009 (1 unexplained) |
| MDY | 64,570 (8.26%) | 0 | 1 | 0 | 0.9 | 12 of 2011 (0 unexplained) |

- A missing minute is one the vendor has no bar for. That normally means no trade, but a gap in the vendor's data would look the same. It is never filled in.
- A session without a listing auction has no official close here, so no trade can exit in it.
- NYSE Arca's closing auction failed on 20 March 2017.
- On 12 August 2019 the consolidated tape broke, and some auctions were reported after 20:00 New York time. They count as known only from then.
- Almost every close that differs from the second source is in 2016, where that source gives the last trade on any exchange and this data gives the closing auction.
- Unexplained means a close that matches neither the second source nor the last trade on any exchange.
- Dividends the vendor missed or repeated are corrected in `praxis/market/dividend_fixes.csv`.

Failures: 0.
