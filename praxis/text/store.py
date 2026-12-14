"""The filing text store: section text and tone scores, kept by accession number.

It is a separate SQLite file (``data/text.sqlite``) from the price and fundamentals store,
so the live job's cached store stays small. Section text is stored zlib-compressed. A
filing whose section is missing is still recorded, with NULL text, so it is not fetched
again. Scores are kept per model and revision, so a new model never mixes with old scores.

Every read for research takes a decision time and returns only filings whose
``available_at`` is at or before it.
"""

from __future__ import annotations

import sqlite3
import zlib
from datetime import datetime
from pathlib import Path

from praxis.text.features import FilingText, TextFeatures, text_features
from praxis.text.fetch import Document
from praxis.text.finbert import Score
from praxis.text.sections import SECTIONS, Section
from praxis.timeutil import from_iso, to_iso

_SCHEMA = """
CREATE TABLE IF NOT EXISTS filing_text (
    accn          TEXT PRIMARY KEY,
    cik           TEXT NOT NULL,
    form          TEXT NOT NULL,
    filed         TEXT NOT NULL,
    document      TEXT NOT NULL,
    accepted_at   TEXT NOT NULL,
    acceptance_source TEXT NOT NULL CHECK (acceptance_source IN ('edgar', 'filed_date')),
    available_at  TEXT NOT NULL,
    mdna          BLOB,
    risk_factors  BLOB,
    fetched_at    TEXT NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS filing_text_by_cik ON filing_text (cik, available_at);

CREATE TABLE IF NOT EXISTS section_scores (
    accn          TEXT NOT NULL REFERENCES filing_text (accn),
    section       TEXT NOT NULL CHECK (section IN ('mdna', 'risk_factors')),
    model         TEXT NOT NULL,
    revision      TEXT NOT NULL,
    sentences     INTEGER NOT NULL,
    tone          REAL,
    positive      REAL,
    negative      REAL,
    scored_at     TEXT NOT NULL,
    device        TEXT NOT NULL,
    PRIMARY KEY (accn, section, model, revision)
) WITHOUT ROWID;
"""
# 2: scores record the device they were computed on (a GPU and a CPU can differ in the
# last decimal places), and one model and revision is scored on one device only.
_VERSION = 2


def _pack(text: str | None) -> bytes | None:
    return zlib.compress(text.encode("utf-8"), 6) if text is not None else None


def _unpack(blob: bytes | None) -> str | None:
    return zlib.decompress(blob).decode("utf-8") if blob is not None else None


def _column(section: str) -> str:
    """A section name checked before it is used as a column name in SQL."""
    if section not in SECTIONS:
        raise ValueError(f"unknown section {section!r}")
    return section


class TextStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        (version,) = conn.execute("PRAGMA user_version").fetchone()
        if version > _VERSION:
            raise RuntimeError(f"text store schema {version} is newer than this code")
        # Version 1 had no device column; every score it could hold was computed on a CPU.
        migrate = (
            "ALTER TABLE section_scores ADD COLUMN device TEXT NOT NULL DEFAULT 'cpu';"
            if version == 1
            else ""
        )
        conn.executescript(
            f"BEGIN;\n{_SCHEMA}\n{migrate}\nPRAGMA user_version = {_VERSION};\nCOMMIT;"
        )
        conn.execute("PRAGMA foreign_keys = ON")

    @classmethod
    def open(cls, path: Path | str) -> TextStore:
        return cls(sqlite3.connect(str(path), timeout=60))

    def known(self) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT accn FROM filing_text")}

    def write_filing(
        self, doc: Document, sections: dict[Section, str | None], fetched_at: datetime
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO filing_text VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    doc.accn,
                    doc.cik,
                    doc.form,
                    doc.filed.isoformat(),
                    doc.name,
                    to_iso(doc.accepted_at),
                    doc.acceptance_source,
                    to_iso(doc.available_at),
                    _pack(sections.get("mdna")),
                    _pack(sections.get("risk_factors")),
                    to_iso(fetched_at),
                ),
            )

    def section(self, accn: str, section: Section) -> str | None:
        row = self.conn.execute(
            f"SELECT {_column(section)} FROM filing_text WHERE accn = ?",
            (accn,),
        ).fetchone()
        if row is None:
            raise KeyError(accn)
        return _unpack(row[0])

    def unscored(self, section: Section, model: str, revision: str) -> list[str]:
        """Accessions with this section stored and no score from this model yet, oldest
        first so an interrupted run leaves a complete early history."""
        rows = self.conn.execute(
            f"""SELECT t.accn FROM filing_text t
                WHERE t.{_column(section)} IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM section_scores s
                    WHERE s.accn = t.accn AND s.section = ? AND s.model = ? AND s.revision = ?)
                ORDER BY t.accepted_at, t.accn""",
            (section, model, revision),
        )
        return [r[0] for r in rows]

    def write_score(
        self,
        accn: str,
        section: Section,
        score: Score,
        model: str,
        revision: str,
        scored_at: datetime,
        device: str,
    ) -> None:
        with self.conn:
            other = self.conn.execute(
                """SELECT device FROM section_scores
                   WHERE model = ? AND revision = ? AND device != ? LIMIT 1""",
                (model, revision, device),
            ).fetchone()
            if other is not None:
                raise ValueError(
                    f"{model} at {revision} is already scored on {other[0]}, not {device}: "
                    "one model and revision is scored on one device only"
                )
            self.conn.execute(
                "INSERT INTO section_scores VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    accn,
                    section,
                    model,
                    revision,
                    score.sentences,
                    score.tone,
                    score.positive,
                    score.negative,
                    to_iso(scored_at),
                    device,
                ),
            )

    def filings(self, cik: str, as_of: datetime, model: str, revision: str) -> list[FilingText]:
        """One company's filings available at ``as_of``, with their MD&A tone."""
        rows = self.conn.execute(
            """SELECT t.accn, t.cik, t.form, t.accepted_at, t.available_at, s.tone,
                      t.risk_factors
               FROM filing_text t
               LEFT JOIN section_scores s
                 ON s.accn = t.accn AND s.section = 'mdna' AND s.model = ? AND s.revision = ?
               WHERE t.cik = ? AND t.available_at <= ?
               ORDER BY t.accepted_at, t.accn""",
            (model, revision, cik, to_iso(as_of)),
        )
        return [
            FilingText(
                accn=r[0],
                cik=r[1],
                form=r[2],
                accepted_at=from_iso(r[3]),
                available_at=from_iso(r[4]),
                tone=r[5],
                risk_factors=_unpack(r[6]),
            )
            for r in rows
        ]

    def features(self, cik: str, as_of: datetime, model: str, revision: str) -> list[TextFeatures]:
        return text_features(self.filings(cik, as_of, model, revision))

    def ciks(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT DISTINCT cik FROM filing_text ORDER BY 1")]
