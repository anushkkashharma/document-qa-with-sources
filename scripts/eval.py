"""Evaluate answer quality on a question set.

    python scripts/eval.py                      # sample docs + eval/questions.json
    python scripts/eval.py --docs my_docs/ --questions my_questions.json
    RETRIEVER=bm25 python scripts/eval.py       # compare retrievers

Indexes the documents into a throw-away database, asks every question and
reports: answered correctly, wrongly refused, wrongly answered (the worst
outcome for this product), plus latency.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def run(docs: Path, questions_file: Path, verbose: bool) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["DATA_DIR"] = tmp
        from app.answering import make_engine
        from app.config import get_settings
        from app.db import connect, init_db
        from app.service import DocumentService
        from app.storage import BlobStore
        from app.worker import Worker

        settings = get_settings()
        init_db(settings.db_path)
        conn = connect(settings.db_path)
        svc = DocumentService(conn, settings, BlobStore(settings.blob_dir, settings.tmp_dir))
        for f in sorted(docs.iterdir()):
            if f.is_file() and f.suffix.lower() in {".pdf", ".md", ".markdown", ".txt"} \
                    and "question" not in f.name:
                svc.upload(f.name, io.BytesIO(f.read_bytes()))
        Worker(settings).run_until_idle()
        engine = make_engine(settings)

        items = json.loads(questions_file.read_text())["questions"]
        tally = {"correct": 0, "wrong_refusal": 0, "wrong_answer": 0, "correct_refusal": 0}
        latencies = []
        for item in items:
            t = time.perf_counter()
            a = engine.ask(conn, item["q"])
            latencies.append((time.perf_counter() - t) * 1000)
            expect_doc = item.get("expect_doc")
            if expect_doc is None:
                outcome = "wrong_answer" if a.supported else "correct_refusal"
            elif not a.supported:
                outcome = "wrong_refusal"
            else:
                top = a.citations[0]
                ok = top.document_name == expect_doc and item.get("expect_text", "").lower() in \
                    " ".join(c.quote for c in a.citations).lower()
                outcome = "correct" if ok else "wrong_answer"
            tally[outcome] += 1
            if verbose or outcome.startswith("wrong"):
                mark = "OK " if not outcome.startswith("wrong") else "XX "
                got = (a.answer or f"(not found) {a.reason}")[:110]
                print(f"{mark}{outcome:15s} {item['q']}\n      -> {got}")
        answerable = sum(1 for i in items if i.get("expect_doc"))
        unanswerable = len(items) - answerable
        summary = {
            "retriever": settings.retriever,
            "questions": len(items),
            "answered_correctly": f"{tally['correct']}/{answerable}",
            "refused_correctly": f"{tally['correct_refusal']}/{unanswerable}",
            "wrong_answers": tally["wrong_answer"],
            "wrong_refusals": tally["wrong_refusal"],
            "latency_ms_p50": round(statistics.median(latencies), 1),
            "latency_ms_max": round(max(latencies), 1),
        }
        conn.close()
        return summary


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--docs", type=Path, default=ROOT / "samples")
    p.add_argument("--questions", type=Path, default=ROOT / "eval" / "questions.json")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    print(json.dumps(run(args.docs, args.questions, args.verbose), indent=2))


if __name__ == "__main__":
    main()
