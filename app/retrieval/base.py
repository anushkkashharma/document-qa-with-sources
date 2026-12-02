"""Retriever interface.

A retriever finds candidate chunks for a question and reports how rare each
query term is (IDF). It does not decide whether the question is answered -
that is the support gate's job (answering/support.py).
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass
from typing import Protocol

from ..answering.query import QueryTerm


@dataclass
class ChunkHit:
    chunk_id: int
    document_id: int
    version_id: int
    document_name: str
    title: str | None
    version_no: int
    indexed_at: float | None
    text: str
    context: str
    page: int | None
    section: str | None
    units: list[tuple[int, int, int | None, str]]
    score: float  # higher is better; only comparable within one search


@dataclass
class SearchResult:
    hits: list[ChunkHit]
    idf: dict[str, float]  # stem -> inverse document frequency (absent terms get the maximum)
    corpus_size: int


class Retriever(Protocol):
    name: str

    def search(self, conn: sqlite3.Connection, terms: list[QueryTerm], k: int) -> SearchResult: ...


# Only chunks of each document's *active* version are ever searchable.
HIT_COLUMNS = """
    c.id AS chunk_id, c.document_id, c.version_id, d.name AS document_name, v.title, v.version_no, v.indexed_at,
    c.text, c.context, c.page, c.section, c.units_json
"""
ACTIVE_JOIN = """
    JOIN documents d ON d.id = c.document_id AND d.active_version_id = c.version_id
    JOIN versions v ON v.id = c.version_id
"""


def row_to_hit(row: sqlite3.Row, score: float) -> ChunkHit:
    return ChunkHit(
        chunk_id=row["chunk_id"], document_id=row["document_id"], version_id=row["version_id"],
        document_name=row["document_name"], title=row["title"], version_no=row["version_no"],
        indexed_at=row["indexed_at"], text=row["text"], context=row["context"], page=row["page"],
        section=row["section"], units=[tuple(u) for u in json.loads(row["units_json"])], score=score,
    )


def idf(n_docs: int, df: int) -> float:
    return math.log(1 + (n_docs - df + 0.5) / (df + 0.5))
