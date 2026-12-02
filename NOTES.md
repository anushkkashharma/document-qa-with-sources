# Notes

## Approach

I read the brief as being about **trust** more than search: people can't tell
whether the answer they found is current or real. So I focused on three things:

1. Every answer can be checked. Answers are extractive: the answer *is* the
   source sentence. Each one shows its document, version, page or section, and
   line, highlighted in its context.
2. The system refuses when it should. Whether an answer is supported is
   decided by small, readable rules in `app/answering/support.py`, with
   thresholds you can configure.
3. What gets answered is always the current version. Indexing is a durable
   background job, and a new version replaces the old one in a single
   transaction.

I started with the data model and the worker (the parts that are hard to
change later), then retrieval and the gate, then the API and UI, then tests,
an evaluation set and the Azure template.

## Main decisions

- **Python + FastAPI + SQLite (FTS5).** There is no database server to
  install, which matters because the reviewers run this on their own machine
  without accounts. SQLite in WAL mode lets the API read while the worker
  writes. FTS5 gives BM25 ranking with Porter stemming for free.
- **The worker is a separate process, and the job queue is a table.** The job
  row is written in the *same transaction* as the upload, so an accepted
  upload can't be lost. Workers lease jobs and renew the lease while they work.
  An expired lease means another worker takes the job over. A worker that lost
  its lease can't publish (checked inside the publish transaction), so there
  are never duplicate chunks. A queue service would add an install step and
  give nothing extra at this scale.
- **Document identity is the file name (case-insensitive). Content identity
  is the SHA-256.**
  - Same name and same bytes: nothing happens.
  - Same bytes under a different name: reported as a duplicate of the existing
    document.
  - Same name and new bytes: a new version is queued. Any older version still
    waiting is cancelled, and the current version keeps answering until the
    new one is published.
  - A new version that fails to index leaves the previous version active, and
    the UI says so.
- **The support gate uses term coverage, not raw BM25 scores.** BM25 scores
  change with corpus size and can't be compared between questions. The share
  of the question's key terms that a single passage contains (weighted by IDF)
  can. Terms that never appear in the corpus get the maximum weight. That is
  what makes "parental leave" fail cleanly instead of matching "employee
  leaves".
  - Numbers stay attached to their word, so `SEV-2` never matches a row that
    just contains "2 business days".
  - Questions inside documents (FAQ lists) are never treated as evidence.
  - Every quote is checked to exist verbatim in the active version's stored
    text.
- **Framing words count less.** In "What is our *policy* on using personal
  USB drives?", the question is about USB drives. Words like policy,
  procedure, rule and company count at 0.3 weight, "use" at 0.5. "How long",
  "how often" and similar become weak hints, so "14 characters *long*" wins
  for "How long must a password be?". A document that merely says "how long
  records are kept" does not.
- **Small, generic synonym list** (`app/synonyms.txt`): "minimum ↔ least",
  "home ↔ remote" and similar. Synonym matches count at 0.8 weight. It's a
  plain text file, so the team can extend it without a code change. I tried to
  keep it generic rather than tuned to my sample documents.
- **The LLM is optional and kept on a short leash.** It is only called after
  the code has decided the question is answerable. It must return quotes, and
  quotes that don't verify are dropped. Any failure falls back to the
  extractive answer. It's off by default.
- **Units, not just chunks.** Chunks (for retrieval) never cross a page,
  section or table. Inside each chunk I keep the span of every sentence, list
  item and table row, so a citation can point at one sentence or one table row
  with its own line number. A sentence starting with "They…" or "This…" is
  quoted together with the sentence before it, so the quote reads correctly on
  its own.
- **Frontend: plain HTML/JS, no build step.** One less toolchain for the
  reviewer. Live status uses Server-Sent Events, which are simpler than
  WebSockets for one-way updates.

## What I left out, and why

- **The items the brief excludes:** per-document permissions, multi-tenancy,
  accounts beyond one basic login, conversation memory and searching the
  document list.
- **Semantic (embedding) search.** It needs a model, so it can't be the
  default, and keyword search with a strict gate already meets the
  requirements. The cost of leaving it out shows in the eval: "Can I reuse an
  *old* password?" is refused because the policy says "the *last* 12
  passwords". I prefer refusing to guessing.
- **OCR for scanned PDFs.** These are detected and reported as "no extractable
  text" instead of being indexed as empty documents.
- **DOCX/HTML formats, highlighting inside the original PDF, and an answer
  history.** They're nice to have and none of them is in the brief.
- **Building the Docker image and compiling the Bicep in my environment.** My
  sandbox couldn't reach Docker Hub or download the Bicep CLI. The compose file
  validates (`docker compose config`), and the same processes run end to end
  through `run.py`. Both are worth running once on a normal machine before
  submitting.
- **A real multi-replica Azure design.** The Bicep is an honest single-replica
  pilot (SQLite on Azure Files). `infra/README.md` lists what changes to scale
  out.

## With another week

1. **Hybrid retrieval behind the existing interface:** a small local embedding
   model (for example via ONNX, still with no API key), merged with BM25. The
   *same* code-side gate would still decide, using an agreed-terms rule plus a
   calibrated similarity floor. I'd tune it on a larger labelled question set.
2. **A bigger evaluation set** of 150+ questions, including paraphrases,
   negations and near-miss questions, with CI tracking precision and refusal
   rate on each change. False answers matter more than false refusals.
3. **Freshness signals:** read "Effective date" and "Version" from documents,
   and warn when two documents disagree (for example, two policies giving
   different retention periods).
4. **Postgres adapter** (`tsvector` + `SKIP LOCKED` job leasing) so the API and
   the worker can scale independently in Azure.
5. **Better PDF structure:** use font sizes to detect headings, extract tables
   from PDFs, and handle multi-column layouts.
6. **Auth and operations:** Entra ID sign-in, audit log of questions, metrics
   (queue depth, index time, refusal rate) and alerts.

## How I used AI tools

I built this with Claude, an AI coding assistant, working from the brief. Claude
wrote the code, the tests, the extra test documents in `samples/own/`
(fictional, no personal data) and this documentation. I supplied the brief and
the provided sample documents, and directed the work.

I didn't take the AI's word that it worked. Correctness is shown by things you
can run:

- **Crash tests** kill a real worker process with a hard exit (after parsing,
  during parsing, and repeatedly as a poison pill) and check that nothing is
  lost or duplicated.
- **The evaluation sets** found real problems, which were then fixed:
  - The first ranking cited a "Health and Safety" sentence for the remote-days
    question. This led to the sentence-focus tie-breaker.
  - On the provided samples, "How long must a password be?" picked the wrong
    sentence, because "how long" was thrown away even though the answer says
    "14 characters *long*". "How long" is now kept as a weak hint.
  - "What is our policy on using personal USB drives?" was refused because
    framing words like "policy" weighed as much as "USB".
  - "Allowance" matched "approval" through stemming.
- **Every provided sample question** is a test, run with both retrievers.
