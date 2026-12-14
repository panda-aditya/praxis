"""Find and download the main document of a 10-K or 10-Q, and turn its HTML into text.

The submissions index names each filing's main document (``primaryDocument``) and gives
the time EDGAR accepted it. A document's text is usable from the first session close after
acceptance, the same rule as the filing's XBRL facts (``praxis.store.facts.Filing``).
Exhibits, XBRL files and the full submission text are never downloaded.

``html_to_text`` keeps one paragraph per line, so a section heading starts a line, and
drops what a reader never sees: scripts, styles, the inline-XBRL header and anything styled
``display:none``.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser
from typing import Any

from praxis import calendar
from praxis.ingest.sec_facts import ARCHIVES_URL, DATA_URL, SecData, filings_from_submissions
from praxis.store.facts import AcceptanceSource

# Forms whose text is scored. Amendments are left out: most restate only a part (often
# Part III), so their MD&A and Risk Factors are missing or partial.
TEXT_FORMS = frozenset({"10-K", "10-Q"})

_BLOCK = frozenset(
    {
        "address", "article", "blockquote", "br", "dd", "div", "dl", "dt", "h1", "h2",
        "h3", "h4", "h5", "h6", "hr", "li", "ol", "p", "pre", "section", "table", "td",
        "th", "tr", "ul",
    }
)  # fmt: skip
_SKIP = frozenset({"script", "style", "head", "title", "ix:header", "xbrli:context"})
_VOID = frozenset({"br", "hr", "img", "meta", "link", "input", "col", "area", "base", "wbr"})
_HIDDEN = re.compile(r"display\s*:\s*none", re.I)
_SPACES = re.compile(r"[ \t\f\v\u00a0\u2000-\u200b\u202f\u205f\u3000]+")
_QUOTES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})
_DASHES = str.maketrans({"\u2013": "-", "\u2014": "-", "\u2012": "-", "\u2212": "-"})


@dataclass(frozen=True, slots=True)
class Document:
    accn: str
    cik: str
    form: str
    filed: date
    name: str
    accepted_at: datetime
    acceptance_source: AcceptanceSource

    @property
    def available_at(self) -> datetime:
        return calendar.first_close_after(self.accepted_at)

    @property
    def url(self) -> str:
        return f"{ARCHIVES_URL}/{int(self.cik)}/{self.accn.replace('-', '')}/{self.name}"


def documents_from_submissions(
    cik: str, pages: Iterable[dict[str, Any]], since: date
) -> dict[str, Document]:
    """The main document of each 10-K and 10-Q filed on or after ``since``, by accession."""
    pages = list(pages)
    accepted = {f.accn: f for f in filings_from_submissions(cik, pages, since)}
    out: dict[str, Document] = {}
    for page in pages:
        cols = page.get("filings", {}).get("recent", page)
        n = len(cols.get("accessionNumber", []))
        names = cols.get("primaryDocument", [""] * n)
        for i in range(n):
            form = cols["form"][i]
            filed = date.fromisoformat(cols["filingDate"][i])
            if form not in TEXT_FORMS or filed < since or not names[i]:
                continue
            accn = cols["accessionNumber"][i]
            f = accepted[accn]
            out[accn] = Document(
                accn=accn,
                cik=cik,
                form=form,
                filed=filed,
                name=names[i],
                accepted_at=f.accepted_at,
                acceptance_source=f.acceptance_source,
            )
    return out


def documents(source: SecData, cik: str, since: date) -> dict[str, Document]:
    main = source.json(f"{DATA_URL}/submissions/CIK{cik}.json")
    pages = [main]
    for extra in main.get("filings", {}).get("files", []):
        if date.fromisoformat(extra["filingTo"]) >= since:
            pages.append(source.json(f"{DATA_URL}/submissions/{extra['name']}"))
    return documents_from_submissions(cik, pages, since)


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._stack: list[tuple[str, bool]] = []  # (tag, hides its content)
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCK and not self._hidden:
            self.parts.append("\n")
        if tag in _VOID:
            return
        style = next((v for k, v in attrs if k == "style" and v), "")
        hides = tag in _SKIP or bool(_HIDDEN.search(style))
        self._stack.append((tag, hides))
        self._hidden += hides

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCK and not self._hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID or not any(t == tag for t, _ in self._stack):
            return  # a stray close tag: ignore it rather than unwind the stack
        while self._stack:
            t, hides = self._stack.pop()
            self._hidden -= hides
            if t == tag:
                break
        if tag in _BLOCK and not self._hidden:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def clean_lines(text: str) -> str:
    """One paragraph per line: spaces collapsed, curly quotes and dashes made plain."""
    lines = (_SPACES.sub(" ", line).strip() for line in text.translate(_QUOTES).splitlines())
    return "\n".join(line for line in (ln.translate(_DASHES) for ln in lines) if line)


def html_to_text(doc: str) -> str:
    if "<" not in doc[:2000] and not re.search(r"<(html|body|div|p)\b", doc, re.I):
        return clean_lines(html.unescape(doc))  # a plain-text filing
    parser = _Text()
    parser.feed(doc)
    parser.close()
    return clean_lines("".join(parser.parts))
