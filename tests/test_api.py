"""Requirement 07: the HTTP API (upload, ask), plus the basic login."""
import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.worker import Worker

from .conftest import SAMPLES

AUTH = ("admin", "test-pass")


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as c:
        yield c


def test_requires_login(client):
    assert client.get("/api/documents").status_code == 401
    assert client.post("/api/ask", json={"question": "x"}).status_code == 401
    assert client.get("/api/health").status_code == 200


def test_cookie_login_flow(client):
    assert client.post("/api/login", json={"username": "admin", "password": "nope"}).status_code == 401
    assert client.post("/api/login", json={"username": "admin", "password": "test-pass"}).status_code == 200
    assert client.get("/api/me").json()["user"] == "admin"
    client.post("/api/logout")
    assert client.get("/api/me").status_code == 401


def test_upload_index_ask_roundtrip(client, settings):
    f = SAMPLES / "incident-response-procedure.md"
    r = client.post("/api/documents", auth=AUTH, files=[("files", (f.name, f.read_bytes(), "text/markdown"))])
    assert r.status_code == 202
    assert r.json()["results"][0]["outcome"] == "created"
    doc_id = r.json()["results"][0]["document"]["id"]
    assert client.get(f"/api/documents/{doc_id}", auth=AUTH).json()["status"] == "queued"

    Worker(settings).run_until_idle()
    assert client.get(f"/api/documents/{doc_id}", auth=AUTH).json()["status"] == "ready"

    r = client.post("/api/ask", auth=AUTH, json={"question": "Who leads a SEV-1 incident?"})
    body = r.json()
    assert r.status_code == 200 and body["supported"]
    assert body["citations"][0]["document_name"] == f.name
    assert "Head of IT Security" in body["citations"][0]["quote"]

    r = client.get("/api/ask", auth=AUTH, params={"q": "What is the dress code?"})
    assert r.json()["supported"] is False

    # Same file again: 200 and nothing queued.
    r = client.post("/api/documents", auth=AUTH, files=[("files", (f.name, f.read_bytes(), "text/markdown"))])
    assert r.status_code == 200 and r.json()["results"][0]["outcome"] == "duplicate"

    assert client.get(f"/api/documents/{doc_id}/file", auth=AUTH).content == f.read_bytes()
    assert client.delete(f"/api/documents/{doc_id}", auth=AUTH).status_code == 200
    assert client.get("/api/documents", auth=AUTH).json()["documents"] == []


def test_multi_file_upload_reports_each_file(client):
    files = [("files", ("a.md", b"# A\n\nAlpha policy text.", "text/markdown")),
             ("files", ("b.exe", b"MZ", "application/octet-stream"))]
    r = client.post("/api/documents", auth=AUTH, files=files)
    outcomes = {x["filename"]: x["outcome"] for x in r.json()["results"]}
    assert outcomes == {"a.md": "created", "b.exe": "rejected"}


def test_single_bad_file_gets_an_error_status(client):
    r = client.post("/api/documents", auth=AUTH, files=[("files", ("x.docx", b"PK..", "application/zip"))])
    assert r.status_code == 415


def test_ask_validation(client):
    assert client.post("/api/ask", auth=AUTH, json={"question": ""}).status_code == 422
    assert client.post("/api/ask", auth=AUTH, json={"question": "x" * 1001}).status_code == 422


def test_ui_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "Policy Q&amp;A" in r.text
    assert client.get("/static/app.js").status_code == 200
