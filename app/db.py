"""SQLite storage: schema, connections and write transactions.

SQLite in WAL mode lets the API (reader) and the worker (writer) run in
separate processes without blocking each other. Every state change that must
be all-or-nothing (accepting an upload, publishing a new version) happens in a
single ``BEGIN IMMEDIATE`` transaction.
"""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id                INTEGER PRIMARY KEY,
    name              TEXT NOT NULL,
    name_key          TEXT NOT NULL UNIQUE,          -- case-insensitive identity of a document
    active_version_id INTEGER,                       -- the only version that is ever searched
    created_at        REAL NOT NULL,
    updated_at        REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS versions (
    id           INTEGER PRIMARY KEY,
    document_id  INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    version_no   INTEGER NOT NULL,
    sha256       TEXT NOT NULL,
    filename     TEXT NOT NULL,
    media_type   TEXT NOT NULL,                      -- pdf | markdown | text
    title        TEXT,                               -- detected document title
    size_bytes   INTEGER NOT NULL,
    status       TEXT NOT NULL,                      -- queued | processing | ready | failed | superseded
    error        TEXT,
    progress     REAL NOT NULL DEFAULT 0,
    num_pages    INTEGER,
    num_chunks   INTEGER,
    created_at   REAL NOT NULL,
    indexed_at   REAL,
    UNIQUE(document_id, version_no)
);
CREATE INDEX IF NOT EXISTS ix_versions_doc ON versions(document_id);
CREATE INDEX IF NOT EXISTS ix_versions_sha ON versions(sha256);

CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY,
    version_id   INTEGER NOT NULL UNIQUE REFERENCES versions(id) ON DELETE CASCADE,
    status       TEXT NOT NULL,                      -- queued | running | done | failed | cancelled
    attempts     INTEGER NOT NULL DEFAULT 0,
    available_at REAL NOT NULL,                      -- for retry back-off
    lease_until  REAL,                               -- running jobs whose lease expired are reclaimed
    worker_id    TEXT,
    last_error   TEXT,
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_jobs_claim ON jobs(status, available_at);

CREATE TABLE IF NOT EXISTS chunks (
    id           INTEGER PRIMARY KEY,
    document_id  INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    version_id   INTEGER NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    ord          INTEGER NOT NULL,
    text         TEXT NOT NULL,                      -- verbatim source text (whitespace-normalised)
    context      TEXT NOT NULL,                      -- document title + section heading (+ table header)
    page         INTEGER,                            -- PDFs
    section      TEXT,
    line_start   INTEGER,                            -- Markdown / text
    line_end     INTEGER,
    units_json   TEXT NOT NULL                       -- sentence / row spans: [[start, end, line, kind], ...]
);
CREATE INDEX IF NOT EXISTS ix_chunks_version ON chunks(version_id);

-- Full-text index over chunks (external content table kept in sync by triggers).
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, context, content='chunks', content_rowid='id', tokenize='porter unicode61'
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_vocab USING fts5vocab(chunks_fts, 'row');

CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text, context) VALUES (new.id, new.text, new.context);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text, context) VALUES ('delete', old.id, old.text, old.context);
END;

-- Monotonic counters: 'status_seq' drives the live status stream,
-- 'index_gen' invalidates in-memory retrieval caches.
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
INSERT OR IGNORE INTO meta(key, value) VALUES ('status_seq', 0), ('index_gen', 0);
"""


_JOURNAL_MODE = os.getenv("SQLITE_JOURNAL_MODE", "WAL").upper()
if _JOURNAL_MODE not in {"WAL", "DELETE", "TRUNCATE"}:
    raise ValueError("SQLITE_JOURNAL_MODE must be WAL, DELETE or TRUNCATE")


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    # WAL lets readers and the writer work at the same time. On network file shares
    # (e.g. Azure Files) set SQLITE_JOURNAL_MODE=DELETE, which only needs file locks.
    conn.execute(f"PRAGMA journal_mode={_JOURNAL_MODE}")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db(db_path: Path) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()


@contextmanager
def write_tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Serialised write transaction; rolls back on any exception."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def bump(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("UPDATE meta SET value = value + 1 WHERE key = ?", (key,))


def read_meta(conn: sqlite3.Connection, key: str) -> int:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return int(row["value"]) if row else 0


def now() -> float:
    return time.time()
