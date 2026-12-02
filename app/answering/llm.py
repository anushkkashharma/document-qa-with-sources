"""Optional LLM answerer (ANSWERER=llm). Off by default; nothing requires it.

Talks to any OpenAI-compatible ``/chat/completions`` endpoint (Ollama, vLLM,
Azure OpenAI behind a compatible gateway, ...). Guard rails, all in code:

* It is only called after the support gate has already decided the question
  is answerable - the model never decides that.
* It may only use the numbered passages it is given, and must return the exact
  sentences it relied on. Each returned quote is checked to exist verbatim in
  that passage; unverifiable quotes are dropped.
* If the call fails, times out, or no quote verifies, we fall back to the
  extractive answer, so the user always gets a verifiable result.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.request
from typing import Any, Callable

from ..config import Settings
from ..text import normalize_ws
from .extractive import Citation, ExtractiveAnswerer, render_quote

log = logging.getLogger("docqa.llm")

SYSTEM_PROMPT = (
    "You answer questions about company policy documents using ONLY the numbered passages provided. "
    "Reply with JSON only: {\"answer\": \"<one to three sentences>\", \"quotes\": [{\"passage\": <number>, "
    "\"text\": \"<exact sentence copied from that passage>\"}]}. Copy quotes character for character. "
    "Do not add facts that are not in the passages."
)

Transport = Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]]


def _http_post(url: str, body: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - URL comes from configuration
        return json.loads(resp.read().decode())


class LlmAnswerer:
    name = "llm"

    def __init__(self, settings: Settings, transport: Transport | None = None):
        self.settings = settings
        self.transport = transport or _http_post
        self.fallback = ExtractiveAnswerer()

    def compose(self, question: str, citations: list[Citation]) -> tuple[str, list[Citation], dict[str, Any]]:
        try:
            raw = self._call(question, citations)
            data = _parse_json(raw)
            answer = normalize_ws(str(data.get("answer", "")))
            verified: list[Citation] = []
            for q in data.get("quotes", []) or []:
                idx = int(q.get("passage", 0)) - 1
                text = normalize_ws(str(q.get("text", "")))
                if not 0 <= idx < len(citations) or citations[idx] in verified:
                    continue
                source = citations[idx]
                shown_forms = (normalize_ws(source.quote), render_quote(source))
                # A real quote: long enough to mean something, and present verbatim.
                long_enough = len(text) >= min(20, len(shown_forms[0]))
                if long_enough and any(text.rstrip(".") in form for form in shown_forms):
                    verified.append(source)
            if not answer or not verified:
                raise ValueError("model returned no verifiable quote")
            # Renumber citations so the [n] markers stay consistent.
            renumbered = [Citation(**{**c.__dict__, "n": i + 1}) for i, c in enumerate(verified)]
            markers = " ".join(f"[{c.n}]" for c in renumbered)
            return f"{answer} {markers}", renumbered, {"llm_model": self.settings.llm_model}
        except Exception as exc:  # noqa: BLE001 - any failure falls back to the extractive answer
            log.warning("LLM answerer fell back to extractive: %s", exc)
            text, cites, _ = self.fallback.compose(question, citations)
            return text, cites, {"llm_fallback": str(exc)[:200]}

    def _call(self, question: str, citations: list[Citation]) -> str:
        passages = "\n".join(f"[{c.n}] ({c.document_name}, {c.location}) {render_quote(c)}" for c in citations)
        body = {
            "model": self.settings.llm_model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"Passages:\n{passages}\n\nQuestion: {question}"},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.settings.llm_api_key:
            headers["Authorization"] = f"Bearer {self.settings.llm_api_key}"
        url = self.settings.llm_base_url.rstrip("/") + "/chat/completions"
        resp = self.transport(url, body, headers, self.settings.llm_timeout_s)
        return resp["choices"][0]["message"]["content"]


def _parse_json(raw: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        raise ValueError("model did not return JSON")
    return json.loads(match.group(0))
