"""Text utilities shared by ingestion, retrieval and answering.

Stemming uses the original Porter algorithm, which is the same algorithm as
SQLite FTS5's ``porter`` tokenizer, so terms computed here line up with the
terms stored in the full-text index.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import snowballstemmer

_STEMMER = snowballstemmer.stemmer("porter")
_TOKEN_RE = re.compile(r"[0-9a-z]+")

STOPWORDS = frozenset(
    """
    a about above after again against all also am an and any are aren as at be because been before being below
    between both but by can cannot could couldn did didn do does doesn doing don down during each else ever every
    few for from further get gets got had hadn has hasn have haven having he her here hers herself him himself his
    how i if in into is isn it its itself just let lets me might more mightn must mustn my myself need needs no nor
    not now of off on once only or other our ours ourselves out over own please same shall she should shouldn so
    some such than that the their theirs them themselves then there these they this those through to too under
    until up us very via was wasn we were weren what whats when where whether which while who whom whose why will
    with within without won would wouldn you your yours yourself yourselves s t ll re ve d m
    tell know find anyone someone something thing things way ok okay hi hello thanks thank many much per
    happen happens happened take takes taking go goes going want wants make makes made put give gives say says said
    """.split()
)


def fold(text: str) -> str:
    """Lowercase and strip accents (mirrors FTS5 unicode61 remove_diacritics)."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(fold(text))


@lru_cache(maxsize=50_000)
def stem(token: str) -> str:
    return _STEMMER.stemWord(token)


def content_terms(text: str) -> list[str]:
    """Stemmed, stopword-free terms in order of appearance (duplicates removed)."""
    seen: dict[str, None] = {}
    for tok in tokenize(text):
        if tok in STOPWORDS or (len(tok) == 1 and not tok.isdigit()):
            continue
        seen.setdefault(stem(tok), None)
    return list(seen)


def term_set(text: str) -> set[str]:
    return {stem(t) for t in tokenize(text)}


# --------------------------------------------------------------------------- synonyms
_SYNONYM_FILE = Path(__file__).with_name("synonyms.txt")


@lru_cache(maxsize=1)
def synonym_map() -> dict[str, frozenset[str]]:
    """stem -> other stems in the same group. Groups are generic English, one per line."""
    mapping: dict[str, set[str]] = {}
    if not _SYNONYM_FILE.exists():
        return {}
    for line in _SYNONYM_FILE.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        group = {stem(w) for w in tokenize(line)}
        for s in group:
            mapping.setdefault(s, set()).update(group - {s})
    return {k: frozenset(v) for k, v in mapping.items()}


def expand(term: str) -> frozenset[str]:
    return synonym_map().get(term, frozenset())


@lru_cache(maxsize=1)
def _synonym_words() -> dict[str, frozenset[str]]:
    """stem -> surface words of its synonyms (what we send to the full-text engine)."""
    mapping: dict[str, set[str]] = {}
    if not _SYNONYM_FILE.exists():
        return {}
    for line in _SYNONYM_FILE.read_text(encoding="utf-8").splitlines():
        words = tokenize(line.split("#", 1)[0])
        for w in words:
            mapping.setdefault(stem(w), set()).update(x for x in words if stem(x) != stem(w))
    return {k: frozenset(v) for k, v in mapping.items()}


def synonym_words(term: str) -> frozenset[str]:
    return _synonym_words().get(term, frozenset())


# --------------------------------------------------------------------------- sentences
_ABBREV = {"e.g", "i.e", "etc", "vs", "mr", "mrs", "ms", "dr", "no", "fig", "approx", "incl", "inc", "ltd", "st"}
_BOUNDARY_RE = re.compile(r"[.!?;](?=[\"')\]]*\s+[\"'(\[]?[A-Z0-9])")


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """Character spans of sentences in ``text`` (no trailing whitespace)."""
    spans: list[tuple[int, int]] = []
    start = 0
    for m in _BOUNDARY_RE.finditer(text):
        end = m.end()
        if m.group() == ".":
            word = re.search(r"([A-Za-z.]+)\.$", text[start:end])
            if word and word.group(1).lower().rstrip(".") in _ABBREV:
                continue
        _push(text, start, end, spans)
        start = end
    _push(text, start, len(text), spans)
    return spans


def _push(text: str, start: int, end: int, out: list[tuple[int, int]]) -> None:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    if end > start:
        out.append((start, end))


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()
