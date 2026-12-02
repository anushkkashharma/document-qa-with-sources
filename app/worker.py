"""Background indexing worker.

Run with ``python -m app.worker``. Any number of workers can run at once.

Durability model
----------------
* Jobs live in the ``jobs`` table, written in the same transaction that
  accepts the upload, so an accepted upload can never be lost.
* A worker *leases* a job for ``JOB_LEASE_SECONDS`` and renews the lease while
  it works. If the worker crashes (or is killed), the lease runs out and the
  next worker picks the job up again. Nothing is half-published, because:
* Parsing happens outside any transaction; the result is published in ONE
  transaction that inserts the new chunks, removes the old version's chunks and
  flips ``documents.active_version_id``. Readers see the old version or the new
  one, never a mix, never neither.
* A job that keeps crashing the worker is given up after ``JOB_MAX_ATTEMPTS``
  and marked failed (poison-pill protection).
"""
from __future__ import annotations

import json
import logging
import os
import signal
import socket
import sqlite3
import time
import uuid
from pathlib import Path

from .config import Settings, get_settings
from .db import bump, connect, init_db, now, write_tx
from .ingest import ParseError, build_chunks, parse_file
from .service import release_blob_if_unused
from .storage import BlobStore

log = logging.getLogger("docqa.worker")


class JobLost(Exception):
    """Our lease was taken over or the job was cancelled by a newer upload."""


class Worker:
    def __init__(self, settings: Settings | None = None, worker_id: str | None = None):
        self.settings = settings or get_settings()
        init_db(self.settings.db_path)
        self.conn = connect(self.settings.db_path)
        self.blobs = BlobStore(self.settings.blob_dir, self.settings.tmp_dir)
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self._stop = False

    # ------------------------------------------------------------------ loop
    def stop(self, *_args) -> None:
        log.info("Stop requested - finishing the current job first")
        self._stop = True

    def run_forever(self) -> None:
        log.info("Worker %s started (db=%s)", self.worker_id, self.settings.db_path)
        while not self._stop:
            try:
                worked = self.run_once()
            except sqlite3.OperationalError as exc:  # e.g. database briefly locked
                log.warning("Database busy: %s", exc)
                worked = False
            if not worked:
                time.sleep(self.settings.worker_poll_s)
        log.info("Worker %s stopped", self.worker_id)

    def run_once(self) -> bool:
        job = self.claim()
        if job is None:
            return False
        self.process(job)
        return True

    def run_until_idle(self, max_jobs: int = 1000) -> int:
        """Process jobs until none are ready (used by tests and scripts)."""
        n = 0
        while n < max_jobs and self.run_once():
            n += 1
        return n

    # ------------------------------------------------------------------ claim
    def claim(self) -> sqlite3.Row | None:
        s = self.settings
        while True:
            with write_tx(self.conn) as c:
                t = now()
                job = c.execute(
                    "SELECT * FROM jobs WHERE (status = 'queued' AND available_at <= ?) "
                    "OR (status = 'running' AND lease_until < ?) ORDER BY id LIMIT 1", (t, t)).fetchone()
                if job is None:
                    return None
                if job["attempts"] >= s.job_max_attempts:
                    # It already had all its chances (probably crashed the worker each time).
                    reason = job["last_error"] or "the worker stopped while indexing this file"
                    self._fail(c, job, f"Gave up after {job['attempts']} attempts: {reason}")
                    continue
                c.execute("UPDATE jobs SET status = 'running', attempts = attempts + 1, lease_until = ?, "
                          "worker_id = ?, updated_at = ? WHERE id = ?", (t + s.job_lease_s, self.worker_id, t, job["id"]))
                c.execute("UPDATE versions SET status = 'processing', progress = 0 WHERE id = ? "
                          "AND status IN ('queued', 'processing')", (job["version_id"],))
                bump(c, "status_seq")
                if job["status"] == "running":
                    log.warning("Reclaimed job %s from %s (lease expired)", job["id"], job["worker_id"])
                return c.execute("SELECT * FROM jobs WHERE id = ?", (job["id"],)).fetchone()

    # ------------------------------------------------------------------ process
    def process(self, job: sqlite3.Row) -> None:
        version = self.conn.execute("SELECT * FROM versions WHERE id = ?", (job["version_id"],)).fetchone()
        if version is None or version["status"] == "superseded":
            self._finish(job, "cancelled")
            return
        log.info("Indexing %s v%s (job %s, attempt %s)", version["filename"], version["version_no"],
                 job["id"], job["attempts"])
        started = time.monotonic()
        try:
            blob = self.blobs.path_for(version["sha256"])
            if not blob.exists():
                raise ParseError("The uploaded file is missing from storage - please upload it again")
            parsed = parse_file(blob, version["filename"], progress=self._progress_fn(job))
            chunks = build_chunks(parsed)
            if not chunks:
                raise ParseError("No text could be extracted from this file")
            _fault_injection("after_parse")
            self.publish_version(job, version, parsed.title, parsed.num_pages, chunks)
            log.info("Indexed %s v%s: %d chunks in %.2fs", version["filename"], version["version_no"],
                     len(chunks), time.monotonic() - started)
        except JobLost as exc:
            log.warning("Abandoning job %s: %s", job["id"], exc)
        except ParseError as exc:
            log.warning("Cannot index %s: %s", version["filename"], exc)
            with write_tx(self.conn) as c:
                if self._still_mine(c, job):
                    self._fail(c, job, str(exc))
        except Exception as exc:  # noqa: BLE001 - unexpected errors are retried
            log.exception("Indexing failed for job %s", job["id"])
            self._retry_or_fail(job, f"{type(exc).__name__}: {exc}")

    def _progress_fn(self, job: sqlite3.Row):
        last = [0.0]

        def report(fraction: float) -> None:
            t = time.monotonic()
            if fraction < 1.0 and t - last[0] < 0.25:
                return
            last[0] = t
            _fault_injection("during_parse")
            with write_tx(self.conn) as c:
                # Heartbeat: extend the lease, and notice if we lost the job.
                cur = c.execute("UPDATE jobs SET lease_until = ?, updated_at = ? WHERE id = ? AND worker_id = ? "
                                "AND status = 'running'", (now() + self.settings.job_lease_s, now(), job["id"],
                                                          self.worker_id))
                if cur.rowcount == 0:
                    raise JobLost("lease lost or job cancelled")
                c.execute("UPDATE versions SET progress = ? WHERE id = ? AND status = 'processing'",
                          (round(min(fraction, 0.99), 3), job["version_id"]))
                bump(c, "status_seq")
        return report

    # ------------------------------------------------------------------ publish
    def publish_version(self, job, version, title, num_pages, chunks) -> None:
        old_version_id = None
        with write_tx(self.conn) as c:
            if not self._still_mine(c, job):
                raise JobLost("lease lost before publishing")
            current = c.execute("SELECT status FROM versions WHERE id = ?", (version["id"],)).fetchone()
            if current is None or current["status"] != "processing":
                c.execute("UPDATE jobs SET status = 'cancelled', lease_until = NULL, updated_at = ? WHERE id = ?",
                          (now(), job["id"]))
                bump(c, "status_seq")
                return
            doc_id = version["document_id"]
            c.execute("DELETE FROM chunks WHERE version_id = ?", (version["id"],))  # idempotent re-run
            c.executemany(
                "INSERT INTO chunks(document_id, version_id, ord, text, context, page, section, line_start, "
                "line_end, units_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(doc_id, version["id"], i, ch.text, ch.context, ch.page, ch.section, ch.line_start, ch.line_end,
                  json.dumps(ch.units)) for i, ch in enumerate(chunks)])
            old_version_id = c.execute("SELECT active_version_id FROM documents WHERE id = ?",
                                       (doc_id,)).fetchone()["active_version_id"]
            if old_version_id and old_version_id != version["id"]:
                c.execute("DELETE FROM chunks WHERE version_id = ?", (old_version_id,))
                c.execute("UPDATE versions SET status = 'superseded' WHERE id = ?", (old_version_id,))
            c.execute("UPDATE documents SET active_version_id = ?, updated_at = ? WHERE id = ?",
                      (version["id"], now(), doc_id))
            c.execute("UPDATE versions SET status = 'ready', progress = 1, error = NULL, title = ?, num_pages = ?, "
                      "num_chunks = ?, indexed_at = ? WHERE id = ?",
                      (title, num_pages, len(chunks), now(), version["id"]))
            c.execute("UPDATE jobs SET status = 'done', lease_until = NULL, last_error = NULL, updated_at = ? "
                      "WHERE id = ?", (now(), job["id"]))
            bump(c, "status_seq")
            bump(c, "index_gen")
            old_sha = None
            if old_version_id and old_version_id != version["id"]:
                old_sha = c.execute("SELECT sha256 FROM versions WHERE id = ?", (old_version_id,)).fetchone()[0]
        if old_sha:
            release_blob_if_unused(self.conn, self.blobs, old_sha)

    # ------------------------------------------------------------------ helpers
    def _still_mine(self, c: sqlite3.Connection, job) -> bool:
        row = c.execute("SELECT status, worker_id FROM jobs WHERE id = ?", (job["id"],)).fetchone()
        return bool(row and row["status"] == "running" and row["worker_id"] == self.worker_id)

    def _fail(self, c: sqlite3.Connection, job, message: str) -> None:
        c.execute("UPDATE jobs SET status = 'failed', last_error = ?, lease_until = NULL, updated_at = ? WHERE id = ?",
                  (message, now(), job["id"]))
        c.execute("UPDATE versions SET status = 'failed', error = ? WHERE id = ? AND status != 'superseded'",
                  (message, job["version_id"]))
        bump(c, "status_seq")

    def _retry_or_fail(self, job, message: str) -> None:
        with write_tx(self.conn) as c:
            if not self._still_mine(c, job):
                return
            attempts = c.execute("SELECT attempts FROM jobs WHERE id = ?", (job["id"],)).fetchone()[0]
            if attempts >= self.settings.job_max_attempts:
                self._fail(c, job, f"Gave up after {attempts} attempts: {message}")
                return
            delay = min(60.0, 2.0 ** attempts)
            c.execute("UPDATE jobs SET status = 'queued', available_at = ?, lease_until = NULL, last_error = ?, "
                      "updated_at = ? WHERE id = ?", (now() + delay, message, now(), job["id"]))
            c.execute("UPDATE versions SET status = 'queued', error = ? WHERE id = ? AND status = 'processing'",
                      (f"Retrying in {delay:.0f}s: {message}", job["version_id"]))
            bump(c, "status_seq")

    def _finish(self, job, status: str) -> None:
        with write_tx(self.conn) as c:
            c.execute("UPDATE jobs SET status = ?, lease_until = NULL, updated_at = ? WHERE id = ?",
                      (status, now(), job["id"]))
            bump(c, "status_seq")


def _fault_injection(point: str) -> None:
    """Test hook: DOCQA_FAULT=crash_after_parse | crash_during_parse | slow:<seconds>."""
    fault = os.getenv("DOCQA_FAULT", "")
    if not fault:
        return
    if fault == f"crash_{point}":
        log.error("DOCQA_FAULT: simulating a hard crash at %s", point)
        os._exit(17)
    if fault.startswith("slow:") and point == "during_parse":
        time.sleep(float(fault.split(":", 1)[1]))


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    worker = Worker()
    signal.signal(signal.SIGTERM, worker.stop)
    signal.signal(signal.SIGINT, worker.stop)
    worker.run_forever()


if __name__ == "__main__":
    main()
