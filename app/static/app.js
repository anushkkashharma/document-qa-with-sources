// Policy Q&A - vanilla JS front end. No build step.
"use strict";

const $ = (sel) => document.querySelector(sel);

const EXAMPLES = [
  "How long must a password be?",
  "How many days a week can I work from home?",
  "How quickly must a P1 incident get a first response?",
  "What is our policy on using personal USB drives?",
  "What is the company's policy on parental leave?",
];

// ------------------------------------------------------------------ helpers
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

async function api(path, options = {}) {
  const res = await fetch(path, { credentials: "same-origin", ...options });
  if (res.status === 401) {
    showLogin();
    throw new Error("Login required");
  }
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (!res.ok) throw new Error((body && (body.detail?.[0]?.msg || body.detail)) || `HTTP ${res.status}`);
  return body;
}

const fmtTime = (ts) => ts ? new Date(ts * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "";
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

// ------------------------------------------------------------------ auth
function showLogin() {
  $("#app-view").hidden = true;
  $("#login-view").hidden = false;
  stopLive();
  $("#login-form [name=username]").focus();
}

async function boot() {
  try {
    const me = await api("/api/me");
    $("#login-view").hidden = true;
    $("#app-view").hidden = false;
    $("#who").textContent = me.auth_enabled ? me.user : "";
    $("#logout").hidden = !me.auth_enabled;
    startLive();
    $("#question").focus();
  } catch (_) { /* showLogin already called on 401 */ }
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = new FormData(e.target);
  $("#login-error").hidden = true;
  try {
    await api("/api/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: form.get("username"), password: form.get("password") }),
    });
    e.target.reset();
    boot();
  } catch (err) {
    $("#login-error").textContent = err.message;
    $("#login-error").hidden = false;
  }
});

$("#logout").addEventListener("click", async () => {
  await fetch("/api/logout", { method: "POST" });
  showLogin();
});

// ------------------------------------------------------------------ live document status
let source = null;
let pollTimer = null;

function setLive(on, text) {
  $("#live").classList.toggle("on", on);
  $("#live-text").textContent = text;
}

function startLive() {
  stopLive();
  if (!("EventSource" in window)) return startPolling();
  source = new EventSource("/api/events");
  source.addEventListener("documents", (e) => {
    setLive(true, "Live");
    renderDocs(JSON.parse(e.data).documents);
  });
  source.onopen = () => setLive(true, "Live");
  source.onerror = () => {
    setLive(false, "Reconnecting…");
    // EventSource reconnects by itself; also poll so the list never goes stale.
    if (!pollTimer) startPolling();
  };
}

function startPolling() {
  const tick = async () => {
    try {
      renderDocs((await api("/api/documents")).documents);
      if (source && source.readyState === EventSource.OPEN) { clearInterval(pollTimer); pollTimer = null; }
    } catch (_) { /* ignore */ }
  };
  tick();
  pollTimer = setInterval(tick, 2000);
}

function stopLive() {
  if (source) source.close();
  source = null;
  clearInterval(pollTimer);
  pollTimer = null;
}

const STATUS_LABEL = { ready: "Ready", queued: "Queued", processing: "Indexing", failed: "Failed", superseded: "Replaced" };

function renderDocs(docs) {
  const list = $("#doc-list");
  list.replaceChildren(...docs.map(renderDoc));
  $("#doc-empty").hidden = docs.length > 0;
  const ready = docs.filter((d) => d.active_version).length;
  $("#doc-count").textContent = docs.length ? `${ready} of ${docs.length} searchable` : "";
}

function renderDoc(d) {
  const active = d.active_version;
  const pending = d.pending_version;
  const shown = pending || active || d.versions[0];
  let label = STATUS_LABEL[d.status] || d.status;
  if (d.status === "processing" && pending) label += ` ${Math.round((pending.progress || 0) * 100)}%`;

  const sub = [];
  if (active) {
    sub.push(`v${active.version_no}`);
    sub.push(plural(active.num_chunks, "passage"));
    if (active.num_pages) sub.push(plural(active.num_pages, "page"));
    sub.push(`indexed ${fmtTime(active.indexed_at)}`);
  } else if (shown) {
    sub.push(`v${shown.version_no}`, `uploaded ${fmtTime(shown.created_at)}`);
  }

  const notes = [];
  if (pending && active) {
    notes.push(el("div", { class: "doc-note", text: `Version ${pending.version_no} is being indexed - version ${active.version_no} keeps answering until it is ready.` }));
  }
  if (pending && pending.error) notes.push(el("div", { class: "doc-note", text: pending.error }));
  if (d.status === "failed") {
    const tail = active ? ` Version ${active.version_no} still answers questions.` : "";
    notes.push(el("div", { class: "doc-note bad", text: `${d.latest_error || "Indexing failed."}${tail}` }));
  }

  const progress = pending
    ? el("div", { class: `progress ${pending.status === "queued" ? "indeterminate" : ""}` },
        el("i", { style: `width:${Math.max(4, Math.round((pending.progress || 0) * 100))}%` }))
    : null;

  return el("li", { class: "doc" },
    el("div", { class: "doc-top" },
      el("a", { class: "doc-title", href: `/api/documents/${d.id}/file`, target: "_blank", rel: "noopener", text: d.name, title: "Open the current file" }),
      el("span", { class: `badge ${d.status}`, text: label }),
      el("button", {
        class: "btn icon", type: "button", title: `Delete ${d.name}`, "aria-label": `Delete ${d.name}`, text: "✕",
        onclick: () => deleteDoc(d),
      })),
    el("div", { class: "doc-sub", text: sub.join(" · ") }),
    progress,
    notes);
}

async function deleteDoc(d) {
  if (!confirm(`Delete "${d.name}" and all its versions? It will no longer be used to answer questions.`)) return;
  try { await api(`/api/documents/${d.id}`, { method: "DELETE" }); } catch (err) { logUpload(d.name, "rejected", err.message); }
}

// ------------------------------------------------------------------ upload
const dz = $("#dropzone");
const fileInput = $("#file-input");
dz.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileInput.click(); } });
fileInput.addEventListener("change", () => { uploadFiles([...fileInput.files]); fileInput.value = ""; });
["dragenter", "dragover"].forEach((t) => dz.addEventListener(t, (e) => { e.preventDefault(); dz.classList.add("over"); }));
["dragleave", "drop"].forEach((t) => dz.addEventListener(t, (e) => { e.preventDefault(); dz.classList.remove("over"); }));
dz.addEventListener("drop", (e) => uploadFiles([...e.dataTransfer.files]));

function logUpload(name, outcome, message) {
  const item = el("li", { class: outcome }, el("strong", { text: name }), " - ", message);
  $("#upload-log").prepend(item);
  setTimeout(() => item.remove(), 9000);
}

async function uploadFiles(files) {
  // One request per file, in parallel: a big PDF never holds up the others.
  await Promise.all(files.map(async (file) => {
    const form = new FormData();
    form.append("files", file);
    try {
      const body = await api("/api/documents", { method: "POST", body: form });
      for (const r of body.results) logUpload(r.filename, r.outcome, r.message);
    } catch (err) {
      logUpload(file.name, "rejected", err.message);
    }
  }));
}

// ------------------------------------------------------------------ ask
$("#examples").append(...EXAMPLES.map((q) => el("button", {
  class: "chip", type: "button", text: q,
  onclick: () => { $("#question").value = q; ask(q); },
})));

let askController = null;
$("#ask-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#question").value.trim();
  if (q) ask(q);
});

async function ask(question) {
  if (askController) askController.abort();
  askController = new AbortController();
  const btn = $("#ask-btn");
  btn.disabled = true;
  $("#result").replaceChildren(el("div", { class: "placeholder" }, el("span", { class: "spinner" }), " Searching the documents…"));
  const started = performance.now();
  try {
    const res = await api("/api/ask", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }), signal: askController.signal,
    });
    renderAnswer(res, performance.now() - started);
  } catch (err) {
    if (err.name === "AbortError") return;
    $("#result").replaceChildren(el("div", { class: "answer-card none" },
      el("div", { class: "answer-label", text: "Something went wrong" }), el("p", { class: "answer-text", text: err.message })));
  } finally {
    btn.disabled = false;
  }
}

function withCitationLinks(text) {
  // Turn "[2]" markers into links that jump to the source card.
  const frag = document.createDocumentFragment();
  let last = 0;
  for (const m of text.matchAll(/\[(\d+)\]/g)) {
    frag.append(text.slice(last, m.index));
    const n = m[1];
    frag.append(el("a", {
      class: "cite", href: `#source-${n}`, text: n, title: `Source ${n}`,
      onclick: (e) => {
        e.preventDefault();
        const card = document.getElementById(`source-${n}`);
        card?.scrollIntoView({ behavior: "smooth", block: "center" });
        card?.classList.add("flash");
        setTimeout(() => card?.classList.remove("flash"), 1200);
      },
    }));
    last = m.index + m[0].length;
  }
  frag.append(text.slice(last));
  return frag;
}

function renderSource(c, { closest = false } = {}) {
  const node = $("#tpl-source").content.firstElementChild.cloneNode(true);
  node.id = closest ? "" : `source-${c.n}`;
  if (closest) node.classList.add("closest");
  node.querySelector(".num").textContent = c.n;
  const link = node.querySelector(".doc-name");
  link.textContent = c.title && c.title !== c.document_name ? `${c.title} (${c.document_name})` : c.document_name;
  link.href = `/api/documents/${c.document_id}/file${c.page ? `#page=${c.page}` : ""}`;
  node.querySelector(".loc").textContent = c.location;
  const ver = node.querySelector(".ver");
  ver.textContent = `v${c.version_no} · current`;
  ver.title = `Indexed ${fmtTime(c.indexed_at)}. Only the latest version of each document is searched.`;

  const box = node.querySelector(".quote-box");
  if (c.kind === "row" && c.table_header) {
    const heads = c.table_header.split("|").map((s) => s.trim());
    const cells = c.quote.split("|").map((s) => s.trim());
    box.append(el("table", {},
      el("thead", {}, el("tr", {}, heads.map((h) => el("th", { text: h })))),
      el("tbody", {}, el("tr", { class: "hit" }, cells.map((v) => el("td", { text: v }))))));
  } else {
    const flat = (s) => (s || "").replace(/\s*\n\s*/g, " ");
    if (c.context_before) box.append(el("span", { class: "ctx", text: flat(c.context_before) + " " }));
    box.append(el("mark", { text: flat(c.quote) }));
    if (c.context_after) box.append(el("span", { class: "ctx", text: " " + flat(c.context_after) }));
  }
  return node;
}

function renderAnswer(res, clientMs) {
  const d = res.diagnostics || {};
  const out = [];
  const timing = `${Math.round(d.timings_ms?.total ?? 0)} ms on the server · ${Math.round(clientMs)} ms end to end`;

  if (res.supported) {
    out.push(el("div", { class: "answer-card ok" },
      el("div", { class: "answer-label", text: "Answer from your documents" }),
      el("p", { class: "answer-text" }, withCitationLinks(res.answer)),
      el("div", { class: "answer-foot" },
        el("span", { text: `Backed by ${plural(res.citations.length, "passage")}` }),
        el("span", { text: `${Math.round((d.best_coverage || 0) * 100)}% of key terms matched` }),
        d.llm_fallback ? el("span", { text: "Model unavailable - showing the extractive answer" }) : null)));
    out.push(el("div", { class: "sources-title", text: "Sources" }));
    out.push(...res.citations.map((c) => renderSource(c)));
  } else {
    out.push(el("div", { class: "answer-card none" },
      el("div", { class: "answer-label", text: "Not found in the documents" }),
      el("p", { class: "answer-text", text: "The documents don't contain a clear answer to this, so I won't guess." }),
      el("div", { class: "answer-foot" }, el("span", { text: res.reason || "" }))));
    if (res.closest?.length) {
      out.push(el("details", { class: "closest-wrap" },
        el("summary", { text: `Show the closest passages (${res.closest.length}) - these do not answer the question` }),
        res.closest.map((c) => renderSource(c, { closest: true }))));
    }
  }
  out.push(el("div", { class: "diag" },
    `${timing} · `, el("code", { text: d.retriever || "" }), " + ", el("code", { text: d.answerer || "" }),
    d.query_terms?.length ? ` · searched for: ${d.query_terms.join(", ")}` : ""));
  $("#result").replaceChildren(...out);
}

boot();
