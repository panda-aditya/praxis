"""Text features of one company's filings, each usable from its filing's ``available_at``.

- ``tone``: the MD&A's FinBERT tone (``praxis.text.finbert.Score.tone``).
- ``tone_change``: ``tone`` minus the tone of the company's previous filing of the same
  form. A 10-K is compared with the last 10-K and a 10-Q with the last 10-Q, because annual
  and quarterly MD&As differ in length and content.
- ``risk_change``: how much Risk Factors changed since that previous filing, as one minus
  the cosine similarity of their word counts (the measure in Cohen, Malloy and Nguyen,
  "Lazy Prices", 2020).

The previous filing is earlier by acceptance time, so it is always available before the
filing it is compared with. A filer that moves to a new CIK starts a new history.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

_TOKEN = re.compile(r"[a-z]+")


@dataclass(frozen=True, slots=True)
class FilingText:
    accn: str
    cik: str
    form: str
    accepted_at: datetime
    available_at: datetime
    tone: float | None
    risk_factors: str | None


@dataclass(frozen=True, slots=True)
class TextFeatures:
    accn: str
    cik: str
    form: str
    available_at: datetime
    tone: float | None
    tone_change: float | None
    risk_change: float | None


def word_counts(text: str) -> Counter[str]:
    return Counter(_TOKEN.findall(text.lower()))


def cosine(a: Counter[str], b: Counter[str]) -> float:
    dot = sum(n * b[w] for w, n in a.items() if w in b)
    norm = math.sqrt(sum(n * n for n in a.values())) * math.sqrt(sum(n * n for n in b.values()))
    return dot / norm if norm else 0.0


def text_features(filings: Sequence[FilingText]) -> list[TextFeatures]:
    """Features for one company's filings, in acceptance order."""
    ordered = sorted(filings, key=lambda f: (f.accepted_at, f.accn))
    if len({f.cik for f in ordered}) > 1:
        raise ValueError("text_features takes one company's filings")
    last: dict[str, tuple[FilingText, Counter[str] | None]] = {}
    out: list[TextFeatures] = []
    for f in ordered:
        words = word_counts(f.risk_factors) if f.risk_factors else None
        prev, prev_words = last.get(f.form, (None, None))
        tone_change = None
        risk_change = None
        if prev is not None:
            if f.tone is not None and prev.tone is not None:
                tone_change = round(f.tone - prev.tone, 6)
            if words and prev_words:
                risk_change = round(1.0 - cosine(words, prev_words), 6)
        out.append(
            TextFeatures(
                accn=f.accn,
                cik=f.cik,
                form=f.form,
                available_at=f.available_at,
                tone=f.tone,
                tone_change=tone_change,
                risk_change=risk_change,
            )
        )
        last[f.form] = (f, words)
    return out
