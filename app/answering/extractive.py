"""Answerers and the question-answering engine.

``ExtractiveAnswerer`` (default) answers with the source sentences themselves,
so every word of the answer is verifiable. ``LlmAnswerer`` (optional, see
llm.py) may rephrase, but only after the code-side support gate has passed,
and only quotes it can prove exist are shown.
"""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from ..config import Settings
from ..retrieval import Retriever
from ..text import normalize_ws
from .query import QueryTerm, build_query
from .support import Candidate, decide, score_candidates


@dataclass
class Citation:
    n: int
    document_id: int
    document_name: str
    title: str | None
    version_no: int
    indexed_at: float | None
    page: int | None
    section: str | None
    line: int | None
    location: str
    kind: str
    quote: str
    table_header: str | None
    context_before: str | None
    context_after: str | None
    coverage: float


@dataclass
class Answer:
    question: str
    supported: bool
    answer: str | None
    reason: str | None
    citations: list[Citation] = field(default_factory=list)
    closest: list[Citation] = field(default_factory=list)  # shown only when not supported, clearly labelled
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Answerer(Protocol):
    name: str

    def compose(self, question: str, citations: list[Citation]) -> tuple[str, list[Citation], dict[str, Any]]:
        """Return (answer_text, citations_to_show, diagnostics). Only called when supported."""


def location_label(page: int | None, section: str | None, line: int | None, title: str | None) -> str:
    parts = []
    if section and title and section.startswith(title + " › "):
        section = section[len(title) + 3:]  # "Policy › Scope" -> "Scope"
    if page is not None:
        parts.append(f"Page {page}")
    if section and section != title:
        parts.append(section)
    if line is not None:
        parts.append(f"line {line}")
    return " · ".join(parts) or "Start of document"


def to_citation(n: int, c: Candidate) -> Citation:
    hit = c.hit
    header = None
    if c.kind == "row" and "[table: " in hit.context:
        header = hit.context.split("[table: ", 1)[1][:-1]
    prev_unit = next((u for u in reversed(hit.units) if u[1] <= c.start), None)
    next_unit = next((u for u in hit.units if u[0] >= c.end), None)
    return Citation(
        n=n, document_id=hit.document_id, document_name=hit.document_name, title=hit.title,
        version_no=hit.version_no, indexed_at=hit.indexed_at, page=hit.page, section=hit.section, line=c.line,
        location=location_label(hit.page, hit.section, c.line, hit.title), kind=c.kind, quote=c.quote,
        table_header=header,
        context_before=hit.text[prev_unit[0]:prev_unit[1]] if prev_unit and c.kind != "row" else None,
        context_after=hit.text[next_unit[0]:next_unit[1]] if next_unit and c.kind != "row" else None,
        coverage=c.coverage,
    )


def render_quote(c: Citation) -> str:
    if c.kind == "row" and c.table_header:
        heads = [h.strip() for h in c.table_header.split("|")]
        cells = [x.strip() for x in c.quote.split("|")]
        if len(heads) == len(cells):
            return "; ".join(f"{h}: {v}" for h, v in zip(heads, cells)) + "."
    text = normalize_ws(c.quote)
    return text if re.search(r"[.!?:]$", text) else text + "."


class ExtractiveAnswerer:
    name = "extractive"

    def compose(self, question: str, citations: list[Citation]) -> tuple[str, list[Citation], dict[str, Any]]:
        # The answer is the best passage plus any other cited passage from the same
        # section; passages from elsewhere stay listed as sources but are not merged in.
        top = citations[0]
        same_place = [c for c in citations
                      if (c.document_id, c.section, c.page) == (top.document_id, top.section, top.page)]
        return " ".join(f"{render_quote(c)} [{c.n}]" for c in same_place), citations, {}


class QAEngine:
    def __init__(self, settings: Settings, retriever: Retriever, answerer: Answerer):
        self.settings = settings
        self.retriever = retriever
        self.answerer = answerer

    def ask(self, conn: sqlite3.Connection, question: str) -> Answer:
        t0 = time.perf_counter()
        question = normalize_ws(question)[:1000]
        terms: list[QueryTerm] = build_query(question)
        conn.execute("BEGIN")  # one consistent snapshot even if the worker publishes meanwhile
        try:
            result = self.retriever.search(conn, terms, self.settings.retrieve_k)
        finally:
            conn.execute("COMMIT")
        t_retrieve = time.perf_counter()
        candidates = score_candidates(terms, result)
        decision = decide(terms, candidates, self.settings)
        diagnostics: dict[str, Any] = {
            "retriever": self.retriever.name,
            "answerer": self.answerer.name,
            "query_terms": [" ".join(t.words) for t in terms],
            "best_coverage": decision.best.coverage if decision.best else 0.0,
            "min_coverage": self.settings.min_coverage,
            "matched_terms": decision.best.matched if decision.best else [],
            "missing_terms": decision.best.missing if decision.best else [],
            "chunks_searched": result.corpus_size,
        }
        if not decision.supported:
            closest = []
            seen = set()
            for c in candidates:
                if c.hit.chunk_id in seen:
                    continue
                seen.add(c.hit.chunk_id)
                closest.append(to_citation(len(closest) + 1, c))
                if len(closest) == 2:
                    break
            diagnostics["timings_ms"] = _ms(t0, t_retrieve)
            return Answer(question, False, None, decision.reason, [], closest, diagnostics)

        citations = [to_citation(i + 1, c) for i, c in enumerate(decision.chosen)]
        text, shown, extra = self.answerer.compose(question, citations)
        diagnostics.update(extra)
        diagnostics["timings_ms"] = _ms(t0, t_retrieve)
        return Answer(question, True, text, None, shown, [], diagnostics)


def _ms(t0: float, t_retrieve: float) -> dict[str, float]:
    end = time.perf_counter()
    return {"retrieve": round((t_retrieve - t0) * 1000, 2), "total": round((end - t0) * 1000, 2)}
