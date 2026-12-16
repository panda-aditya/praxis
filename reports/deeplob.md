# DeepLOB-style model against the baselines (P15)

Historical simulation on Nasdaq TotalView-ITCH sample days. One model per horizon on all five stocks' training days (2019-2020), early-stopped on the 2021 days, scored on the 2025-2026 days. The baselines are refitted exactly as in P14 and scored on the same test events (every 5th labelled event with a full window). Trained on NVIDIA GeForce RTX 4060 Laptop GPU in 564 minutes.

| Stock | k | Majority | Logistic | Trees | DeepLOB | DeepLOB macro F1 | Best baseline macro F1 |
|---|---|---|---|---|---|---|---|
| AAPL | 10 | 0.566 | 0.555 | 0.540 | 0.568 | 0.422 | 0.404 |
| AMZN | 10 | 0.584 | 0.584 | 0.309 | 0.573 | 0.451 | 0.310 |
| GOOG | 10 | 0.466 | 0.466 | 0.346 | 0.508 | 0.420 | 0.328 |
| INTC | 10 | 0.497 | 0.535 | 0.558 | 0.585 | 0.554 | 0.519 |
| MSFT | 10 | 0.271 | 0.373 | 0.443 | 0.364 | 0.335 | 0.358 |
| AAPL | 50 | 0.572 | 0.572 | 0.563 | 0.578 | 0.366 | 0.347 |
| AMZN | 50 | 0.748 | 0.748 | 0.590 | 0.712 | 0.437 | 0.321 |
| GOOG | 50 | 0.284 | 0.284 | 0.406 | 0.353 | 0.302 | 0.313 |
| INTC | 50 | 0.149 | 0.500 | 0.534 | 0.571 | 0.575 | 0.535 |
| MSFT | 50 | 0.389 | 0.348 | 0.380 | 0.427 | 0.311 | 0.330 |
| AAPL | 100 | 0.578 | 0.580 | 0.573 | 0.579 | 0.316 | 0.324 |
| AMZN | 100 | 0.779 | 0.779 | 0.760 | 0.754 | 0.413 | 0.303 |
| GOOG | 100 | 0.364 | 0.364 | 0.347 | 0.388 | 0.255 | 0.276 |
| INTC | 100 | 0.106 | 0.470 | 0.499 | 0.510 | 0.468 | 0.470 |
| MSFT | 100 | 0.409 | 0.360 | 0.370 | 0.429 | 0.271 | 0.343 |

DeepLOB has the higher macro F1 in **8 of 15** stock-horizon pairs.

## Training

- k=10: 3,361,522 training windows, 7 epochs, best validation loss 0.7544.
- k=50: 3,361,362 training windows, 9 epochs, best validation loss 0.8232.
- k=100: 3,361,162 training windows, 5 epochs, best validation loss 0.8807.

## Limits

- About twenty sample days, and the test days come years after the training days.
- Nasdaq's data policy says training models on its data needs a licence; this is non-commercial research, the data is never redistributed, and only these summary results are published.
