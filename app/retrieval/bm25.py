"""Alternative retriever: pure-Python BM25 over an in-memory index.

Exists to prove retrieval is swappable (RETRIEVER=bm25) and as a reference
implementation for tests. The index is rebuilt lazily whenever the worker
publishes a new version (meta.index_gen changes).
"""
from __future__ import annotations

import sqlite3
import threading
from collections import Counter, defaultdict

from ..answering.query import QueryTerm
from ..db import read_meta
from ..text import stem, tokenize
from .base import ACTIVE_JOIN, HIT_COLUMNS, SearchResult, idf, row_to_hit

K1, B, CONTEXT_WEIGHT = 1.2, 0.75, 0.4


class _Index:
    def __init__(self, rows: list[sqlite3.Row]):
        self.rows = {r["chunk_id"]: r for r in rows}
        self.tf: dict[int, Counter[str]] = {}
        self.postings: dict[str, set[int]] = defaultdict(set)
        self.bigrams: dict[int, set[tuple[str, str]]] = {}
        for r in rows:
            body = [stem(t) for t in tokenize(r["text"])]
            ctx = [stem(t) for t in tokenize(r["context"])]
            counts: Counter[str] = Counter(body)
            for t in ctx:
                counts[t] += CONTEXT_WEIGHT
            self.tf[r["chunk_id"]] = counts
            self.bigrams[r["chunk_id"]] = set(zip(body, body[1:]))
            for t in counts:
                self.postings[t].add(r["chunk_id"])
        self.n = len(rows)
        self.avg_len = (sum(sum(c.values()) for c in self.tf.values()) / self.n) if self.n else 0.0


class Bm25Retriever:
    name = "bm25"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[int, _Index]] = {}

    def _index(self, conn: sqlite3.Connection) -> _Index:
        key = conn.execute("PRAGMA database_list").fetchone()["file"]
        gen = read_meta(conn, "index_gen")
        with self._lock:
            cached = self._cache.get(key)
            if cached and cached[0] == gen:
                return cached[1]
            rows = conn.execute(f"SELECT {HIT_COLUMNS} FROM chunks c {ACTIVE_JOIN}").fetchall()
            index = _Index(rows)
            self._cache[key] = (gen, index)
            return index

    def search(self, conn: sqlite3.Connection, terms: list[QueryTerm], k: int) -> SearchResult:
        index = self._index(conn)
        if not terms or index.n == 0:
            return SearchResult([], {}, index.n)
        stems = {s for t in terms for s in t.stems} | {s for t in terms for s in t.synonyms}
        weights = {s: idf(index.n, len(index.postings.get(s, ()))) for s in stems}
        query_weights: Counter[str] = Counter()
        for t in terms:
            for s in t.stems:
                query_weights[s] = max(query_weights[s], 1.0)
            for s in t.synonyms:
                query_weights[s] = max(query_weights[s], 0.8)

        scores: Counter[int] = Counter()
        for s, qw in query_weights.items():
            for cid in index.postings.get(s, ()):
                tf = index.tf[cid][s]
                length = sum(index.tf[cid].values())
                norm = tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / (index.avg_len or 1)))
                scores[cid] += qw * weights[s] * norm
        for t in terms:  # phrase bonus for word+number terms
            if t.is_phrase:
                for cid in index.postings.get(t.stems[0], ()):
                    if tuple(t.stems) in index.bigrams[cid]:
                        scores[cid] += weights.get(t.stems[0], 1.0)
        hits = [row_to_hit(index.rows[cid], score) for cid, score in scores.most_common(k)]
        return SearchResult(hits, weights, index.n)
