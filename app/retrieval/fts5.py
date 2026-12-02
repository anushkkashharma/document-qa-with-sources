"""Default retriever: SQLite FTS5 with BM25 ranking (no extra services)."""
from __future__ import annotations

import sqlite3

from ..answering.query import QueryTerm
from ..text import synonym_words
from .base import ACTIVE_JOIN, HIT_COLUMNS, SearchResult, idf, row_to_hit


class Fts5Retriever:
    name = "fts5"

    def search(self, conn: sqlite3.Connection, terms: list[QueryTerm], k: int) -> SearchResult:
        n = conn.execute("SELECT COUNT(*) FROM chunks c " + ACTIVE_JOIN).fetchone()[0]
        if not terms or n == 0:
            return SearchResult([], {}, n)

        clauses: list[str] = []
        all_stems: set[str] = set()
        for t in terms:
            clauses.append('"' + " ".join(t.words) + '"')  # phrase for word+number terms
            if t.is_phrase:
                clauses.extend(f'"{w}"' for w in t.words if not w.isdigit())
            all_stems.update(t.stems)
            all_stems.update(t.synonyms)
        clauses.extend(f'"{w}"' for w in sorted({w for t in terms for s in t.stems for w in synonym_words(s)}))
        match = " OR ".join(dict.fromkeys(clauses))

        rows = conn.execute(
            f"SELECT {HIT_COLUMNS}, bm25(chunks_fts, 1.0, 0.4) AS rank FROM chunks_fts "
            f"JOIN chunks c ON c.id = chunks_fts.rowid {ACTIVE_JOIN} "
            f"WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?", (match, k)).fetchall()
        hits = [row_to_hit(r, -float(r["rank"])) for r in rows]

        placeholders = ",".join("?" * len(all_stems))
        df = {r["term"]: r["doc"] for r in conn.execute(
            f"SELECT term, doc FROM chunks_vocab WHERE term IN ({placeholders})", tuple(all_stems))}
        weights = {s: idf(n, min(df.get(s, 0), n)) for s in all_stems}
        return SearchResult(hits, weights, n)
