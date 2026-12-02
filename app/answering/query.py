"""Turn a question into weighted query terms.

A query term is either a single stemmed word or a short phrase of a word plus
a number (e.g. "SEV 2", "version 3") - numbers only mean something next to
the word they qualify, so "SEV-2" must not match a row that merely contains
"2 business days".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..text import STOPWORDS, expand, fold, stem, tokenize

# Interrogative phrases carry intent, not content. "how long" keeps "long" as a
# weak hint (a sentence saying "14 characters long" should win); the rest is dropped.
_QUESTION_PHRASES = re.compile(
    r"\bhow (?:many|much)\b|\bwhat (?:kind|type|sort) of\b|\bis it ok(?:ay)? to\b|"
    r"\b(?:am i|are we) allowed to\b|\bdo i (?:have|need) to\b|\bis there\b|\bare there\b")
_INTENT_WORDS = re.compile(r"\bhow (long|often|quickly|soon|fast|far)\b")

# Words that frame a question rather than say what it is about. They still count,
# but only a little: "what is our policy on USB drives" is about USB drives.
WEAK_FACTOR = 0.3
_WEAK_WORDS = {"policy", "policies", "procedure", "procedures", "rule", "rules", "guideline", "guidelines",
               "company", "companies", "time", "organisation", "organization", "process", "requirement", "requirements"}
_SOFT_WORDS = {"use": 0.5, "using": 0.5, "used": 0.5, "uses": 0.5}


@dataclass(frozen=True)
class QueryTerm:
    stems: tuple[str, ...]           # 1 stem for a word, 2 for a word+number phrase
    words: tuple[str, ...]           # surface words (for the full-text engine)
    synonyms: frozenset[str] = field(default_factory=frozenset)
    factor: float = 1.0              # < 1 for framing / intent words

    @property
    def key(self) -> str:
        return " ".join(self.stems)

    @property
    def is_phrase(self) -> bool:
        return len(self.stems) > 1

    @property
    def is_weak(self) -> bool:
        return self.factor < 1.0


def build_query(question: str) -> list[QueryTerm]:
    text = fold(question)
    intent = [m.group(1) for m in _INTENT_WORDS.finditer(text)]
    text = _INTENT_WORDS.sub(" ", _QUESTION_PHRASES.sub(" ", text))
    tokens = tokenize(text)
    terms: dict[str, QueryTerm] = {}
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in STOPWORDS or (len(tok) == 1 and not tok.isdigit()):
            i += 1
            continue
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if not tok.isdigit() and nxt is not None and nxt.isdigit():
            term = QueryTerm((stem(tok), nxt), (tok, nxt))
            i += 2
        else:
            s = stem(tok)
            factor = WEAK_FACTOR if tok in _WEAK_WORDS else _SOFT_WORDS.get(tok, 1.0)
            term = QueryTerm((s,), (tok,), expand(s), factor)
            i += 1
        terms.setdefault(term.key, term)
    for word in intent:
        s = stem(word)
        terms.setdefault(s, QueryTerm((s,), (word,), expand(s), WEAK_FACTOR))
    return list(terms.values())
