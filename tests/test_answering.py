"""Requirements 02, 03, 05: answers with exact sources; refuse when unsupported; swappable parts."""
import json

import pytest

from app.answering import make_engine
from app.answering.extractive import ExtractiveAnswerer, QAEngine
from app.answering.llm import LlmAnswerer
from app.answering.query import build_query
from app.retrieval import make_retriever

from .conftest import ROOT

EVAL = json.loads((ROOT / "eval" / "own-questions.json").read_text())["questions"]
ANSWERABLE = [q for q in EVAL if q["expect_doc"]]
UNANSWERABLE = [q for q in EVAL if not q["expect_doc"]]


@pytest.fixture(params=["fts5", "bm25"])
def any_engine(request, settings):
    return QAEngine(settings, make_retriever(request.param), ExtractiveAnswerer())


def test_eval_set_quality(indexed_samples, conn, any_engine):
    correct = wrong = 0
    for item in ANSWERABLE:
        a = any_engine.ask(conn, item["q"])
        if a.supported:
            ok = a.citations[0].document_name == item["expect_doc"] and \
                item["expect_text"].lower() in " ".join(c.quote for c in a.citations).lower()
            correct += ok
            wrong += not ok
    assert wrong == 0, "an answerable question was answered from the wrong passage"
    assert correct >= len(ANSWERABLE) - 2


@pytest.mark.parametrize("item", UNANSWERABLE, ids=lambda i: i["q"][:40])
def test_unanswerable_questions_are_refused(indexed_samples, conn, any_engine, item):
    a = any_engine.ask(conn, item["q"])
    assert not a.supported
    assert a.answer is None and a.citations == []
    assert a.reason


def test_every_quote_exists_verbatim_in_the_current_source(indexed_samples, conn, engine):
    for item in ANSWERABLE:
        a = engine.ask(conn, item["q"])
        for c in a.citations:
            row = conn.execute("SELECT c.text FROM chunks c JOIN documents d ON d.active_version_id = c.version_id "
                               "WHERE d.id = ?", (c.document_id,)).fetchall()
            assert any(c.quote in r["text"] for r in row), c.quote


def test_citations_carry_document_and_location(indexed_samples, conn, engine):
    pdf = engine.ask(conn, "What is the minimum password length?").citations[0]
    assert pdf.document_name == "password-and-mfa-policy.pdf"
    assert pdf.page == 1 and pdf.location.startswith("Page 1")
    md = engine.ask(conn, "How often are laptops replaced?").citations[0]
    assert md.line is not None and "Company laptops" in md.location
    assert md.version_no == 1


def test_identifiers_with_numbers_must_match_exactly(indexed_samples, conn, engine):
    a = engine.ask(conn, "What is the response time for a SEV-4 incident?")
    assert a.supported and a.citations[0].quote.startswith("SEV-4")
    assert not engine.ask(conn, "What is the response time for a SEV-7 incident?").supported


def test_questions_in_documents_are_not_evidence(upload, worker, conn, engine):
    upload("faq.md", b"# FAQ\n\n- What is the minimum password length?\n- How long is email kept?\n")
    worker.run_until_idle()
    assert not engine.ask(conn, "What is the minimum password length?").supported


def test_empty_corpus_and_empty_question(conn, engine):
    assert not engine.ask(conn, "What is the minimum password length?").supported
    a = engine.ask(conn, "what is the?")
    assert not a.supported and "no searchable words" in a.reason


def test_query_keeps_word_number_identifiers_together():
    keys = [t.key for t in build_query("Who leads a SEV-1 incident in version 2?")]
    assert "sev 1" in keys and "version 2" in keys and "incid" in keys


def test_threshold_is_configuration(indexed_samples, conn, monkeypatch):
    monkeypatch.setenv("MIN_COVERAGE", "0.99")
    from app.config import get_settings
    strict = make_engine(get_settings())
    assert not strict.ask(conn, "What is the minimum password length?").supported


# ----------------------------------------------------------------------- optional LLM answerer
def llm_engine(settings, reply=None, raises=None, calls=None):
    def transport(url, body, headers, timeout):
        if calls is not None:
            calls.append(body)
        if raises:
            raise raises
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}
    return QAEngine(settings, make_retriever("fts5"), LlmAnswerer(settings, transport=transport))


def test_llm_answer_with_verified_quote(indexed_samples, conn, settings):
    reply = {"answer": "At least 14 characters.",
             "quotes": [{"passage": 1, "text": "Passwords must be at least 14 characters long."}]}
    a = llm_engine(settings, reply).ask(conn, "What is the minimum password length?")
    assert a.supported and a.answer.startswith("At least 14 characters.") and len(a.citations) == 1


def test_llm_with_invented_quote_falls_back_to_extractive(indexed_samples, conn, settings):
    reply = {"answer": "Twenty characters.", "quotes": [{"passage": 1, "text": "Passwords need 20 characters."}]}
    a = llm_engine(settings, reply).ask(conn, "What is the minimum password length?")
    assert a.supported and "14 characters" in a.answer and "llm_fallback" in a.diagnostics


def test_llm_outage_falls_back(indexed_samples, conn, settings):
    a = llm_engine(settings, raises=TimeoutError("timed out")).ask(conn, "What is the minimum password length?")
    assert a.supported and "14 characters" in a.answer


def test_llm_is_never_asked_when_documents_do_not_support(indexed_samples, conn, settings):
    calls = []
    a = llm_engine(settings, {"answer": "26 weeks", "quotes": []}, calls=calls).ask(
        conn, "How many days of parental leave do I get?")
    assert not a.supported and calls == []
