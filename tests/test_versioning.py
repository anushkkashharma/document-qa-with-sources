"""Requirement 04: no duplicates, clean replacement of changed files."""
import io

import pytest

from app.service import UploadRejected

from .conftest import SAMPLES

V1 = SAMPLES / "remote-work-and-vpn-policy.pdf"
V2 = SAMPLES / "updated" / "remote-work-and-vpn-policy.pdf"
NAME = "remote-work-and-vpn-policy.pdf"


def counts(conn):
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    return {
        "documents": q("SELECT COUNT(*) FROM documents"),
        "versions": q("SELECT COUNT(*) FROM versions"),
        "jobs": q("SELECT COUNT(*) FROM jobs"),
        "chunks": q("SELECT COUNT(*) FROM chunks"),
        "fts": q("SELECT COUNT(*) FROM chunks_fts"),
    }


def test_same_file_twice_is_a_noop(upload, worker, conn):
    assert upload(NAME, V1).outcome == "created"
    worker.run_until_idle()
    before = counts(conn)
    r = upload(NAME, V1)
    assert r.outcome == "duplicate"
    assert worker.run_until_idle() == 0
    assert counts(conn) == before


def test_duplicate_detected_even_before_indexing_finishes(upload, conn):
    upload(NAME, V1)
    assert upload(NAME, V1).outcome == "duplicate"
    assert counts(conn)["jobs"] == 1


def test_same_content_under_another_name_is_a_duplicate(upload, conn):
    upload(NAME, V1)
    r = upload("copy-of-remote.pdf", V1)
    assert r.outcome == "duplicate" and "remote-work-and-vpn-policy.pdf" in r.message
    assert counts(conn)["documents"] == 1


def test_file_names_are_case_insensitive(upload, conn):
    upload(NAME, V1)
    assert upload(NAME.upper(), V1).outcome == "duplicate"


def test_changed_file_replaces_old_version_cleanly(upload, worker, conn, engine):
    upload(NAME, V1)
    worker.run_until_idle()
    v1_chunks = counts(conn)["chunks"]
    q = "How many days a week can I work from home?"
    assert "three days" in engine.ask(conn, q).answer

    r = upload(NAME, V2)
    assert r.outcome == "new_version"
    # Until the worker publishes v2, v1 keeps answering - no gap, no mix.
    assert "three days" in engine.ask(conn, q).answer
    worker.run_until_idle()

    answer = engine.ask(conn, q)
    assert "two days" in answer.answer and answer.citations[0].version_no == 2
    c = counts(conn)
    assert c["documents"] == 1 and c["versions"] == 2
    assert c["chunks"] == c["fts"]  # full-text index has no stale rows
    assert conn.execute("SELECT COUNT(*) FROM chunks c JOIN versions v ON v.id = c.version_id "
                        "WHERE v.version_no = 1").fetchone()[0] == 0
    assert c["chunks"] == v1_chunks  # same structure, replaced not appended
    statuses = dict(conn.execute("SELECT version_no, status FROM versions").fetchall())
    assert statuses == {1: "superseded", 2: "ready"}


def test_rapid_reuploads_only_index_the_latest(upload, worker, conn):
    upload(NAME, V1)
    worker.run_until_idle()
    upload(NAME, V2)                       # v2 queued
    upload(NAME, V1)                       # v3 = back to the original text, queued; v2 now obsolete
    worker.run_until_idle()
    rows = dict(conn.execute("SELECT version_no, status FROM versions").fetchall())
    assert rows == {1: "superseded", 2: "superseded", 3: "ready"}
    job_status = [r[0] for r in conn.execute("SELECT status FROM jobs ORDER BY id")]
    assert job_status == ["done", "cancelled", "done"]


def test_broken_new_version_keeps_old_one_searchable(upload, worker, conn, engine, svc):
    upload("notes.md", b"# Notes\n\nThe office opens at 8am on weekdays.\n")
    worker.run_until_idle()
    upload("notes.md", b"\n\n")  # a changed but empty file -> cannot be indexed
    worker.run_until_idle()
    doc = svc.list_documents()[0]
    assert doc["status"] == "failed" and doc["active_version"]["version_no"] == 1
    assert engine.ask(conn, "When does the office open?").supported


def test_rejects_unsupported_and_fake_files(svc):
    with pytest.raises(UploadRejected) as e:
        svc.upload("payload.exe", io.BytesIO(b"MZ..."))
    assert e.value.status_code == 415
    with pytest.raises(UploadRejected):
        svc.upload("fake.pdf", io.BytesIO(b"hello, not a pdf"))
    with pytest.raises(UploadRejected):
        svc.upload("empty.md", io.BytesIO(b""))


def test_path_in_filename_is_stripped(svc):
    r = svc.upload("../../etc/policy.md", io.BytesIO(b"# P\n\nSome text here."))
    assert r.document["name"] == "policy.md"


def test_delete_removes_everything(upload, worker, conn, svc, engine):
    upload(NAME, V1)
    worker.run_until_idle()
    doc_id = svc.list_documents()[0]["id"]
    assert svc.delete_document(doc_id)
    assert counts(conn) == {"documents": 0, "versions": 0, "jobs": 0, "chunks": 0, "fts": 0}
    assert not engine.ask(conn, "How many days a week can I work from home?").supported
    assert not any(p.is_file() for p in svc.blobs.root.rglob("*"))
