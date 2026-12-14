"""P11: filing text, sections, tone scores and point-in-time text features."""

from __future__ import annotations

import gzip
import json
import sqlite3
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from praxis.ingest.sec_facts import ARCHIVES_URL, DATA_URL, SecData
from praxis.text.features import FilingText, TextFeatures, cosine, text_features, word_counts
from praxis.text.fetch import Document, documents_from_submissions, html_to_text
from praxis.text.finbert import Probabilities, Score, summarise
from praxis.text.pipeline import fetch_company, score_pending
from praxis.text.sections import extract, sentences
from praxis.text.signals import SIGNALS, TextHistory
from praxis.text.store import TextStore

FIXTURES = Path(__file__).parent / "fixtures" / "text"
CIK = "0000123456"


def fixture(name: str) -> str:
    return gzip.decompress((FIXTURES / name).read_bytes()).decode("utf-8")


def para(words: int, seed: str = "revenue") -> str:
    return " ".join(f"{seed}{i % 7} grew steadily" for i in range(words // 3)) + "."


# --- HTML to text -------------------------------------------------------------------


def test_html_to_text_keeps_paragraphs_and_drops_what_a_reader_never_sees() -> None:
    doc = """<html><head><title>t</title><style>p {color: red}</style></head><body>
    <div style="display:none"><ix:header><ix:hidden>dei:Secret</ix:hidden></ix:header></div>
    <ix:header>hidden facts</ix:header>
    <p>Item&#160;7.&nbsp;Management&#8217;s Discussion</p>
    <table><tr><td>Revenue</td><td>$&#160;1,234</td></tr></table>
    <p>Sales rose &#8212; again.<br>Next line</p><script>var x = 1;</script>
    <p><span>inline</span> <b>words</b> stay together</p></span></body></html>"""
    assert html_to_text(doc).splitlines() == [
        "Item 7. Management's Discussion",
        "Revenue",
        "$ 1,234",
        "Sales rose - again.",
        "Next line",
        "inline words stay together",
    ]


def test_plain_text_filings_pass_through() -> None:
    assert html_to_text("ITEM 7.  MANAGEMENT'S\n\n  DISCUSSION &amp; ANALYSIS") == (
        "ITEM 7. MANAGEMENT'S\nDISCUSSION & ANALYSIS"
    )


# --- The submissions index ------------------------------------------------------------


def submissions(rows: list[tuple[str, str, str, str, str]]) -> dict[str, object]:
    """rows: (accession, form, filing date, acceptance time or "", main document)."""
    return {
        "filings": {
            "recent": {
                "accessionNumber": [r[0] for r in rows],
                "form": [r[1] for r in rows],
                "filingDate": [r[2] for r in rows],
                "reportDate": ["" for _ in rows],
                "acceptanceDateTime": [r[3] for r in rows],
                "primaryDocument": [r[4] for r in rows],
            },
            "files": [],
        }
    }


def test_documents_carry_their_acceptance_and_availability() -> None:
    page = submissions(
        [
            # accepted 10:00 New York on a session: usable at that day's close
            ("A-1", "10-Q", "2024-03-05", "2024-03-05T15:00:00.000Z", "q.htm"),
            # accepted 16:05 New York, after the close: usable at the next close
            ("A-2", "10-K", "2024-03-05", "2024-03-05T21:05:00.000Z", "k.htm"),
            # no acceptance time: the latest time the filing date allows (17:30)
            ("A-3", "10-Q", "2024-03-07", "", "old.htm"),
            ("A-4", "8-K", "2024-03-05", "2024-03-05T15:00:00.000Z", "e.htm"),
            ("A-5", "10-K/A", "2024-03-05", "2024-03-05T15:00:00.000Z", "a.htm"),
            ("A-6", "10-Q", "2023-12-29", "2023-12-29T15:00:00.000Z", "early.htm"),
        ]
    )
    docs = documents_from_submissions(CIK, [page], date(2024, 1, 1))
    assert sorted(docs) == ["A-1", "A-2", "A-3"]  # no 8-K, amendment or pre-start filing
    assert docs["A-1"].available_at == datetime(2024, 3, 5, 21, 0, tzinfo=UTC)
    assert docs["A-2"].available_at == datetime(2024, 3, 6, 21, 0, tzinfo=UTC)
    assert docs["A-3"].acceptance_source == "filed_date"
    assert docs["A-3"].available_at == datetime(2024, 3, 8, 21, 0, tzinfo=UTC)
    assert docs["A-2"].url == f"{ARCHIVES_URL}/123456/A2/k.htm"


# --- Sections in saved filings ------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "mdna", "risk"),
    [
        (
            "320193_10-K_0000320193-26-000026.txt.gz",
            ("The following discussion should be read", "2026 Form 10-K | 29"),
            ("The following summarizes factors", "2026 Form 10-K | 19"),
        ),
        (
            "320193_10-Q_0000320193-26-000020.txt.gz",
            ("This Item and other sections", "estimates since the 2025 Form 10-K."),
            ("The Company's business, reputation", "Q3 2026 Form 10-Q | 23"),
        ),
        (
            # GM's 10-Q Risk Factors only refers back to the 10-K: too short to use.
            "1467858_10-Q_0001467858-26-000059.txt.gz",
            ("Basis of Presentation This Management's Discussion", "* * * * * * *"),
            None,
        ),
        # Wells Fargo's 10-K incorporates both sections by reference from its annual
        # report (Exhibit 13), so neither is in the main document.
        ("72971_10-K_0000072971-26-000133.txt.gz", None, None),
    ],
)  # fmt: skip
def test_sections_of_saved_filings(
    name: str, mdna: tuple[str, str] | None, risk: tuple[str, str] | None
) -> None:
    form = name.split("_")[1]
    found = extract(fixture(name), form)
    for section, want in (("mdna", mdna), ("risk_factors", risk)):
        got = found[section]  # type: ignore[index]
        if want is None:
            assert got is None, section
        else:
            assert got is not None, section
            assert got.startswith(want[0]), section
            assert got.endswith(want[1]), section


def test_the_body_wins_over_the_table_of_contents() -> None:
    body = para(900)
    text = "\n".join(
        [
            "Item 1A.", "Risk Factors", "Item 7.", "Management's Discussion and Analysis",
            "Item 7A.", "Quantitative and Qualitative Disclosures",
            "Item 7. Management's Discussion and Analysis of Financial Condition and Results"
            " of Operations",
            body,
            "Item 7A. Quantitative and Qualitative Disclosures About Market Risk",
            "Market risk text.",
        ]
    )  # fmt: skip
    assert extract(text, "10-K")["mdna"] == body


def test_title_headings_with_running_page_headers() -> None:
    # No item headings in the body; the section title repeats at the top of every page.
    first, second = para(600, "loans"), para(600, "deposits")
    text = "\n".join(
        [
            "Management's discussion and analysis",
            first,
            "Management's discussion and analysis",
            second,
            "Report of Independent Registered Public Accounting Firm",
            "Opinion text.",
        ]
    )
    assert extract(text, "10-K")["mdna"] == "\n".join(
        [first, "Management's discussion and analysis", second]
    )


def test_a_start_with_no_end_and_a_short_section_are_missing() -> None:
    no_end = "Item 7. Management's Discussion and Analysis\n" + para(900)
    assert extract(no_end, "10-K")["mdna"] is None
    short_k = "Item 1A. Risk Factors\n" + para(600) + "\nItem 1B. Unresolved Staff Comments"
    assert len(para(600)) < 5000
    assert extract(short_k, "10-K")["risk_factors"] is None
    assert extract(short_k, "10-Q")["risk_factors"] == para(600)
    with pytest.raises(ValueError, match="no section rules"):
        extract(no_end, "8-K")


def test_sentences_skip_tables_and_fragments() -> None:
    text = (
        "Apple Inc. reported higher net sales in the U.S. market this year. "
        "Margins fell slightly. Services revenue grew because of higher subscription volumes.\n"
        "Total net sales $ 94,036 $ 85,777 10 %\n"
        "Table of Contents"
    )
    assert sentences(text) == [
        "Apple Inc. reported higher net sales in the U.S. market this year.",
        "Services revenue grew because of higher subscription volumes.",
    ]


# --- Scores and features ------------------------------------------------------------


def test_summarise_a_sections_tone() -> None:
    probs: list[Probabilities] = [(0.8, 0.1, 0.1), (0.1, 0.7, 0.2), (0.2, 0.1, 0.7)]
    assert summarise(probs) == Score(3, 0.066667, 0.333333, 0.333333)
    assert summarise([]) == Score(0, None, None, None)


def filing(accn: str, form: str, day: int, tone: float | None, risk: str | None) -> FilingText:
    at = datetime(2024, 3, day, 15, 0, tzinfo=UTC)
    return FilingText(accn, CIK, form, at, at, tone, risk)


def test_changes_compare_with_the_previous_filing_of_the_same_form() -> None:
    risks = "supply chain risk competition risk regulation"
    feats = text_features(
        [
            filing("K1", "10-K", 1, 0.10, risks),
            filing("Q1", "10-Q", 4, -0.05, None),
            filing("K2", "10-K", 5, 0.04, risks + " tariffs tariffs"),
            filing("Q2", "10-Q", 6, None, None),
        ]
    )
    by = {f.accn: f for f in feats}
    assert by["K1"].tone_change is None
    assert by["K1"].risk_change is None
    assert by["Q1"].tone_change is None  # its previous filing is a 10-K, not a 10-Q
    assert by["K2"].tone_change == pytest.approx(-0.06)
    expected = 1 - cosine(word_counts(risks), word_counts(risks + " tariffs tariffs"))
    assert by["K2"].risk_change == pytest.approx(round(expected, 6))
    assert 0 < expected < 1
    assert by["Q2"].tone_change is None  # no tone of its own
    same = text_features([filing("K1", "10-K", 1, 0.1, risks), filing("K2", "10-K", 5, 0.1, risks)])
    assert same[1].risk_change == 0.0
    other = FilingText(
        "X", "0000999999", "10-K", same[0].available_at, same[0].available_at, 0.0, None
    )
    with pytest.raises(ValueError, match="one company"):
        text_features([filing("K1", "10-K", 1, 0.1, risks), other])


# --- Store, point in time and caching -----------------------------------------------

MDNA_BODY = para(900, "sales")
RISK_BODY = para(2100, "risk")


def filing_html(tone_word: str) -> bytes:
    return (
        "<html><body>"
        "<p>Item 1A. Risk Factors</p>"
        f"<p>{RISK_BODY}</p>"
        "<p>Item 1B. Unresolved Staff Comments</p>"
        "<p>Item 7. Management's Discussion and Analysis</p>"
        f"<p>{MDNA_BODY}</p><p>Demand was {tone_word} across every region this quarter.</p>"
        "<p>Item 7A. Quantitative and Qualitative Disclosures About Market Risk</p>"
        "</body></html>"
    ).encode()


class FakeEdgar:
    def __init__(self) -> None:
        self.calls: list[str] = []
        k1, k2, q = "0000123456-24-000001", "0000123456-25-000001", "0000123456-25-000002"
        self.index = submissions(
            [
                (k1, "10-K", "2024-03-05", "2024-03-05T21:05:00.000Z", "k1.htm"),
                (k2, "10-K", "2025-03-04", "2025-03-04T15:00:00.000Z", "k2.htm"),
                (q, "10-Q", "2025-05-01", "2025-05-01T15:00:00.000Z", "q.htm"),
            ]
        )

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        if url == f"{DATA_URL}/submissions/CIK{CIK}.json":
            return json.dumps(self.index).encode()
        if url.endswith("k1.htm"):
            return filing_html("strong")
        if url.endswith("k2.htm"):
            return filing_html("weak")
        if url.endswith("q.htm"):
            return b"<html><body><p>Item 1. Financial Statements</p></body></html>"
        raise AssertionError(url)


class CountingScorer:
    model = "test-model"
    revision = "r1"
    device = "cpu"

    def __init__(self) -> None:
        self.calls = 0

    def score(self, sentences: Sequence[str]) -> list[Probabilities]:
        self.calls += 1
        return [((0.9, 0.05, 0.05) if "strong" in s else (0.1, 0.6, 0.3)) for s in sentences]


def test_fetch_and_score_once_then_read_from_the_cache() -> None:
    store = TextStore(sqlite3.connect(":memory:"))
    edgar, scorer = FakeEdgar(), CountingScorer()
    first = fetch_company(SecData(edgar), store, CIK, date(2024, 1, 1), date(2025, 12, 31))
    assert first == {"fetched": 3, "cached": 0, "mdna": 2, "risk_factors": 2}
    assert score_pending(store, scorer) == 2  # the 10-Q has no MD&A to score
    assert scorer.calls == 2

    edgar.calls.clear()
    again = fetch_company(SecData(edgar), store, CIK, date(2024, 1, 1), date(2025, 12, 31))
    assert again == {"fetched": 0, "cached": 3, "mdna": 0, "risk_factors": 0}
    assert edgar.calls == [f"{DATA_URL}/submissions/CIK{CIK}.json"]  # no documents
    assert score_pending(store, scorer) == 0
    assert scorer.calls == 2
    # A new model revision scores everything again, without touching the old scores.
    scorer.revision = "r2"
    assert score_pending(store, scorer) == 2


def test_features_are_point_in_time() -> None:
    store = TextStore(sqlite3.connect(":memory:"))
    edgar, scorer = FakeEdgar(), CountingScorer()
    fetch_company(SecData(edgar), store, CIK, date(2024, 1, 1), date(2025, 12, 31))
    score_pending(store, scorer)

    def feats(at: datetime) -> list[str]:
        return [f.accn for f in store.features(CIK, at, scorer.model, scorer.revision)]

    # The first 10-K was accepted at 16:05 New York on 5 March 2024, after the close.
    assert feats(datetime(2024, 3, 5, 21, 0, tzinfo=UTC)) == []
    assert feats(datetime(2024, 3, 6, 21, 0, tzinfo=UTC)) == ["0000123456-24-000001"]
    # The second 10-K, accepted at 10:00 New York, is usable from that day's close.
    assert feats(datetime(2025, 3, 4, 20, 59, tzinfo=UTC)) == ["0000123456-24-000001"]
    later = store.features(CIK, datetime(2025, 3, 4, 21, 0, tzinfo=UTC), "test-model", "r1")
    assert [f.accn for f in later] == ["0000123456-24-000001", "0000123456-25-000001"]
    assert later[0].tone is not None
    assert later[1].tone is not None
    assert later[1].tone_change == pytest.approx(later[1].tone - later[0].tone)
    assert later[1].tone < later[0].tone  # "weak" demand against "strong"
    assert later[1].risk_change == 0.0  # the same Risk Factors text
    # Another model's scores are never mixed in.
    assert store.features(CIK, later[1].available_at, "other", "r1")[1].tone is None


def test_section_names_are_checked_before_reaching_sql() -> None:
    store = TextStore(sqlite3.connect(":memory:"))
    with pytest.raises(ValueError, match="unknown section"):
        store.section("x", "mdna; DROP TABLE filing_text")  # type: ignore[arg-type]
    with pytest.raises(KeyError):
        store.section("missing", "mdna")


def test_document_type_is_frozen() -> None:
    doc = Document(
        "A", CIK, "10-K", date(2024, 1, 2), "k.htm", datetime(2024, 1, 2, tzinfo=UTC), "edgar"
    )
    with pytest.raises(AttributeError):
        doc.name = "other.htm"  # type: ignore[misc]


def test_one_model_and_revision_is_scored_on_one_device() -> None:
    store = TextStore(sqlite3.connect(":memory:"))
    edgar, scorer = FakeEdgar(), CountingScorer()
    fetch_company(SecData(edgar), store, CIK, date(2024, 1, 1), date(2025, 12, 31))
    scorer.device = "cuda:Test GPU"
    assert score_pending(store, scorer, limit=1) == 1
    # Finishing the same model and revision on a CPU would mix the two devices' scores.
    scorer.device = "cpu"
    with pytest.raises(ValueError, match="one device only"):
        score_pending(store, scorer)
    scorer.device = "cuda:Test GPU"
    assert score_pending(store, scorer) == 1


def test_a_version_1_store_gains_the_device_column(tmp_path: Path) -> None:
    path = tmp_path / "text.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(
        """CREATE TABLE section_scores (
               accn TEXT NOT NULL, section TEXT NOT NULL, model TEXT NOT NULL,
               revision TEXT NOT NULL, sentences INTEGER NOT NULL, tone REAL,
               positive REAL, negative REAL, scored_at TEXT NOT NULL,
               PRIMARY KEY (accn, section, model, revision)) WITHOUT ROWID;
           INSERT INTO section_scores VALUES
               ('a', 'mdna', 'm', 'r', 3, 0.1, 0.4, 0.3, '2026-12-01T00:00:00+00:00');
           PRAGMA user_version = 1;"""
    )
    conn.close()
    store = TextStore.open(path)
    assert store.conn.execute("PRAGMA user_version").fetchone() == (2,)
    assert store.conn.execute("SELECT device FROM section_scores").fetchall() == [("cpu",)]


def _tf(accn: str, day: int, tone: float | None, risk: float | None = None) -> TextFeatures:
    at = datetime(2024, 1, day, 21, tzinfo=UTC)
    return TextFeatures(accn=accn, cik="1", form="10-Q", available_at=at, tone=tone,
                        tone_change=None, risk_change=risk)  # fmt: skip


def test_text_signals_read_only_filings_available_and_recent_enough() -> None:
    h = TextHistory({"1": [_tf("a", 2, 0.1, 0.3), _tf("b", 10, None), _tf("c", 20, 0.5)]})
    day = timedelta(days=1)
    at = datetime(2024, 1, 15, 21, tzinfo=UTC)
    # "c" is not available yet; "b" has no tone, so the tone comes from "a"
    assert h.value("1", "tone", at, 30 * day) == 0.1
    # too old for a 5-day limit, and nothing newer defines it
    assert h.value("1", "tone", at, 5 * day) is None
    # a filing available exactly at the decision time counts
    assert h.value("1", "tone", datetime(2024, 1, 20, 21, tzinfo=UTC), day) == 0.5
    assert h.value("2", "tone", at, 30 * day) is None


def test_risk_factor_stability_is_minus_the_change() -> None:
    assert SIGNALS["risk_factor_stability"].sign == -1.0
    assert SIGNALS["risk_factor_stability"].feature == "risk_change"
    assert SIGNALS["mdna_tone"].sign == SIGNALS["mdna_tone_change"].sign == 1.0
