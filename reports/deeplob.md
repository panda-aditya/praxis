# DeepLOB-style model against the baselines (P15)

Historical simulation on Nasdaq TotalView-ITCH sample days. One model per horizon on all five stocks' training days (2019-2020), early-stopped on the 2021 days, scored on the 2025-2026 days. The baselines are refitted exactly as in P14 and scored on the same test events (every 5th labelled event with a full window). Trained on NVIDIA GeForce RTX 4060 Laptop GPU in 455 minutes.

| Stock | k | Majority | Logistic | Trees | DeepLOB | DeepLOB macro F1 | Best baseline macro F1 |
|---|---|---|---|---|---|---|---|
| AAPL | 10 | 0.566 | 0.555 | 0.540 | 0.568 | 0.390 | 0.404 |
| AMZN | 10 | 0.584 | 0.584 | 0.309 | 0.572 | 0.426 | 0.310 |
| GOOG | 10 | 0.273 | 0.274 | 0.409 | 0.323 | 0.268 | 0.357 |
| INTC | 10 | 0.186 | 0.455 | 0.466 | 0.467 | 0.459 | 0.464 |
| MSFT | 10 | 0.208 | 0.450 | 0.474 | 0.295 | 0.280 | 0.363 |
| AAPL | 50 | 0.572 | 0.572 | 0.563 | 0.579 | 0.321 | 0.347 |
| AMZN | 50 | 0.748 | 0.748 | 0.590 | 0.733 | 0.408 | 0.321 |
| GOOG | 50 | 0.284 | 0.284 | 0.406 | 0.311 | 0.212 | 0.313 |
| INTC | 50 | 0.097 | 0.483 | 0.514 | 0.540 | 0.493 | 0.493 |
| MSFT | 50 | 0.389 | 0.348 | 0.380 | 0.415 | 0.273 | 0.331 |
| AAPL | 100 | 0.578 | 0.580 | 0.573 | 0.575 | 0.339 | 0.324 |
| AMZN | 100 | 0.779 | 0.779 | 0.760 | 0.743 | 0.425 | 0.303 |
| GOOG | 100 | 0.364 | 0.364 | 0.347 | 0.399 | 0.299 | 0.276 |
| INTC | 100 | 0.106 | 0.470 | 0.499 | 0.520 | 0.478 | 0.470 |
| MSFT | 100 | 0.409 | 0.360 | 0.370 | 0.436 | 0.311 | 0.343 |

DeepLOB has the higher macro F1 in **7 of 15** stock-horizon pairs.

## Training

- k=10: 3,361,522 training windows, 4 epochs, best validation loss 0.9349.
- k=50: 3,361,362 training windows, 5 epochs, best validation loss 0.8462.
- k=100: 3,361,162 training windows, 4 epochs, best validation loss 0.8803.

## Limits

- About twenty sample days, and the test days come years after the training days.
- Nasdaq's data policy says training models on its data needs a licence; this is non-commercial research, the data is never redistributed, and only these summary results are published.
