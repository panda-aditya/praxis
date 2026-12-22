# Filing-text research

Month ends 2017-01-31 to 2025-12-31 (108 dates). Scores are winsorised, ranked and sector-neutralised; returns are total returns to the next month end.

| factor | periods | mean IC | mean rank IC | t | rank IC > 0 | top - bottom |
|---|---|---|---|---|---|---|
| mdna_tone | 107 | -0.0082 | -0.0043 | -0.45 | 49% | -0.18% |
| mdna_tone_change | 107 | -0.0001 | -0.0003 | -0.05 | 50% | +0.06% |
| risk_factor_stability | 107 | +0.0092 | +0.0119 | +2.51 | 64% | +0.22% |

## Decay (mean rank IC by horizon in months)

| factor | 1m | 3m | 6m | 12m |
|---|---|---|---|---|
| mdna_tone | -0.0043 | -0.0086 | -0.0065 | +0.0079 |
| mdna_tone_change | -0.0003 | -0.0058 | -0.0129 | -0.0166 |
| risk_factor_stability | +0.0119 | +0.0130 | +0.0175 | +0.0146 |

## Coverage (scored member-months)

| factor | share |
|---|---|
| mdna_tone | 97% |
| mdna_tone_change | 97% |
| risk_factor_stability | 95% |

Signals come from each company's newest filing available at the month end that defines them: MD&A tone and its change within 200 days, Risk Factors change within 400 days. risk_factor_stability is minus the change, so a stable filing scores higher. Tone is ProsusAI/finbert at 0bc2ac1 (CC BY-NC-SA 4.0), averaged over the MD&A's sentences.
