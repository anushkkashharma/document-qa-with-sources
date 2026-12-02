"""The sample documents and questions provided with the brief (samples/, eval/questions.json)."""
import json

import pytest

from app.answering.extractive import ExtractiveAnswerer, QAEngine
from app.retrieval import make_retriever

from .conftest import PROVIDED, ROOT

QUESTIONS = json.loads((ROOT / "eval" / "questions.json").read_text())["questions"]


@pytest.fixture
def provided_indexed(upload, worker):
    for f in sorted(PROVIDED.iterdir()):
        if f.is_file() and f.suffix in {".pdf", ".md"} and "question" not in f.name:
            upload(f.name, f)
    worker.run_until_idle()


@pytest.mark.parametrize("retriever", ["fts5", "bm25"])
@pytest.mark.parametrize("item", QUESTIONS, ids=lambda i: i["q"][:45])
def test_provided_question(provided_indexed, conn, settings, retriever, item):
    engine = QAEngine(settings, make_retriever(retriever), ExtractiveAnswerer())
    a = engine.ask(conn, item["q"])
    if item["expect_doc"] is None:
        assert not a.supported, f"should refuse, answered: {a.answer}"
        return
    assert a.supported, a.reason
    assert a.citations[0].document_name == item["expect_doc"]
    assert item["expect_text"].lower() in " ".join(c.quote for c in a.citations).lower()


def test_changed_provided_policy_replaces_the_old_one(provided_indexed, upload, worker, conn, settings):
    engine = QAEngine(settings, make_retriever("fts5"), ExtractiveAnswerer())
    q = "How many days a week can I work from home?"
    assert "3 days" in engine.ask(conn, q).answer
    upload("remote-work-and-vpn-policy.pdf", PROVIDED / "updated" / "remote-work-and-vpn-policy.pdf")
    worker.run_until_idle()
    a = engine.ask(conn, q)
    assert "2 days" in a.answer and a.citations[0].version_no == 2
