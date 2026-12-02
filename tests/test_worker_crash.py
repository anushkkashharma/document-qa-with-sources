"""Requirement 04: a crash of the worker must not lose work.

These tests run the real worker as a separate OS process and kill it hard
(os._exit, no cleanup) at different points, then start a fresh worker.
"""
import os
import subprocess
import sys
import time

from app.worker import Worker

from .conftest import ROOT

NAME = "password-and-mfa-policy.pdf"


def run_worker_process(settings, fault: str, timeout: float = 20) -> int:
    env = {**os.environ, "DATA_DIR": str(settings.data_dir), "DOCQA_FAULT": fault,
           "JOB_LEASE_SECONDS": "1", "WORKER_POLL_SECONDS": "0.05", "LOG_LEVEL": "WARNING"}
    proc = subprocess.Popen([sys.executable, "-m", "app.worker"], cwd=ROOT, env=env)
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise


def job_row(conn):
    return conn.execute("SELECT j.status, j.attempts, v.status AS vstatus FROM jobs j "
                        "JOIN versions v ON v.id = j.version_id").fetchone()


def test_crash_after_parsing_loses_nothing(settings, upload, conn, monkeypatch, engine):
    upload(NAME)
    assert run_worker_process(settings, "crash_after_parse") == 17
    row = job_row(conn)
    assert row["status"] == "running" and row["vstatus"] == "processing"
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0  # nothing half-published

    time.sleep(1.2)  # the dead worker's lease runs out
    monkeypatch.setenv("JOB_LEASE_SECONDS", "1")
    from app.config import get_settings
    Worker(get_settings(), worker_id="fresh").run_until_idle()

    row = job_row(conn)
    assert row["status"] == "done" and row["vstatus"] == "ready" and row["attempts"] == 2
    n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    assert n_chunks == conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] > 0
    assert engine.ask(conn, "What is the minimum password length?").supported


def test_crash_during_parse_is_retried(settings, upload, conn, monkeypatch):
    upload(NAME)
    assert run_worker_process(settings, "crash_during_parse") == 17
    time.sleep(1.2)
    monkeypatch.setenv("JOB_LEASE_SECONDS", "1")
    from app.config import get_settings
    Worker(get_settings(), worker_id="fresh").run_until_idle()
    assert job_row(conn)["vstatus"] == "ready"


def test_file_that_always_crashes_the_worker_is_given_up(settings, upload, conn, monkeypatch):
    """Poison pill: after JOB_MAX_ATTEMPTS crashes the job is failed, not retried forever."""
    upload(NAME)
    for _ in range(3):
        assert run_worker_process(settings, "crash_after_parse") == 17
        time.sleep(1.1)
    monkeypatch.setenv("JOB_LEASE_SECONDS", "1")
    from app.config import get_settings
    Worker(get_settings(), worker_id="fresh").run_until_idle()
    row = job_row(conn)
    assert row["status"] == "failed" and row["vstatus"] == "failed" and row["attempts"] == 3
    err = conn.execute("SELECT error FROM versions").fetchone()[0]
    assert "Gave up after 3 attempts" in err


def test_a_worker_that_lost_its_lease_cannot_publish(settings, upload, conn):
    """If a slow worker's lease is taken over, its late result is discarded (no duplicates)."""
    upload(NAME)
    slow = Worker(settings, worker_id="slow")
    job = slow.claim()
    # Another worker steals the expired lease and finishes the job.
    conn.execute("UPDATE jobs SET lease_until = 0 WHERE id = ?", (job["id"],))
    fast = Worker(settings, worker_id="fast")
    fast.run_until_idle()
    before = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    slow.process(job)  # finishes late
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == before
    assert job_row(conn)["status"] == "done"


def test_accepted_upload_survives_without_any_worker(settings, upload, conn):
    """The job is written in the same transaction as the upload: a worker started later finds it."""
    upload(NAME)
    assert job_row(conn)["status"] == "queued"
    Worker(settings).run_until_idle()
    assert job_row(conn)["vstatus"] == "ready"
