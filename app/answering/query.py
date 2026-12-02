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

# Interrogative phrases carry intent, not content ("how long" -> a duration).
_QUESTION_PHRASES = re.compile(
    r"\b(how (?:long|many|much|often|quickly|soon|fast|far)|what (?:kind|type|sort) of|is it ok(?:ay)? to|"
    r"am i allowed to|are we allowed to|do i (?:have|need) to|is there|are there)\b")


@dataclass(frozen=True)
class QueryTerm:
    stems: tuple[str, ...]           # 1 stem for a word, 2 for a word+number phrase
    words: tuple[str, ...]           # surface words (for the full-text engine)
    synonyms: frozenset[str] = field(default_factory=frozenset)

    @property
    def key(self) -> str:
        return " ".join(self.stems)

    @property
    def is_phrase(self) -> bool:
        return len(self.stems) > 1


def build_query(question: str) -> list[QueryTerm]:
    text = _QUESTION_PHRASES.sub(" ", fold(question))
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
            term = QueryTerm((s,), (tok,), expand(s))
            i += 1
        terms.setdefault(term.key, term)
    return list(terms.values())
