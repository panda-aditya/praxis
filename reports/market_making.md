# Market making on Nasdaq ITCH sample days (P16)

Historical simulation on Nasdaq TotalView-ITCH sample days, replayed inside Fulcrum with the strategy's orders holding a modelled place in each price's queue. No market impact and no latency are modelled; inventory is marked at each day's last mid. About 20 sample days cannot support claims about market regimes.

Quotes: 100 shares at the best bid and ask, moved back 1 tick per 100 shares of inventory, with a 500-share limit. Adverse selection is the mid's move over 10 seconds after each fill. P&L splits exactly into spread capture (fill against the mid just before), adverse selection (the mid's move over the horizon) and inventory (the move from then to the day's last mid).

## Every day, without the signal

| Stock | Days | Quotes | Fill rate | Shares | Queue ahead at quote (median) | Queue ahead per fill (median of daily medians) | Spread capture | Adverse selection | Inventory | Total |
|---|---|---|---|---|---|---|---|---|---|---|
| AAPL | 22 | 3,586,087 | 2.9% | 14,617,760 | 100 | 100 | $132,470.74 | $-181,739.34 | $-1,526.32 | $-50,794.92 |
| AMZN | 22 | 2,749,950 | 1.5% | 6,952,171 | 52 | 75 | $110,804.95 | $-141,653.30 | $-2,618.20 | $-33,466.56 |
| GOOG | 22 | 3,440,779 | 0.7% | 4,122,341 | 35 | 72 | $106,116.61 | $-129,648.96 | $4,293.28 | $-19,239.06 |
| INTC | 22 | 2,245,001 | 5.2% | 13,811,596 | 898 | 300 | $109,146.07 | $-141,491.77 | $190.80 | $-32,154.90 |
| MSFT | 22 | 2,869,571 | 2.5% | 10,669,365 | 43 | 40 | $139,591.13 | $-185,032.50 | $1,633.05 | $-43,808.32 |

## Test days, with and without the P14 signal (k = 10 events)

The signal withdraws the bid when the classifier predicts the mid falls, and the ask when it predicts a rise.

| Stock | Variant | Shares | Spread capture | Adverse selection | Inventory | Total |
|---|---|---|---|---|---|---|
| AAPL | without | 8,912,000 | $89,833.90 | $-117,751.40 | $254.66 | $-27,662.84 |
| AAPL | with signal | 8,391,727 | $78,200.00 | $-104,174.55 | $993.76 | $-24,980.79 |
| AMZN | without | 6,728,518 | $63,135.49 | $-84,601.88 | $713.41 | $-20,752.98 |
| AMZN | with signal | 6,729,865 | $63,154.13 | $-84,523.13 | $646.82 | $-20,722.19 |
| GOOG | without | 3,973,082 | $75,090.79 | $-86,765.28 | $3,139.99 | $-8,534.49 |
| GOOG | with signal | 3,973,257 | $75,091.01 | $-86,474.47 | $3,315.39 | $-8,068.07 |
| INTC | without | 10,853,811 | $93,968.42 | $-118,171.78 | $221.05 | $-23,982.31 |
| INTC | with signal | 7,774,992 | $52,632.97 | $-71,910.76 | $383.00 | $-18,894.78 |
| MSFT | without | 4,415,899 | $102,698.31 | $-129,511.38 | $2,539.14 | $-24,273.94 |
| MSFT | with signal | 1,328,971 | $23,330.36 | $-30,480.56 | $-527.65 | $-7,677.86 |

## Limits

- The queue position is modelled from the recorded book (Fulcrum's queue rule): an order joins the back of its price and moves up as orders ahead of it cancel or trade.
- Hidden orders and auctions are left out and fill nothing. Trading halts are not modelled: the simulation ignores the feed's trading-state messages, so it could fill a quote during a halt.
- A real order would have changed the book and other traders' behaviour; here it does not.
- Nasdaq's sample files are used for non-commercial research; only summary results are published, never the data.
