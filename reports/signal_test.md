# The signal test

Period: development, 2017-2023. Specification `01b447e6ff970b88`, code `07771d0`.

The effect is `c` times the average size of the day's return: how much more a trade in the day's direction earns when flow intensity is one standard deviation higher. It leaves out `e`, what intensity adds whichever way the day went. Flow counts ProShares funds only, because Direxion publishes no daily history. The row with Direxion uses estimates from its quarterly filings.

This corrects the first run (code `255fdec`): 51 opening prices came from an exchange the fund isn't listed on, and the first session with a full 20-day window was left out. The first run gave H1 -0.91 bp, H2-open +4.49 bp, H2-close +5.79 bp, and none passed.

## H1: does not pass

Predicted: positive. Needs p below 0.05.

| Sample | Effect, bp | 95% interval | One-sided p | Years with the predicted sign | Rows |
|---|---|---|---|---|---|
| **Primary** | -0.91 | -3.10 to +1.29 | 0.791 | 2 of 7 | 6,957 |
| Placebo: afternoon | -0.80 | -1.67 to +0.07 | 0.964 | 3 of 7 | 6,900 |
| Placebo: unrelated | -0.98 | -3.67 to +1.71 | 0.762 | 2 of 7 | 5,212 |
| Placebo: midcap | -0.90 | -3.62 to +1.82 | 0.742 | 3 of 7 | 1,739 |
| Beside: lag-1 | -0.73 | -3.08 to +1.62 | 0.729 | 2 of 7 | 6,957 |
| Beside: with-direxion | -1.11 | -3.49 to +1.28 | 0.819 | 2 of 7 | 5,334 |
| Beside: without-10-largest | -0.20 | -2.33 to +1.94 | 0.572 | 2 of 7 | 6,917 |

Significant: no. Stable across years: no. Placebos clean: no.

## H2-open: does not pass

Predicted: negative. Needs p below 0.025.

| Sample | Effect, bp | 95% interval | One-sided p | Years with the predicted sign | Rows |
|---|---|---|---|---|---|
| **Primary** | +4.48 | +0.02 to +8.95 | 0.976 | 2 of 7 | 6,951 |
| Placebo: unrelated | +4.70 | +0.18 to +9.22 | 0.979 | 3 of 7 | 5,206 |
| Placebo: midcap | +3.15 | -2.06 to +8.36 | 0.882 | 4 of 7 | 1,738 |
| Beside: lag-1 | +3.95 | -0.29 to +8.19 | 0.966 | 2 of 7 | 6,951 |
| Beside: with-direxion | +4.70 | +0.66 to +8.74 | 0.989 | 1 of 7 | 5,327 |
| Beside: without-10-largest | +5.06 | +0.25 to +9.87 | 0.980 | 2 of 7 | 6,911 |

Significant: no. Stable across years: no. Placebos clean: no.

## H2-close: does not pass

Predicted: negative. Needs p below 0.025.

| Sample | Effect, bp | 95% interval | One-sided p | Years with the predicted sign | Rows |
|---|---|---|---|---|---|
| **Primary** | +5.79 | +0.11 to +11.47 | 0.977 | 1 of 7 | 6,950 |
| Placebo: unrelated | +2.43 | -3.96 to +8.81 | 0.772 | 4 of 7 | 5,201 |
| Placebo: midcap | +6.19 | -1.07 to +13.46 | 0.953 | 4 of 7 | 1,737 |
| Beside: lag-1 | +5.12 | -0.51 to +10.75 | 0.963 | 0 of 7 | 6,950 |
| Beside: with-direxion | +6.09 | +0.47 to +11.71 | 0.983 | 0 of 7 | 5,328 |
| Beside: without-10-largest | +5.30 | -0.86 to +11.46 | 0.954 | 1 of 7 | 6,910 |

Significant: no. Stable across years: no. Placebos clean: no.
