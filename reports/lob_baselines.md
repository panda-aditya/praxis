# Order-book baselines (P14)

Historical simulation on Nasdaq TotalView-ITCH sample days. Each stock's visible book is rebuilt from the full order-by-order feed; an event is any change of the top ten levels during regular hours. Labels: the mean mid over the next k events against the current mid, up, flat or down, with the threshold set on the training days so that flat is about half of the training labels. No label crosses a day.

Days, split whole and fixed before any result:

- test: 2025-11-28, 2025-12-08, 2025-12-09, 2025-12-10, 2025-12-11, 2025-12-12, 2025-12-16, 2025-12-17, 2025-12-18, 2026-05-15, 2026-05-18, 2026-06-12
- train: 2019-01-30, 2019-03-27, 2019-07-30, 2019-08-30, 2019-10-18, 2019-10-30, 2019-12-30, 2020-01-30
- validation: 2021-07-13, 2021-08-13

Features: spread_cents, queue_imbalance, depth_imbalance, micro_minus_mid_cents, ofi_10, ofi_50, ofi_100. Training uses every 10th labelled event; scores use every labelled event.

## Test days

| Stock | k | Majority accuracy | Logistic accuracy | Logistic macro F1 | Trees accuracy | Trees macro F1 | Test events |
|---|---|---|---|---|---|---|---|
| AAPL | 10 | 0.566 | 0.555 | 0.371 | 0.540 | 0.404 | 18,496,140 |
| AAPL | 50 | 0.571 | 0.572 | 0.309 | 0.563 | 0.347 | 18,495,660 |
| AAPL | 100 | 0.578 | 0.580 | 0.301 | 0.573 | 0.324 | 18,495,060 |
| AMZN | 10 | 0.584 | 0.584 | 0.246 | 0.309 | 0.310 | 19,770,505 |
| AMZN | 50 | 0.748 | 0.748 | 0.285 | 0.590 | 0.321 | 19,770,025 |
| AMZN | 100 | 0.779 | 0.779 | 0.292 | 0.760 | 0.303 | 19,769,425 |
| GOOG | 10 | 0.273 | 0.274 | 0.145 | 0.409 | 0.358 | 30,086,963 |
| GOOG | 50 | 0.284 | 0.284 | 0.148 | 0.407 | 0.314 | 30,086,483 |
| GOOG | 100 | 0.364 | 0.364 | 0.178 | 0.347 | 0.276 | 30,085,883 |
| INTC | 10 | 0.186 | 0.456 | 0.455 | 0.466 | 0.464 | 23,301,926 |
| INTC | 50 | 0.097 | 0.483 | 0.468 | 0.514 | 0.493 | 23,301,446 |
| INTC | 100 | 0.106 | 0.470 | 0.446 | 0.499 | 0.470 | 23,300,846 |
| MSFT | 10 | 0.208 | 0.450 | 0.344 | 0.473 | 0.363 | 12,061,131 |
| MSFT | 50 | 0.389 | 0.348 | 0.306 | 0.380 | 0.330 | 12,060,651 |
| MSFT | 100 | 0.409 | 0.359 | 0.343 | 0.370 | 0.341 | 12,060,051 |

## Confusion matrices on the test days (trees; rows true down/flat/up)

- AAPL, k=10: [791988, 2905263, 308568] / [1041832, 8324343, 1107853] / [294600, 2857548, 864145]
- AAPL, k=50: [365628, 3452675, 156823] / [437934, 9581474, 549633] / [130440, 3360236, 460817]
- AAPL, k=100: [230324, 3539039, 156731] / [261016, 10015043, 405143] / [113460, 3421756, 352548]
- AMZN, k=10: [1634706, 808366, 1654892] / [3733132, 2197259, 5613409] / [1018956, 840117, 2269668]
- AMZN, k=50: [264374, 1989679, 248522] / [1785137, 11131730, 1867380] / [227488, 1996635, 259080]
- AMZN, k=100: [22279, 2115852, 40854] / [183713, 14978524, 242221] / [11214, 2142788, 31980]
- GOOG, k=10: [7817800, 1017871, 2059344] / [5231809, 1036772, 1939392] / [6468016, 1055358, 3460601]
- GOOG, k=50: [7394966, 26357, 3307904] / [5170152, 10031, 3367579] / [5961544, 21657, 4826293]
- GOOG, k=100: [7009166, 25997, 2539448] / [7381480, 16364, 3556652] / [6114315, 25299, 3417162]
- INTC, k=10: [3686745, 2846483, 2952605] / [679939, 2922250, 730939] / [2345330, 2888252, 4249383]
- INTC, k=50: [5214237, 2021547, 3274686] / [337466, 1622517, 293045] / [3341288, 2056178, 5140482]
- INTC, k=100: [5246847, 1788256, 3369300] / [599748, 1323764, 543448] / [3523171, 1843642, 5062670]
- MSFT, k=10: [2804432, 99282, 1862292] / [1220431, 40213, 1244050] / [1825791, 102016, 2862624]
- MSFT, k=50: [2135888, 64264, 1466209] / [2190923, 171785, 2333161] / [1357548, 65010, 2275863]
- MSFT, k=100: [2018473, 141044, 1391247] / [2276828, 415085, 2237396] / [1406821, 146834, 2026323]

## Limits

- About twenty sample days: enough to split by day, not enough for claims about regimes. The test days are years after the training days.
- Stock splits fall between the training and test days (AAPL 4:1 in August 2020, AMZN and GOOG 20:1 in mid-2022). A one-tick move is a larger share of the price after a split and share counts are larger, so the training thresholds and order-flow scales fit the test days less well; this is why the test label mix differs so much for AMZN and GOOG. The labels were fixed before the results and are left as they are.
- Accuracy is about direction only; P16 tests whether any of it pays after the spread and adverse selection.
