# The signal test

Period: development, 2017-2023. Specification `01b447e6ff970b88`, code `255fdec`. The effect is what one standard deviation more flow intensity adds to a trade in the day's direction, on an average day.

## H1: does not pass

Predicted: positive. Needs p below 0.05.

| Sample | Effect, bp | 95% interval | One-sided p | Years with the predicted sign | Rows |
|---|---|---|---|---|---|
| **Primary** | -0.91 | -3.10 to +1.29 | 0.791 | 2 of 7 | 6,953 |
| Placebo: afternoon | -0.80 | -1.67 to +0.07 | 0.964 | 3 of 7 | 6,896 |
| Placebo: unrelated | -0.98 | -3.67 to +1.71 | 0.762 | 2 of 7 | 5,209 |
| Placebo: midcap | -0.90 | -3.62 to +1.82 | 0.742 | 3 of 7 | 1,738 |
| Beside: lag-1 | -0.73 | -3.08 to +1.62 | 0.729 | 2 of 7 | 6,953 |
| Beside: with-direxion | -1.11 | -3.49 to +1.28 | 0.819 | 2 of 7 | 5,332 |
| Beside: without-10-largest | -0.20 | -2.33 to +1.94 | 0.572 | 2 of 7 | 6,913 |

Significant: no. Stable across years: no. Placebos clean: no.

## H2-open: does not pass

Predicted: negative. Needs p below 0.025.

| Sample | Effect, bp | 95% interval | One-sided p | Years with the predicted sign | Rows |
|---|---|---|---|---|---|
| **Primary** | +4.49 | +0.02 to +8.95 | 0.976 | 2 of 7 | 6,947 |
| Placebo: unrelated | +4.70 | +0.18 to +9.22 | 0.979 | 3 of 7 | 5,203 |
| Placebo: midcap | +3.15 | -2.06 to +8.36 | 0.882 | 4 of 7 | 1,737 |
| Beside: lag-1 | +3.95 | -0.29 to +8.19 | 0.966 | 2 of 7 | 6,947 |
| Beside: with-direxion | +4.70 | +0.66 to +8.74 | 0.989 | 1 of 7 | 5,325 |
| Beside: without-10-largest | +5.06 | +0.25 to +9.88 | 0.980 | 2 of 7 | 6,907 |

Significant: no. Stable across years: no. Placebos clean: no.

## H2-close: does not pass

Predicted: negative. Needs p below 0.025.

| Sample | Effect, bp | 95% interval | One-sided p | Years with the predicted sign | Rows |
|---|---|---|---|---|---|
| **Primary** | +5.79 | +0.11 to +11.48 | 0.977 | 1 of 7 | 6,946 |
| Placebo: unrelated | +2.43 | -3.96 to +8.82 | 0.772 | 4 of 7 | 5,198 |
| Placebo: midcap | +6.20 | -1.07 to +13.46 | 0.953 | 4 of 7 | 1,736 |
| Beside: lag-1 | +5.13 | -0.51 to +10.76 | 0.963 | 0 of 7 | 6,946 |
| Beside: with-direxion | +6.09 | +0.47 to +11.71 | 0.983 | 0 of 7 | 5,326 |
| Beside: without-10-largest | +5.30 | -0.86 to +11.47 | 0.954 | 1 of 7 | 6,906 |

Significant: no. Stable across years: no. Placebos clean: no.
