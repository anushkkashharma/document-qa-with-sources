# Document Q&A with Sources

Ask questions about your team's policies and procedures. Every answer comes
with the exact passages it was taken from, each with its document, version
and location. When the documents don't answer a question, the app says so
instead of guessing.

![Answer with highlighted source passage](docs/answer.png)

- **No AI model, API key or internet needed.** It uses keyword search
  (SQLite FTS5 / BM25) and gives extractive answers, quoted word for word from
  your documents. An LLM can be switched on in configuration, but nothing
  needs one.
- **Code decides whether an answer is supported, not a model.** A passage
  must contain most of the question's key terms (weighted by how rare they
  are). Identifiers such as `SEV-2` must match exactly, and every quote is
  checked to exist verbatim in the current version of the source.
- **Indexing runs in a separate worker process with a durable, leased job
  queue.** Re-uploading the same file is a no-op. Uploading a changed file
  replaces the old version atomically: the old version keeps answering until
  the new one is ready. A worker crash loses nothing (tested by killing a real
  worker process).

## Start it: one command

**With Docker** (recommended):

```bash
docker compose up --build
```

**Without Docker** (Python 3.10+):

```bash
./run.sh --samples          # creates .venv on first run, then starts API + worker
```

On Windows: `py -m venv .venv`, then `.venv\Scripts\pip install -r requirements.txt`,
then `.venv\Scripts\python run.py --samples`.

Then open **http://localhost:8000** and sign in with **admin / admin**
(change it in `.env`; see `.env.example`). The five sample documents provided
with the brief (`samples/`) are loaded on first start, so you can ask straight
away. Try *"How quickly must a P1 incident get a first response?"* or *"What is
the company's policy on parental leave?"* (the second is not in the documents).

To see version replacement, upload `samples/updated/remote-work-and-vpn-policy.pdf`.
It is a changed copy of the provided remote-work policy, made for this demo:
remote days go from 3 to 2, and lost devices must be reported within 1 hour
instead of 2. Ask *"How many days a week can I work from home?"* before and
after.

## What I built

| # | Requirement | Where / how |
|---|---|---|
| 01 | Upload page with live indexing status | Drag-and-drop panel; status, progress and version notes are pushed by Server-Sent Events (`/api/events`), with polling as a fallback. |
| 02 | Answer + exact passages with document and location | Each source card shows the document title and file, version, and location (PDF page and section, or Markdown section and line number). The quoted sentence is highlighted in its context. Table rows are shown as a table with their header. |
| 03 | Say so when unsupported, decided in code | `app/answering/support.py`: IDF-weighted term coverage ≥ `MIN_COVERAGE`, at least `MIN_MATCHED_TERMS` in the passage itself, exact match for word+number identifiers, and a verbatim quote check. The UI shows "Not found in the documents" with the reason. It can also show the closest passages, labelled as not an answer. |
| 04 | Background worker, no duplicates, clean replace, crash-safe | `app/worker.py` + `app/service.py`. Content-addressed storage (SHA-256) and a name-based document identity. Jobs are written in the same transaction as the upload, leased with a heartbeat, and reclaimed when the lease expires. A new version is published in one transaction. A file that keeps crashing the worker is given up after `JOB_MAX_ATTEMPTS` tries (poison-pill protection). |
| 05 | Swappable retrieval/answering, runs with no model | `RETRIEVER=fts5\|bm25`, `ANSWERER=extractive\|llm`. Interfaces are in `app/retrieval/base.py` and `app/answering/extractive.py`. The optional LLM answerer only rephrases after the gate has passed. Its quotes are verified, and it falls back to the extractive answer on any problem. |
| 06 | < 2 s with 20 docs; UI never freezes | p95 ≈ 3 ms with 20 documents (`tests/test_performance.py`). Indexing runs in another process, so questions asked while a 20,000-sentence document is indexing stay at a few ms. All handlers that do I/O run off the event loop. |
| 07 | Simple API | `POST /api/documents`, `GET /api/documents`, `GET/DELETE /api/documents/{id}`, `GET /api/documents/{id}/file`, `POST /api/ask` (also `GET /api/ask?q=`). OpenAPI docs are at **/docs**. |
| 08 | One command | `docker compose up --build` or `./run.sh` |
| 09 | Azure IaC + explanation | `infra/main.bicep` and `infra/README.md` (Container Apps, Azure Files, Key Vault, ACR with managed identity, Log Analytics). |

## API in 30 seconds

```bash
# upload (several files at once is fine); 202 = queued, 200 = duplicate
curl -u admin:admin -F files=@samples/data-retention-policy.pdf http://localhost:8000/api/documents

# status
curl -u admin:admin http://localhost:8000/api/documents

# ask
curl -u admin:admin -H 'Content-Type: application/json' \
     -d '{"question":"How long do we keep email?"}' http://localhost:8000/api/ask
```

An answer looks like this (shortened):

```json
{
  "supported": true,
  "answer": "Email is kept for three years and then deleted automatically, unless it is subject to a legal hold. [1]",
  "citations": [{
    "n": 1, "document_name": "data-retention-policy.pdf", "version_no": 1,
    "page": 1, "section": "2. Retention Periods", "location": "Page 1 · 2. Retention Periods",
    "quote": "Email is kept for three years and then deleted automatically, unless it is subject to a legal hold."
  }],
  "diagnostics": {"best_coverage": 0.86, "min_coverage": 0.6, "timings_ms": {"total": 2.1}}
}
```

When the documents don't answer: `"supported": false`, `"answer": null`, and a
`"reason"` such as *"The closest passage covers only 49% of the question's key
terms (at least 60% is required). Not found: 'parental'."*

## How it works

```
 browser ──HTTP──► API (FastAPI) ──────────────┐         ┌──────────── worker process(es) ─────────────┐
   ▲  upload        │ store file by SHA-256    │         │ claim job (lease) → parse PDF/MD → chunks  │
   │                │ + version + job in ONE ──┼──► SQLite (WAL) ◄── publish: insert new chunks,       │
   │  SSE status ◄──┤   transaction            │   documents / versions / jobs │  drop old ones, flip   │
   │                │                          │   chunks + FTS5 index        │  active_version (1 tx) │
   │  ask ─────────►│ retrieve (FTS5/BM25) → score sentences → support gate → extractive answer          │
   └────────────────┴──────────────────────────┘         └─────────────────────────────────────────────┘
```

- **Parsing** (`app/ingest/`) produces *units*: sentences, list items and
  table rows. Each knows its page, section heading and line. Chunks never cross
  a page, section or table, so every quote has one precise location. Running
  headers and footers in PDFs are removed. Markdown tables keep their header,
  so a row like `SEV-2 High | … | 1 hour` can answer "response time for SEV-2".
- **Retrieval** returns candidate chunks plus term rarity (IDF). **Scoring**
  rates every unit by how much of the question it covers: exact word, column
  header, synonym (`synonyms.txt`, editable) or section heading. Ties are
  broken by how focused the sentence is.
- **Only the active version is searchable.** `documents.active_version_id` is
  switched in the same transaction that inserts the new chunks and deletes the
  old ones, so a reader sees either the old version or the new one, never a mix.

## Configuration

All settings are environment variables (see `.env.example`). The most useful:

| Variable | Default | Meaning |
|---|---|---|
| `AUTH_USERNAME` / `AUTH_PASSWORD` | admin / admin | The single basic-login account (`AUTH_ENABLED=false` turns login off) |
| `RETRIEVER` | `fts5` | `fts5` (SQLite full-text) or `bm25` (pure Python, in memory) |
| `ANSWERER` | `extractive` | `extractive` or `llm` (OpenAI-compatible endpoint via `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`) |
| `MIN_COVERAGE` | `0.6` | Share of weighted key terms a passage must contain |
| `MIN_MATCHED_TERMS` | `2` | Key terms that must be in the quoted passage itself |
| `JOB_LEASE_SECONDS` / `JOB_MAX_ATTEMPTS` | 30 / 3 | Crash recovery timing and poison-pill limit |
| `DATA_DIR` | `./data` | Database and uploaded files |
| `SQLITE_JOURNAL_MODE` | `WAL` | Use `DELETE` on network file shares (Azure Files) |

## Tests and evaluation

```bash
pip install -r requirements-dev.txt
pytest                      # 143 tests, ~15 s
python scripts/eval.py -v   # answer quality: provided samples + eval/questions.json
python scripts/eval.py --docs samples/own --questions eval/own-questions.json
python scripts/eval.py --docs your_docs/ --questions your_questions.json
```

The tests cover: parsing locations, duplicates and clean replacement, hard
worker crashes in a real subprocess (after parsing, during parsing, poison
pill, lost lease), refusal of unanswerable questions with both retrievers,
LLM guard rails with a fake model, the HTTP API and login, every provided
sample question with both retrievers, and latency with 20 documents while a
large document is indexing.

Current results (both retrievers give the same results):

| Question set | Answered from the right passage | Correctly refused | Wrong answers |
|---|---|---|---|
| **Provided samples** (`samples/`): the 8 questions from `sample-questions.md` + 31 of our own (`eval/questions.json`) | **28/28** | **11/11** | **0** |
| **Our own extra documents** (`samples/own/`, `eval/own-questions.json`) | 32/33 | 10/10 | 0 |

Median latency is under 2 ms. The one miss is *"Can I reuse an old
password?"*: the source says *"The last 12 passwords cannot be reused"*, and
keyword search doesn't know that "old" means "last". I'd rather refuse than
guess. The optional semantic layer described in NOTES.md would close gaps like
this.

## Project layout

```
app/
  api.py            HTTP API, SSE status stream, serves the UI
  worker.py         background indexing worker (leases, heartbeats, atomic publish)
  service.py        upload rules: duplicates, versions, delete
  db.py storage.py  SQLite schema/transactions; content-addressed file store
  ingest/           PDF / Markdown / text parsing and chunking
  retrieval/        Retriever interface: fts5.py, bm25.py
  answering/        query terms, support gate, extractive + optional LLM answerer
  static/           the single-page UI (no build step)
  synonyms.txt      editable query-expansion groups
infra/              Azure Bicep + rationale
samples/            the sample documents provided with the brief (loaded on first start)
  updated/          a changed copy of the remote-work policy, for the re-upload demo
  own/              our own extra test documents (fictional, no PII)
eval/               evaluation questions
scripts/            eval, synthetic corpus generator, sample generator
tests/
```

See **[NOTES.md](NOTES.md)** for approach, decisions, what I left out and
what I would do next.
