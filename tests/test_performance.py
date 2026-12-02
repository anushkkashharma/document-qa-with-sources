"""Requirement 06: answers in under 2 s with 20 documents, and no freezing while indexing."""
import os
import statistics
import subprocess
import sys
import time

from scripts.generate_corpus import generate

from .conftest import ROOT, SAMPLES

QUESTIONS = [
    "What is the minimum password length?", "How long do we keep email?", "Who leads a SEV-1 incident?",
    "How quickly must I report a lost laptop?", "Can I use public Wi-Fi?", "How many days of parental leave?",
    "Who must approve supplier contracts?", "When should change tickets be escalated?",
    "How often are access reviews recorded?", "What is the dress code?",
]


def index_twenty_documents(tmp_path, upload, worker):
    for name in ["password-and-mfa-policy.pdf", "remote-work-and-vpn-policy.pdf", "data-retention-policy.pdf",
                 "device-and-laptop-policy.md", "incident-response-procedure.md"]:
        upload(name)
    for p in generate(tmp_path / "corpus", docs=15, sections=40):
        upload(p.name, p)
    worker.run_until_idle()


def test_answers_under_two_seconds_with_twenty_documents(tmp_path, upload, worker, conn, engine):
    index_twenty_documents(tmp_path, upload, worker)
    assert conn.execute("SELECT COUNT(*) FROM documents WHERE active_version_id IS NOT NULL").fetchone()[0] == 20
    latencies = []
    for _ in range(5):
        for q in QUESTIONS:
            t = time.perf_counter()
            engine.ask(conn, q)
            latencies.append(time.perf_counter() - t)
    p95 = statistics.quantiles(latencies, n=20)[18]
    print(f"\n20 docs: p50={statistics.median(latencies) * 1000:.1f}ms p95={p95 * 1000:.1f}ms "
          f"max={max(latencies) * 1000:.1f}ms")
    assert max(latencies) < 2.0


def test_questions_stay_fast_while_a_big_document_is_indexed(tmp_path, settings, upload, worker, conn, engine):
    index_twenty_documents(tmp_path, upload, worker)
    big = generate(tmp_path / "big", docs=1, sections=2500)[0]  # ~20k sentences
    upload("huge-handbook.md", big)

    env = {**os.environ, "DATA_DIR": str(settings.data_dir), "LOG_LEVEL": "WARNING", "WORKER_POLL_SECONDS": "0.05"}
    proc = subprocess.Popen([sys.executable, "-m", "app.worker"], cwd=ROOT, env=env)
    try:
        latencies, during = [], 0
        deadline = time.time() + 60
        while time.time() < deadline:
            status = conn.execute("SELECT status FROM versions WHERE filename = 'huge-handbook.md'").fetchone()[0]
            if status == "ready":
                break
            t = time.perf_counter()
            a = engine.ask(conn, "What is the minimum password length?")
            latencies.append(time.perf_counter() - t)
            assert a.supported
            during += status == "processing"
            time.sleep(0.05)
        assert status == "ready"
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    print(f"\nasked {len(latencies)} questions while indexing ({during} during processing); "
          f"max={max(latencies) * 1000:.1f}ms")
    assert during > 0, "indexing finished too fast to observe"
    assert max(latencies) < 2.0
