"""Group located units into retrieval chunks.

A chunk never crosses a page, section or table boundary, so every chunk has a
single, precise location. Inside a chunk we keep the span of every unit so the
answerer can quote a single sentence or table row with its own line number.
"""
from __future__ import annotations

from dataclasses import dataclass

from .parsers import ParsedDocument

MAX_CHUNK_CHARS = 900


@dataclass
class ChunkRecord:
    text: str
    context: str
    page: int | None
    section: str | None
    line_start: int | None
    line_end: int | None
    units: list[tuple[int, int, int | None, str]]  # (start, end, line, kind)


def build_chunks(doc: ParsedDocument, max_chars: int = MAX_CHUNK_CHARS) -> list[ChunkRecord]:
    chunks: list[ChunkRecord] = []
    for block in doc.blocks:
        context = doc.title
        if block.section and block.section != doc.title:
            context += " › " + block.section
        if block.table_header:
            context += " [table: " + block.table_header + "]"

        text = ""
        spans: list[tuple[int, int, int | None, str]] = []

        def emit() -> None:
            nonlocal text, spans
            if spans:
                lines = [ln for _, _, ln, _ in spans if ln is not None]
                chunks.append(ChunkRecord(
                    text=text, context=context, page=block.page, section=block.section,
                    line_start=min(lines) if lines else None, line_end=max(lines) if lines else None,
                    units=spans,
                ))
            text, spans = "", []

        for unit in block.units:
            if spans and len(text) + 1 + len(unit.text) > max_chars:
                emit()
            if text:
                text += "\n"
            start = len(text)
            text += unit.text
            spans.append((start, len(text), unit.line, unit.kind))
        emit()
    return chunks
