from .base import ChunkHit, Retriever, SearchResult


def make_retriever(name: str) -> Retriever:
    name = (name or "fts5").lower()
    if name == "fts5":
        from .fts5 import Fts5Retriever
        return Fts5Retriever()
    if name == "bm25":
        from .bm25 import Bm25Retriever
        return Bm25Retriever()
    raise ValueError(f"Unknown RETRIEVER '{name}' (expected 'fts5' or 'bm25')")


__all__ = ["ChunkHit", "Retriever", "SearchResult", "make_retriever"]
