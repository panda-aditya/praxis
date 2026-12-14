"""Fetch, extract and score filing text, skipping whatever the store already has.

``fetch_company`` downloads each 10-K and 10-Q main document not yet in the store and
stores its sections. ``score_pending`` scores every stored MD&A that has no score from the
scorer's model and revision. Both can stop and restart at any point: a filing is written
in one transaction once fully processed, so a rerun picks up where the last one stopped.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from praxis.ingest.sec_facts import SecData, cik10
from praxis.text.fetch import TEXT_FORMS, documents, html_to_text
from praxis.text.finbert import Scorer, summarise
from praxis.text.sections import extract, sentences
from praxis.text.store import TextStore
from praxis.timeutil import utc_now


def fetch_company(
    source: SecData, store: TextStore, cik: str, start: date, end: date
) -> dict[str, int]:
    """Store the sections of every 10-K and 10-Q the company filed in [start, end]."""
    cik = cik10(cik)
    known = store.known()
    counts = {"fetched": 0, "cached": 0, "mdna": 0, "risk_factors": 0}
    docs = sorted(documents(source, cik, start).values(), key=lambda d: (d.filed, d.accn))
    for doc in docs:
        if doc.form not in TEXT_FORMS or not start <= doc.filed <= end:
            continue
        if doc.accn in known:
            counts["cached"] += 1
            continue
        sections = extract(html_to_text(source.text(doc.url)), doc.form)
        store.write_filing(doc, sections, utc_now())
        counts["fetched"] += 1
        counts["mdna"] += sections["mdna"] is not None
        counts["risk_factors"] += sections["risk_factors"] is not None
    return counts


def score_pending(
    store: TextStore,
    scorer: Scorer,
    *,
    limit: int | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> int:
    """Score the MD&A of stored filings that this model has not scored. Returns how many
    filings were scored."""
    pending = store.unscored("mdna", scorer.model, scorer.revision)
    if limit is not None:
        pending = pending[:limit]
    for i, accn in enumerate(pending, 1):
        text = store.section(accn, "mdna")
        sents = sentences(text) if text else []
        score = summarise(scorer.score(sents) if sents else [])
        store.write_score(
            accn, "mdna", score, scorer.model, scorer.revision, utc_now(), scorer.device
        )
        if progress:
            progress(i, len(pending))
    return len(pending)
