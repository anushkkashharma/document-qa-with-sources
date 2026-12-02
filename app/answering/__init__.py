"""Question answering: query building, support gate, answerers."""
from __future__ import annotations


def make_engine(settings):
    """Build the QA engine from configuration (RETRIEVER / ANSWERER)."""
    from ..retrieval import make_retriever
    from .extractive import ExtractiveAnswerer, QAEngine

    name = (settings.answerer or "extractive").lower()
    if name == "extractive":
        answerer = ExtractiveAnswerer()
    elif name == "llm":
        from .llm import LlmAnswerer
        answerer = LlmAnswerer(settings)
    else:
        raise ValueError(f"Unknown ANSWERER '{name}' (expected 'extractive' or 'llm')")
    return QAEngine(settings, make_retriever(settings.retriever), answerer)
