from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples" / "own"          # our own test documents
PROVIDED = ROOT / "samples"                  # the sample documents provided with the brief
sys.path.insert(0, str(ROOT))

from app.answering import make_engine  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import connect, init_db  # noqa: E402
from app.service import DocumentService  # noqa: E402
from app.storage import BlobStore  # noqa: E402
from app.worker import Worker  # noqa: E402


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AUTH_PASSWORD", "test-pass")
    monkeypatch.setenv("JOB_LEASE_SECONDS", "30")
    monkeypatch.delenv("DOCQA_FAULT", raising=False)
    s = get_settings()
    init_db(s.db_path)
    return s


@pytest.fixture
def conn(settings):
    c = connect(settings.db_path)
    yield c
    c.close()


@pytest.fixture
def svc(settings, conn):
    return DocumentService(conn, settings, BlobStore(settings.blob_dir, settings.tmp_dir))


@pytest.fixture
def worker(settings):
    return Worker(settings, worker_id="test-worker")


@pytest.fixture
def engine(settings):
    return make_engine(settings)


@pytest.fixture
def upload(svc):
    def _upload(name: str, content: bytes | Path | None = None):
        if content is None:
            content = SAMPLES / name
        data = content.read_bytes() if isinstance(content, Path) else content
        return svc.upload(name, io.BytesIO(data))
    return _upload


@pytest.fixture
def indexed_samples(upload, worker):
    for f in sorted(SAMPLES.iterdir()):
        if f.is_file() and f.suffix in {".pdf", ".md"} and f.name != "sample-questions.md":
            upload(f.name)
    worker.run_until_idle()
