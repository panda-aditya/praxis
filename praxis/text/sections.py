"""MD&A and Risk Factors from the text of a 10-K or 10-Q, and the sentences in them.

A section starts at its item heading ("Item 7. Management's Discussion and Analysis" in a
10-K, "Item 2. Management's Discussion..." in a 10-Q, "Item 1A. Risk Factors" in both) and
ends at the next item heading. The table of contents carries the same headings, so every
start is tried and the longest section that reaches an end is kept: a contents entry ends
a line or two later.

Some filers lay out the body without item headings (the heading is in a cross-reference
index instead). Then the section starts at a line that is just its title and ends at the
next line that is just another section's title.

A start with no end is never used, and a section shorter than ``MIN_CHARS`` for its form
counts as missing: a filing that incorporates its MD&A by reference to an exhibit, a 10-K
that only indexes its risk factors, or a 10-Q whose Risk Factors only says nothing has
changed. A full 10-K MD&A or Risk Factors section runs to tens of thousands of characters.

On 70 random S&P 500 filings from 2017-2025 this found MD&A in 34 of 35 10-Ks and 35 of 35
10-Qs, and Risk Factors in 35 of 35 10-Ks and 13 of 35 10-Qs.
"""

from __future__ import annotations

import re
from typing import Literal

Section = Literal["mdna", "risk_factors"]
SECTIONS: tuple[Section, ...] = ("mdna", "risk_factors")
MIN_CHARS = {"10-K": 5000, "10-Q": 1500}

_MDNA_TITLE = r"management'?s\s+discussion\s+and\s+analysis"
# The rest of the MD&A title and anything closing the heading line, so a section's text
# starts at its first paragraph.
_MDNA_TAIL = r"(?:\s+of\s+financial\s+condition\s+and\s+results\s+of\s+operations)?[^\n]*"
_RISK_TAIL = r"[^\n]*"
_RISK_TITLE = r"risk\s+factors"

# "Item 7." then the title, on the same line or the next.
_ITEM_START: dict[tuple[str, Section], re.Pattern[str]] = {
    ("10-K", "mdna"): re.compile(rf"^item\s*7\s*[.:\-]?\s*{_MDNA_TITLE}{_MDNA_TAIL}", re.I | re.M),
    ("10-K", "risk_factors"): re.compile(
        rf"^item\s*1a\s*[.:\-]?\s*{_RISK_TITLE}{_RISK_TAIL}", re.I | re.M
    ),
    ("10-Q", "mdna"): re.compile(rf"^item\s*2\s*[.:\-]?\s*{_MDNA_TITLE}{_MDNA_TAIL}", re.I | re.M),
    ("10-Q", "risk_factors"): re.compile(
        rf"^item\s*1a\s*[.:\-]?\s*{_RISK_TITLE}{_RISK_TAIL}", re.I | re.M
    ),
}
_ITEM_END = re.compile(r"^item\s*\d{1,2}[a-d]?\s*(?:[.:\-]|$|\s+[A-Za-z\[])", re.I | re.M)

# A line that is only a title (allowing "of Financial Condition..." and a full stop).
_TITLE_START: dict[Section, re.Pattern[str]] = {
    "mdna": re.compile(
        rf"^{_MDNA_TITLE}(?:\s+of\s+financial\s+condition\s+and\s+results\s+of\s+operations)?"
        r"\s*\.?$",
        re.I | re.M,
    ),
    "risk_factors": re.compile(rf"^{_RISK_TITLE}\s*\.?$", re.I | re.M),
}
_OTHER_TITLES = (
    r"quantitative\s+and\s+qualitative\s+disclosures?\s+about\s+market\s+risks?"
    r"|financial\s+statements\s+and\s+supplementary\s+data"
    r"|report\s+of\s+independent\s+registered\s+public\s+accounting\s+firm"
    r"|consolidated\s+financial\s+statements"
    r"|controls\s+and\s+procedures"
    r"|unresolved\s+staff\s+comments"
    r"|cybersecurity"
    r"|properties"
    r"|legal\s+proceedings"
    r"|unregistered\s+sales\s+of\s+equity\s+securities\s+and\s+use\s+of\s+proceeds"
    r"|management'?s\s+report\s+on\s+internal\s+control\s+over\s+financial\s+reporting"
)
# A section's own title can repeat as a running page header, so it never ends the section.
_TITLE_END: dict[Section, re.Pattern[str]] = {
    "mdna": re.compile(rf"^(?:{_OTHER_TITLES}|{_RISK_TITLE})\s*\.?$", re.I | re.M),
    "risk_factors": re.compile(rf"^(?:{_OTHER_TITLES}|{_MDNA_TITLE}.*)\s*\.?$", re.I | re.M),
}


def _longest(text: str, starts: re.Pattern[str], ends: re.Pattern[str]) -> str:
    best = ""
    for m in starts.finditer(text):
        end = ends.search(text, m.end())
        if end is None:
            continue
        body = text[m.end() : end.start()].strip()
        if len(body) > len(best):
            best = body
    return best


def extract(text: str, form: str) -> dict[Section, str | None]:
    """Each section's text, or None when it is missing or too short to use."""
    base = form.removesuffix("/A")
    if base not in MIN_CHARS:
        raise ValueError(f"no section rules for form {form!r}")
    out: dict[Section, str | None] = {}
    for section in SECTIONS:
        body = ""
        start = _ITEM_START.get((base, section))
        if start is not None:
            body = _longest(text, start, _ITEM_END)
        if len(body) < MIN_CHARS[base]:
            titled = _longest(text, _TITLE_START[section], _TITLE_END[section])
            if len(titled) > len(body):
                body = titled
        out[section] = body if len(body) >= MIN_CHARS[base] else None
    return out


# --- Sentences ----------------------------------------------------------------------

_ABBREVIATIONS = (
    "inc", "corp", "co", "ltd", "llc", "no", "nos", "u.s", "u.k", "e.g", "i.e", "vs", "etc",
    "approx", "mr", "ms", "dr", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep",
    "sept", "oct", "nov", "dec", "st", "dept", "fig", "est", "a.m", "p.m", "l.p", "n.a",
)  # fmt: skip
_ABBR = re.compile(r"\b(?:" + "|".join(re.escape(a) for a in _ABBREVIATIONS) + r")\.$", re.I)
_BREAK = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])")
_WORD = re.compile(r"[A-Za-z][A-Za-z'\-]*")
MIN_WORDS = 6
MAX_CHARS = 1500


def sentences(text: str) -> list[str]:
    """Sentences worth scoring: at least ``MIN_WORDS`` words, mostly letters (table rows
    and page furniture are mostly numbers or very short), and at most ``MAX_CHARS`` long."""
    out: list[str] = []
    for line in text.splitlines():
        pieces: list[str] = []
        start = 0
        for m in _BREAK.finditer(line):
            candidate = line[start : m.start()].rstrip()
            if _ABBR.search(candidate):
                continue  # "Inc." or "U.S." is not the end of a sentence
            pieces.append(candidate)
            start = m.end()
        pieces.append(line[start:].strip())
        for s in pieces:
            words = _WORD.findall(s)
            letters = sum(len(w) for w in words)
            visible = sum(1 for ch in s if not ch.isspace())
            if len(words) >= MIN_WORDS and visible and letters / visible >= 0.6:
                out.append(s[:MAX_CHARS])
    return out
