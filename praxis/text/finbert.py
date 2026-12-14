"""Sentence tone from FinBERT, and a filing section's tone from its sentences.

The model is ProsusAI's FinBERT (BERT fine-tuned on financial news sentences), pinned to
one revision so the same text always gets the same scores. Its licence is CC BY-NC-SA 4.0:
free for non-commercial use with credit. The weights are downloaded from Hugging Face on
first use and never stored in the repo.

It runs on CPU by default (a GPU is used only when asked for). Sentences are scored in
batches sorted by length, which keeps padding, and so the time per batch, low.

``torch`` and ``transformers`` are an optional dependency group (``uv sync --group text``),
imported only when a ``FinBert`` is built, so nothing else in Praxis needs them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

MODEL = "ProsusAI/finbert"
REVISION = "0bc2ac10dda6929bcb1f77ccc43c7ec5c424f031"
MAX_TOKENS = 128

# (positive, negative, neutral) probabilities for one sentence.
Probabilities = tuple[float, float, float]


class Scorer(Protocol):
    model: str
    revision: str
    device: str  # where scores are computed, e.g. "cpu" or "cuda:<GPU name>"

    def score(self, sentences: Sequence[str]) -> list[Probabilities]: ...


@dataclass(frozen=True, slots=True)
class Score:
    """A section's tone: the mean of P(positive) - P(negative) over its sentences, and the
    share of sentences whose most likely label is positive or negative."""

    sentences: int
    tone: float | None
    positive: float | None
    negative: float | None


def summarise(probs: Sequence[Probabilities]) -> Score:
    n = len(probs)
    if n == 0:
        return Score(0, None, None, None)
    tone = sum(p - q for p, q, _ in probs) / n
    pos = sum(1 for p, q, z in probs if p > q and p > z) / n
    neg = sum(1 for p, q, z in probs if q > p and q > z) / n
    # Rounded so a last-digit difference between machines can't change a stored value.
    return Score(n, round(tone, 6), round(pos, 6), round(neg, 6))


class FinBert:
    def __init__(
        self,
        *,
        model: str = MODEL,
        revision: str = REVISION,
        device: str = "cpu",
        batch_size: int = 32,
        threads: int | None = None,
    ):
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        if threads:
            torch.set_num_threads(threads)
        self.model = model
        self.revision = revision
        self._torch: Any = torch
        self._device = device
        self._batch = batch_size
        self._tok: Any = AutoTokenizer.from_pretrained(model, revision=revision)
        net: Any = AutoModelForSequenceClassification.from_pretrained(
            model, revision=revision, use_safetensors=True
        )
        self._net = net.to(device).eval()
        self.device = (
            f"cuda:{torch.cuda.get_device_name(device)}" if device.startswith("cuda") else device
        )
        labels = {v.lower(): int(k) for k, v in net.config.id2label.items()}
        self._order = [labels["positive"], labels["negative"], labels["neutral"]]

    def score(self, sentences: Sequence[str]) -> list[Probabilities]:
        torch = self._torch
        order = sorted(range(len(sentences)), key=lambda i: len(sentences[i]))
        out: list[Probabilities | None] = [None] * len(sentences)
        with torch.inference_mode():
            for b in range(0, len(order), self._batch):
                idx = order[b : b + self._batch]
                enc = self._tok(
                    [sentences[i] for i in idx],
                    padding=True,
                    truncation=True,
                    max_length=MAX_TOKENS,
                    return_tensors="pt",
                ).to(self._device)
                probs = torch.softmax(self._net(**enc).logits.float(), dim=-1).cpu().tolist()
                for i, row in zip(idx, probs, strict=True):
                    out[i] = (row[self._order[0]], row[self._order[1]], row[self._order[2]])
        return [p for p in out if p is not None]
