"""Evidence scoring and the support gate.

Everything that decides "is this question answered by the documents?" lives
here, in plain code with tunable thresholds. No model is involved:

1. Every candidate sentence / table row gets a *coverage* score: the share of
   the question's key terms (weighted by rarity, IDF) that it contains.
   Exact word = 1.0, table column header = 0.9, synonym = 0.8,
   only in the section heading/title = 0.5.
2. The question is supported only if the best passage
   * covers at least MIN_COVERAGE of the weighted terms,
   * contains at least MIN_MATCHED_TERMS of them itself (not just in its heading),
   * matches every identifier-with-number exactly ("SEV-2" is not "SEV-4"),
   * and its quote is found verbatim in the stored, current version of the source.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..config import Settings
from ..retrieval.base import ChunkHit, SearchResult
from ..text import STOPWORDS, stem, term_set, tokenize
from .query import QueryTerm

STRENGTH_EXACT, STRENGTH_HEADER, STRENGTH_SYNONYM, STRENGTH_HEADER_SYN = 1.0, 0.9, 0.8, 0.7
STRENGTH_CONTEXT, STRENGTH_CONTEXT_SYN, STRENGTH_SCATTERED_PHRASE = 0.5, 0.4, 0.3
IN_UNIT = 0.7  # strengths at or above this count as "found in the passage itself"
_INTENT_PHRASE = re.compile(r"\bhow (?:long|often|quickly|soon|fast|far)\b")
_PRONOUN_START = ("they ", "this ", "these ", "it ", "those ", "such ", "that ")


@dataclass
class Candidate:
    hit: ChunkHit
    unit_index: int
    start: int
    end: int
    line: int | None
    kind: str
    coverage: float
    rank: float
    matched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    exact_phrases: bool = True

    @property
    def quote(self) -> str:
        return self.hit.text[self.start:self.end]


@dataclass
class Decision:
    supported: bool
    reason: str | None
    best: Candidate | None
    chosen: list[Candidate]


def term_weight(term: QueryTerm, idf: dict[str, float], max_idf: float) -> float:
    w = max((idf.get(s, max_idf) for s in term.stems), default=max_idf)
    return max(w, 0.25) * term.factor


def _table_header(context: str) -> str:
    marker = "[table: "
    i = context.find(marker)
    return context[i + len(marker):-1] if i >= 0 else ""


def score_candidates(terms: list[QueryTerm], result: SearchResult) -> list[Candidate]:
    if not terms or not result.hits:
        return []
    max_idf = max(result.idf.values(), default=1.0)
    weights = {t.key: term_weight(t, result.idf, max_idf) for t in terms}
    total = sum(weights.values())
    top_score = max(h.score for h in result.hits) or 1.0
    out: list[Candidate] = []

    for hit in result.hits:
        header = _table_header(hit.context)
        header_set = term_set(header) if header else set()
        ctx_set = term_set(hit.context.replace(header, "")) if header else term_set(hit.context)
        for idx, (start, end, line, kind) in enumerate(hit.units):
            quote = hit.text[start:end]
            if kind != "row" and quote.rstrip().endswith("?"):
                continue  # a question is never evidence for an answer
            if kind == "sentence" and idx > 0 and quote.lower().startswith(_PRONOUN_START) \
                    and hit.units[idx - 1][3] == "sentence":
                # "They must be changed..." - the subject is in the previous sentence, so the
                # passage we score (and quote) is both sentences together.
                start, line = hit.units[idx - 1][0], hit.units[idx - 1][2] or line
                quote = hit.text[start:end]
            # "how long" in a document is not evidence of a length or duration.
            tokens = [stem(t) for t in tokenize(_INTENT_PHRASE.sub(" ", quote.lower()))]
            unit_set = set(tokens)
            bigrams = set(zip(tokens, tokens[1:]))
            row = kind == "row"
            got = 0.0
            matched, missing, exact_phrases = [], [], True
            for t in terms:
                s = _strength(t, unit_set, bigrams, header_set if row else set(), ctx_set)
                got += weights[t.key] * s
                if s >= IN_UNIT:
                    matched.append(" ".join(t.words))
                elif not t.is_weak:
                    missing.append(" ".join(t.words))
                if t.is_phrase and s < STRENGTH_EXACT:
                    exact_phrases = False
            coverage = got / total if total else 0.0
            # Tie-breakers: a short sentence that is mostly about the question beats a long
            # one that mentions the same words in passing; then retrieval rank.
            content = [t for t in tokenize(quote) if t not in STOPWORDS]
            density = len(matched) / max(len(set(content)), 1)
            rank = coverage + 0.3 * min(density, 1.0) + 0.03 * (hit.score / top_score)
            out.append(Candidate(hit, idx, start, end, line, kind, round(coverage, 4), rank,
                                 matched, missing, exact_phrases))
    out.sort(key=lambda c: c.rank, reverse=True)
    return out


def _strength(t: QueryTerm, unit: set[str], bigrams: set, header: set[str], ctx: set[str]) -> float:
    if t.is_phrase:
        if tuple(t.stems) in bigrams:
            return STRENGTH_EXACT
        if all(s in unit for s in t.stems):
            return STRENGTH_SCATTERED_PHRASE
        if all(s in ctx or s in header for s in t.stems):
            return STRENGTH_CONTEXT
        return 0.0
    s = t.stems[0]
    if s in unit:
        return STRENGTH_EXACT
    if s in header:
        return STRENGTH_HEADER
    if t.synonyms & unit:
        return STRENGTH_SYNONYM
    if t.synonyms & header:
        return STRENGTH_HEADER_SYN
    if s in ctx:
        return STRENGTH_CONTEXT
    if t.synonyms & ctx:
        return STRENGTH_CONTEXT_SYN
    return 0.0


def _passes(c: Candidate, settings: Settings, n_terms: int) -> bool:
    return (c.coverage >= settings.min_coverage
            and len(c.matched) >= min(settings.min_matched_terms, n_terms)
            and c.exact_phrases)


def _strong_count(terms: list[QueryTerm]) -> int:
    return max(1, sum(1 for t in terms if not t.is_weak))


def verify_quote(c: Candidate) -> bool:
    """The quoted text must exist, character for character, in the stored source chunk."""
    q = c.quote
    return bool(q.strip()) and c.hit.text[c.start:c.end] == q and q in c.hit.text


def decide(terms: list[QueryTerm], candidates: list[Candidate], settings: Settings) -> Decision:
    if not terms:
        return Decision(False, "The question has no searchable words.", None, [])
    if not candidates:
        return Decision(False, "No passage in the documents contains the key words of this question.", None, [])
    n = _strong_count(terms)
    best = candidates[0]
    passing = [c for c in candidates if _passes(c, settings, n) and verify_quote(c)]
    if not passing:
        need = min(settings.min_matched_terms, n)
        if not best.exact_phrases:
            phrases = [" ".join(t.words).upper() for t in terms if t.is_phrase]
            reason = f"The documents never mention {', '.join(phrases)} exactly."
        elif best.coverage < settings.min_coverage:
            reason = (f"The closest passage covers only {best.coverage:.0%} of the question's key terms "
                      f"(at least {settings.min_coverage:.0%} is required).")
        elif len(best.matched) < need:
            reason = f"No single passage contains at least {need} of the question's key terms."
        else:
            reason = "The supporting text could not be verified against the source."
        if best.missing:
            reason += " Not found: " + ", ".join(f"'{m}'" for m in best.missing[:4]) + "."
        return Decision(False, reason, best, [])

    top = passing[0]
    chosen = [top]
    floor = max(settings.min_coverage, top.coverage - 0.1)
    for c in passing[1:]:
        if len(chosen) >= settings.max_citations:
            break
        if c.coverage < floor:
            continue
        if any(o.hit.chunk_id == c.hit.chunk_id and o.start < c.end and c.start < o.end for o in chosen):
            continue  # overlaps a passage we already cite
        chosen.append(c)
    return Decision(True, None, top, chosen)
