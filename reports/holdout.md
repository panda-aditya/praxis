# The holdout

2024-01-02 to 2026-12-22, opened once. Specification `01b447e6ff970b88`, code `43564f9`. Neither hypothesis passed on the development period, so no strategy was run, and nothing here can change that. It only shows whether the estimates look the same on new data.

The effect is `c` times the average size of the day's return: how much more a trade in the day's direction earns when flow intensity is one standard deviation higher. It leaves out `e`, what intensity adds whichever way the day went. Flow counts ProShares funds only, because Direxion publishes no daily history. The row with Direxion uses estimates from its quarterly filings.

## H1

Predicted: positive. Development -0.91 bp, holdout +0.35 bp: opposite signs, and the predicted one in the holdout.

| Sample | Effect, bp | 95% interval | One-sided p | Years with the predicted sign | Rows |
|---|---|---|---|---|---|
| **Primary** | +0.35 | -0.73 to +1.43 | 0.262 | 2 of 3 | 2,984 |
| Placebo: afternoon | +0.26 | -0.46 to +0.98 | 0.242 | 2 of 3 | 2,960 |
| Placebo: unrelated | +0.57 | -0.46 to +1.60 | 0.139 | 2 of 3 | 2,239 |
| Placebo: midcap | +1.01 | -0.20 to +2.21 | 0.051 | 3 of 3 | 746 |
| Beside: lag-1 | +0.35 | -0.71 to +1.41 | 0.257 | 2 of 3 | 2,984 |
| Beside: with-direxion | -0.10 | -1.38 to +1.19 | 0.559 | 1 of 3 | 3,731 |
| Beside: without-10-largest | +0.53 | -0.49 to +1.54 | 0.154 | 2 of 3 | 2,944 |

## H2-open

Predicted: negative. Development +4.48 bp, holdout +0.97 bp: the same sign, and not the predicted one in the holdout.

| Sample | Effect, bp | 95% interval | One-sided p | Years with the predicted sign | Rows |
|---|---|---|---|---|---|
| **Primary** | +0.97 | -2.90 to +4.83 | 0.688 | 1 of 3 | 2,979 |
| Placebo: unrelated | -0.78 | -3.01 to +1.45 | 0.246 | 3 of 3 | 2,236 |
| Placebo: midcap | +5.88 | +1.36 to +10.40 | 0.995 | 0 of 3 | 745 |
| Beside: lag-1 | +1.18 | -2.77 to +5.12 | 0.721 | 1 of 3 | 2,979 |
| Beside: with-direxion | +1.38 | -3.93 to +6.69 | 0.695 | 1 of 3 | 3,725 |
| Beside: without-10-largest | -0.90 | -4.08 to +2.28 | 0.289 | 2 of 3 | 2,939 |

## H2-close

Predicted: negative. Development +5.79 bp, holdout +2.16 bp: the same sign, and not the predicted one in the holdout.

| Sample | Effect, bp | 95% interval | One-sided p | Years with the predicted sign | Rows |
|---|---|---|---|---|---|
| **Primary** | +2.16 | -2.76 to +7.07 | 0.805 | 1 of 3 | 2,976 |
| Placebo: unrelated | -2.00 | -5.09 to +1.08 | 0.101 | 2 of 3 | 2,234 |
| Placebo: midcap | +4.02 | -1.97 to +10.02 | 0.906 | 1 of 3 | 744 |
| Beside: lag-1 | +2.65 | -2.21 to +7.51 | 0.858 | 1 of 3 | 2,976 |
| Beside: with-direxion | +2.90 | -3.40 to +9.19 | 0.817 | 1 of 3 | 3,722 |
| Beside: without-10-largest | -0.35 | -5.17 to +4.47 | 0.444 | 1 of 3 | 2,936 |
