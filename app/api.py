"""HTTP API and web UI.

Run with ``uvicorn app.api:create_app --factory``. Interactive API docs at /docs.

Request handlers that touch the database or the disk are plain ``def``
functions, so FastAPI runs them in a thread pool and the event loop (and with
it the live status stream) never blocks. Indexing itself runs in a separate
worker process, so a large upload can never freeze question answering.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import time
from pathlib import Path
from typing import Iterator

from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .answering import make_engine
from .auth import COOKIE_NAME, check_password, current_user, issue_token
from .config import Settings, get_settings
from .db import connect, init_db, read_meta
from .service import DocumentService, UploadRejected
from .storage import BlobStore, UploadTooLarge

log = logging.getLogger("docqa.api")
STATIC_DIR = Path(__file__).with_name("static")


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000, examples=["What is the minimum password length?"])


class LoginRequest(BaseModel):
    username: str
    password: str


SAMPLES_DIR = Path(__file__).resolve().parents[1] / "samples"


def _seed_samples(settings: Settings, blobs: BlobStore) -> None:
    """First start only: queue the bundled sample policies so there is something to ask about."""
    conn = connect(settings.db_path)
    try:
        if conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] or not SAMPLES_DIR.is_dir():
            return
        service = DocumentService(conn, settings, blobs)
        for f in sorted(SAMPLES_DIR.iterdir()):
            if f.is_file() and f.suffix in (".pdf", ".md") and "question" not in f.name:
                with open(f, "rb") as fh:
                    service.upload(f.name, fh)
        log.info("Queued the sample documents for indexing")
    finally:
        conn.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    """App factory: ``uvicorn app.api:create_app --factory``."""
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = settings or get_settings()
    init_db(settings.db_path)
    app = FastAPI(
        title="Document Q&A with Sources",
        version="1.0.0",
        description="Upload policy documents, ask questions, get answers with the exact passages they came from.",
    )
    app.state.settings = settings
    app.state.blobs = BlobStore(settings.blob_dir, settings.tmp_dir)
    app.state.engine = make_engine(settings)
    if settings.seed_samples:
        _seed_samples(settings, app.state.blobs)

    def get_conn() -> Iterator[sqlite3.Connection]:
        conn = connect(settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    def get_service(conn: sqlite3.Connection = Depends(get_conn)) -> DocumentService:
        return DocumentService(conn, settings, app.state.blobs)

    # ------------------------------------------------------------------ auth
    @app.post("/api/login", tags=["auth"])
    def login(body: LoginRequest, response: Response):
        if not settings.auth_enabled:
            return {"user": "anonymous"}
        if not check_password(settings, body.username, body.password):
            time.sleep(0.5)  # slow down guessing
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong username or password")
        response.set_cookie(COOKIE_NAME, issue_token(settings, body.username), httponly=True, samesite="strict",
                            max_age=settings.session_hours * 3600,
                            secure=os.getenv("COOKIE_SECURE", "false").lower() == "true")
        return {"user": body.username}

    @app.post("/api/logout", tags=["auth"])
    def logout(response: Response):
        response.delete_cookie(COOKIE_NAME)
        return {"ok": True}

    @app.get("/api/me", tags=["auth"])
    def me(user: str = Depends(current_user)):
        return {"user": user, "auth_enabled": settings.auth_enabled}

    # ------------------------------------------------------------------ health
    @app.get("/api/health", tags=["system"])
    def health(conn: sqlite3.Connection = Depends(get_conn)):
        row = conn.execute("SELECT (SELECT COUNT(*) FROM documents) AS docs, "
                           "(SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')) AS pending").fetchone()
        return {"status": "ok", "documents": row["docs"], "pending_jobs": row["pending"],
                "retriever": app.state.engine.retriever.name, "answerer": app.state.engine.answerer.name}

    # ------------------------------------------------------------------ documents
    @app.post("/api/documents", tags=["documents"], status_code=status.HTTP_202_ACCEPTED,
              summary="Upload one or more PDF / Markdown / text files")
    def upload(files: list[UploadFile] = File(...), service: DocumentService = Depends(get_service),
               _user: str = Depends(current_user)):
        results = []
        for f in files:
            try:
                r = service.upload(f.filename or "", f.file)
                results.append({"filename": f.filename, "outcome": r.outcome, "message": r.message,
                                "document": r.document})
            except UploadTooLarge as exc:
                results.append({"filename": f.filename, "outcome": "rejected", "message": str(exc),
                                "status_code": 413})
            except UploadRejected as exc:
                results.append({"filename": f.filename, "outcome": "rejected", "message": str(exc),
                                "status_code": exc.status_code})
        if len(results) == 1 and results[0]["outcome"] == "rejected":
            raise HTTPException(results[0]["status_code"], results[0]["message"])
        code = 202 if any(r["outcome"] in ("created", "new_version") for r in results) else 200
        return JSONResponse({"results": results}, status_code=code)

    @app.get("/api/documents", tags=["documents"])
    def list_documents(service: DocumentService = Depends(get_service), _user: str = Depends(current_user)):
        return {"documents": service.list_documents()}

    @app.get("/api/documents/{doc_id}", tags=["documents"])
    def get_document(doc_id: int, service: DocumentService = Depends(get_service),
                     _user: str = Depends(current_user)):
        doc = service.get_document(doc_id)
        if doc is None:
            raise HTTPException(404, "Document not found")
        return doc

    @app.get("/api/documents/{doc_id}/file", tags=["documents"], summary="Download the current original file")
    def get_file(doc_id: int, service: DocumentService = Depends(get_service), _user: str = Depends(current_user)):
        found = service.original_file(doc_id)
        if found is None:
            raise HTTPException(404, "File not found")
        path, filename, media_type = found
        mime = {"pdf": "application/pdf", "markdown": "text/markdown; charset=utf-8"}.get(media_type,
                                                                                          "text/plain; charset=utf-8")
        return FileResponse(path, media_type=mime, filename=filename, content_disposition_type="inline")

    @app.delete("/api/documents/{doc_id}", tags=["documents"])
    def delete_document(doc_id: int, service: DocumentService = Depends(get_service),
                        _user: str = Depends(current_user)):
        if not service.delete_document(doc_id):
            raise HTTPException(404, "Document not found")
        return {"deleted": doc_id}

    # ------------------------------------------------------------------ ask
    @app.post("/api/ask", tags=["questions"], summary="Ask a question; get an answer with its source passages")
    def ask(body: AskRequest, conn: sqlite3.Connection = Depends(get_conn), _user: str = Depends(current_user)):
        if not body.question.strip():
            raise HTTPException(422, "Question is empty")
        return app.state.engine.ask(conn, body.question).to_dict()

    @app.get("/api/ask", tags=["questions"], summary="Same as POST, for quick testing: /api/ask?q=...")
    def ask_get(q: str, conn: sqlite3.Connection = Depends(get_conn), _user: str = Depends(current_user)):
        return ask(AskRequest(question=q), conn, _user)

    # ------------------------------------------------------------------ live status
    @app.get("/api/events", tags=["documents"], summary="Server-sent events: document list whenever it changes")
    async def events(request: Request, _user: str = Depends(current_user)):
        def snapshot(last_seq: int) -> tuple[int, str | None]:
            conn = connect(settings.db_path)
            try:
                seq = read_meta(conn, "status_seq")
                if seq == last_seq:
                    return seq, None
                docs = DocumentService(conn, settings, app.state.blobs).list_documents()
                return seq, json.dumps({"seq": seq, "documents": docs})
            finally:
                conn.close()

        async def stream():
            last_seq, last_beat = -1, time.monotonic()
            yield "retry: 2000\n\n"
            while not await request.is_disconnected():
                last_seq, payload = await asyncio.to_thread(snapshot, last_seq)
                if payload:
                    yield f"event: documents\ndata: {payload}\n\n"
                elif time.monotonic() - last_beat > 15:
                    yield ": keep-alive\n\n"
                    last_beat = time.monotonic()
                await asyncio.sleep(0.4)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------ UI
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    return app

