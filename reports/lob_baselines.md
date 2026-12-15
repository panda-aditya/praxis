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
| AAPL | 10 | 0.566 | 0.555 | 0.370 | 0.540 | 0.404 | 18,493,679 |
| AAPL | 50 | 0.571 | 0.572 | 0.309 | 0.563 | 0.347 | 18,493,199 |
| AAPL | 100 | 0.578 | 0.580 | 0.301 | 0.573 | 0.324 | 18,492,599 |
| AMZN | 10 | 0.584 | 0.584 | 0.246 | 0.309 | 0.310 | 19,766,393 |
| AMZN | 50 | 0.748 | 0.748 | 0.285 | 0.590 | 0.321 | 19,765,913 |
| AMZN | 100 | 0.779 | 0.779 | 0.292 | 0.761 | 0.303 | 19,765,313 |
| GOOG | 10 | 0.466 | 0.466 | 0.214 | 0.346 | 0.328 | 30,079,612 |
| GOOG | 50 | 0.284 | 0.284 | 0.148 | 0.407 | 0.314 | 30,079,132 |
| GOOG | 100 | 0.364 | 0.364 | 0.178 | 0.347 | 0.276 | 30,078,532 |
| INTC | 10 | 0.497 | 0.535 | 0.483 | 0.558 | 0.519 | 23,297,462 |
| INTC | 50 | 0.149 | 0.501 | 0.503 | 0.534 | 0.535 | 23,296,982 |
| INTC | 100 | 0.106 | 0.470 | 0.446 | 0.500 | 0.470 | 23,296,382 |
| MSFT | 10 | 0.271 | 0.373 | 0.305 | 0.443 | 0.358 | 12,059,505 |
| MSFT | 50 | 0.389 | 0.348 | 0.306 | 0.379 | 0.330 | 12,059,025 |
| MSFT | 100 | 0.409 | 0.359 | 0.343 | 0.370 | 0.341 | 12,058,425 |

## Confusion matrices on the test days (trees; rows true down/flat/up)

- AAPL, k=10: [793934, 2901545, 309363] / [1043282, 8319029, 1111140] / [294965, 2854073, 866348]
- AAPL, k=50: [365368, 3452428, 156263] / [437866, 9581243, 549383] / [130216, 3360015, 460417]
- AAPL, k=100: [227948, 3540439, 156546] / [258079, 10015203, 407492] / [111735, 3421021, 354136]
- AMZN, k=10: [1634283, 807469, 1654555] / [3732837, 2196870, 5613179] / [1018634, 839409, 2269157]
- AMZN, k=50: [264250, 1988293, 248464] / [1785085, 11130773, 1867339] / [227420, 1995327, 258962]
- AMZN, k=100: [22269, 2114282, 40838] / [183712, 14977555, 242214] / [11209, 2141269, 31965]
- GOOG, k=10: [6057956, 696448, 1231486] / [9275231, 1662259, 3072402] / [4646340, 740545, 2696945]
- GOOG, k=50: [7392905, 26169, 3307047] / [5169395, 10025, 3367344] / [5959446, 21486, 4825315]
- GOOG, k=100: [7007171, 25866, 2538699] / [7380450, 16345, 3556324] / [6112274, 25136, 3416267]
- INTC, k=10: [2522232, 1784895, 1540409] / [1799713, 7812733, 1974925] / [1401533, 1803422, 2657600]
- INTC, k=50: [4925848, 1946715, 3024330] / [367788, 2782277, 315919] / [3208507, 2002932, 4722666]
- INTC, k=100: [5304035, 1777595, 3320867] / [604191, 1319788, 542856] / [3582414, 1830427, 5014209]
- MSFT, k=10: [2608211, 137374, 1640205] / [1620721, 86069, 1558369] / [1616676, 144722, 2647158]
- MSFT, k=50: [2134962, 63772, 1466805] / [2193813, 171409, 2330490] / [1363606, 64953, 2269215]
- MSFT, k=100: [2017918, 141018, 1390974] / [2276699, 415071, 2237312] / [1406441, 146832, 2026160]

## Limits

- About twenty sample days: enough to split by day, not enough for claims about regimes. The test days are years after the training days.
- Stock splits fall between the training and test days (AAPL 4:1 in August 2020, AMZN and GOOG 20:1 in mid-2022). A one-tick move is a larger share of the price after a split and share counts are larger, so the training thresholds and order-flow scales fit the test days less well; this is why the test label mix differs so much for AMZN and GOOG. The labels were fixed before the results and are left as they are.
- Accuracy is about direction only; P16 tests whether any of it pays after the spread and adverse selection.
