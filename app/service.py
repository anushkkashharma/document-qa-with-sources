"""Document lifecycle: accepting uploads, versioning, listing and deleting.

Identity rules (decided here, enforced inside one write transaction):

* A document is identified by its file name (case-insensitive).
* Same name + same bytes as the current/pending version -> duplicate, nothing happens.
* Same bytes already present under another name -> duplicate of that document.
* Same name + different bytes -> a new version is queued. The previous version
  keeps answering questions until the new one is fully indexed, then the
  worker swaps them atomically (see worker.publish_version).
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from .config import Settings
from .db import bump, now, write_tx
from .ingest import media_type_for
from .storage import BlobStore

LIVE_STATUSES = ("queued", "processing", "ready")


class UploadRejected(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class UploadResult:
    outcome: str  # created | new_version | duplicate
    message: str
    document: dict[str, Any]


def clean_filename(name: str) -> str:
    name = Path(name.replace("\\", "/")).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    if not name or name in {".", ".."}:
        raise UploadRejected("A file name is required")
    return name[:200]


class DocumentService:
    def __init__(self, conn: sqlite3.Connection, settings: Settings, blobs: BlobStore):
        self.conn = conn
        self.settings = settings
        self.blobs = blobs

    # ------------------------------------------------------------------ upload
    def upload(self, filename: str, stream: BinaryIO) -> UploadResult:
        filename = clean_filename(filename)
        media_type = media_type_for(filename)
        if media_type is None:
            raise UploadRejected("Only PDF, Markdown (.md) and text (.txt) files are supported", 415)

        sha, size = self.blobs.put_stream(stream, self.settings.max_upload_mb * 1024 * 1024)
        try:
            if size == 0:
                raise UploadRejected("The file is empty")
            head = self.blobs.head(sha, 1024)
            if media_type == "pdf" and not head.lstrip().startswith(b"%PDF-"):
                raise UploadRejected("This file is not a valid PDF", 415)
            if media_type != "pdf" and b"\x00" in head:
                raise UploadRejected("This file does not look like text", 415)
        except UploadRejected:
            release_blob_if_unused(self.conn, self.blobs, sha)
            raise

        name_key = filename.lower()
        ts = now()
        with write_tx(self.conn) as c:
            doc = c.execute("SELECT * FROM documents WHERE name_key = ?", (name_key,)).fetchone()

            if doc is not None:
                latest = c.execute(
                    f"SELECT * FROM versions WHERE document_id = ? AND status IN {LIVE_STATUSES} "
                    "ORDER BY version_no DESC LIMIT 1", (doc["id"],)).fetchone()
                if latest is not None and latest["sha256"] == sha:
                    return UploadResult("duplicate", "This exact file is already uploaded - nothing changed.",
                                        self._doc_dict(doc["id"]))
                self._supersede_pending(c, doc["id"])
                version_no = c.execute("SELECT COALESCE(MAX(version_no), 0) + 1 FROM versions WHERE document_id = ?",
                                       (doc["id"],)).fetchone()[0]
                c.execute("UPDATE documents SET name = ?, updated_at = ? WHERE id = ?", (filename, ts, doc["id"]))
                doc_id, outcome = doc["id"], "new_version"
                message = f"Changed file - version {version_no} is being indexed. Version {version_no - 1} stays " \
                          "searchable until it is ready." if latest is not None else "Re-indexing this file."
            else:
                same = c.execute(
                    f"SELECT d.id, d.name FROM versions v JOIN documents d ON d.id = v.document_id "
                    f"WHERE v.sha256 = ? AND v.status IN {LIVE_STATUSES} LIMIT 1", (sha,)).fetchone()
                if same is not None:
                    return UploadResult("duplicate", f"The same content is already uploaded as '{same['name']}'.",
                                        self._doc_dict(same["id"]))
                cur = c.execute("INSERT INTO documents(name, name_key, created_at, updated_at) VALUES (?,?,?,?)",
                                (filename, name_key, ts, ts))
                doc_id, version_no, outcome = cur.lastrowid, 1, "created"
                message = "Uploaded - indexing has started."

            cur = c.execute(
                "INSERT INTO versions(document_id, version_no, sha256, filename, media_type, size_bytes, status, "
                "created_at) VALUES (?,?,?,?,?,?, 'queued', ?)",
                (doc_id, version_no, sha, filename, media_type, size, ts))
            c.execute("INSERT INTO jobs(version_id, status, available_at, created_at, updated_at) "
                      "VALUES (?, 'queued', ?, ?, ?)", (cur.lastrowid, ts, ts, ts))
            bump(c, "status_seq")

        return UploadResult(outcome, message, self._doc_dict(doc_id))

    def _supersede_pending(self, c: sqlite3.Connection, doc_id: int) -> None:
        """A newer upload makes any not-yet-finished version of the same document obsolete."""
        pending = c.execute("SELECT id FROM versions WHERE document_id = ? AND status IN ('queued','processing')",
                            (doc_id,)).fetchall()
        for row in pending:
            c.execute("UPDATE versions SET status = 'superseded', error = 'Replaced by a newer upload' WHERE id = ?",
                      (row["id"],))
            c.execute("UPDATE jobs SET status = 'cancelled', updated_at = ? WHERE version_id = ? "
                      "AND status IN ('queued','running')", (now(), row["id"]))

    # ------------------------------------------------------------------ read
    def list_documents(self) -> list[dict[str, Any]]:
        ids = [r["id"] for r in self.conn.execute("SELECT id FROM documents ORDER BY updated_at DESC, id DESC")]
        return [self._doc_dict(i) for i in ids]

    def get_document(self, doc_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT id FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return self._doc_dict(doc_id) if row else None

    def _doc_dict(self, doc_id: int) -> dict[str, Any]:
        doc = self.conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        versions = [dict(v) for v in self.conn.execute(
            "SELECT v.id, v.version_no, v.sha256, v.filename, v.media_type, v.size_bytes, v.status, v.error, "
            "v.progress, v.num_pages, v.num_chunks, v.created_at, v.indexed_at, j.attempts "
            "FROM versions v LEFT JOIN jobs j ON j.version_id = v.id "
            "WHERE v.document_id = ? ORDER BY v.version_no DESC", (doc_id,))]
        active = next((v for v in versions if v["id"] == doc["active_version_id"]), None)
        pending = next((v for v in versions if v["status"] in ("queued", "processing")), None)
        latest = versions[0] if versions else None
        # One status the UI can show: what is happening to this document right now.
        if pending:
            status = pending["status"]
        elif latest and latest["status"] == "failed":
            status = "failed"
        elif active:
            status = "ready"
        else:
            status = latest["status"] if latest else "unknown"
        return {
            "id": doc["id"],
            "name": doc["name"],
            "status": status,
            "active_version": active,
            "pending_version": pending,
            "latest_error": latest["error"] if latest and latest["status"] == "failed" else None,
            "versions": versions,
            "created_at": doc["created_at"],
            "updated_at": doc["updated_at"],
        }

    def original_file(self, doc_id: int) -> tuple[Path, str, str] | None:
        row = self.conn.execute(
            f"SELECT v.sha256, v.filename, v.media_type FROM documents d JOIN versions v "
            f"ON v.id = COALESCE(d.active_version_id, (SELECT MAX(id) FROM versions WHERE document_id = d.id "
            f"AND status IN {LIVE_STATUSES})) WHERE d.id = ?", (doc_id,)).fetchone()
        if not row:
            return None
        path = self.blobs.path_for(row["sha256"])
        return (path, row["filename"], row["media_type"]) if path.exists() else None

    # ------------------------------------------------------------------ delete
    def delete_document(self, doc_id: int) -> bool:
        with write_tx(self.conn) as c:
            shas = [r["sha256"] for r in c.execute("SELECT sha256 FROM versions WHERE document_id = ?", (doc_id,))]
            cur = c.execute("DELETE FROM documents WHERE id = ?", (doc_id,))  # cascades to versions/jobs/chunks
            if cur.rowcount == 0:
                return False
            bump(c, "status_seq")
            bump(c, "index_gen")
        for sha in set(shas):
            release_blob_if_unused(self.conn, self.blobs, sha)
        return True


def release_blob_if_unused(conn: sqlite3.Connection, blobs: BlobStore, sha256: str) -> None:
    in_use = conn.execute(f"SELECT 1 FROM versions WHERE sha256 = ? AND status IN {LIVE_STATUSES} LIMIT 1",
                          (sha256,)).fetchone()
    if not in_use:
        blobs.delete(sha256)
