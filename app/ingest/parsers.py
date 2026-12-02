"""Turn PDF / Markdown / plain-text files into located text units.

A *unit* is the smallest thing we can quote: a sentence, a list item or a
table row. Every unit remembers where it came from (page for PDFs, section
heading and line number for Markdown/text) so an answer can point at it.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from ..text import normalize_ws, sentence_spans

SUPPORTED_EXTENSIONS = {".pdf": "pdf", ".md": "markdown", ".markdown": "markdown", ".txt": "text"}


class ParseError(Exception):
    """The file could not be read as the type it claims to be. Not retryable."""


@dataclass
class Unit:
    text: str
    kind: str = "sentence"  # sentence | item | row | code
    line: int | None = None


@dataclass
class Block:
    """Consecutive units that share a location (page + section, or table)."""

    section: str | None
    page: int | None = None
    table_header: str | None = None
    units: list[Unit] = field(default_factory=list)


@dataclass
class ParsedDocument:
    title: str
    media_type: str
    blocks: list[Block]
    num_pages: int | None = None


ProgressFn = Callable[[float], None]


def media_type_for(filename: str) -> str | None:
    return SUPPORTED_EXTENSIONS.get(Path(filename).suffix.lower())


def parse_file(path: Path, filename: str, progress: ProgressFn | None = None) -> ParsedDocument:
    media_type = media_type_for(filename)
    if media_type == "pdf":
        return parse_pdf(path, filename, progress)
    if media_type in ("markdown", "text"):
        try:
            raw = path.read_bytes().decode("utf-8-sig")
        except UnicodeDecodeError:
            raw = path.read_bytes().decode("latin-1")
        doc = parse_markdown(raw, filename) if media_type == "markdown" else parse_text(raw, filename)
        if progress:
            progress(1.0)
        return doc
    raise ParseError(f"Unsupported file type: {filename}")


def _title_from_filename(filename: str) -> str:
    stem = Path(filename).stem
    return re.sub(r"[-_]+", " ", stem).strip().title() or filename


# =========================================================================== PDF
_BULLET_RE = re.compile(r"^\s*(?:[•▪●◦‣⁃∙*\-–]|\(?\d{1,2}[.)]|\(?[a-z][.)])\s+")
_PAGE_NO_RE = re.compile(r"^(?:page\s*)?\d+(?:\s*(?:of|/)\s*\d+)?$", re.I)


def parse_pdf(path: Path, filename: str, progress: ProgressFn | None = None) -> ParsedDocument:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception as exc:  # noqa: BLE001
                raise ParseError("PDF is password protected") from exc
        page_texts: list[str] = []
        total = len(reader.pages)
        for i, page in enumerate(reader.pages):
            page_texts.append(page.extract_text() or "")
            if progress:
                progress((i + 1) / max(total, 1) * 0.8)
    except ParseError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError) as exc:
        raise ParseError(f"Could not read PDF: {exc}") from exc

    page_lines = [[ln.strip() for ln in t.splitlines()] for t in page_texts]
    boilerplate = _repeated_lines(page_lines)

    title = None
    try:
        meta_title = (reader.metadata or {}).get("/Title")
        if meta_title and str(meta_title).strip() and "untitled" not in str(meta_title).lower():
            title = str(meta_title).strip()
    except Exception:  # noqa: BLE001 - metadata is best effort
        pass

    blocks: list[Block] = []
    section: str | None = None
    for page_no, lines in enumerate(page_lines, start=1):
        lines = [ln for ln in lines if ln and _norm_line(ln) not in boilerplate and not _PAGE_NO_RE.match(ln)]
        block = Block(section=section, page=page_no)
        buffer: list[str] = []
        kind = "sentence"

        def flush() -> None:
            nonlocal buffer, kind
            text = _join_lines(buffer)
            buffer = []
            if not text:
                return
            if kind == "item":
                block.units.extend(Unit(text[s:e], "item") for s, e in sentence_spans(text))
            else:
                block.units.extend(Unit(text[s:e], "sentence") for s, e in sentence_spans(text))
            kind = "sentence"

        prev_ended = True
        for idx, ln in enumerate(lines):
            nxt = lines[idx + 1] if idx + 1 < len(lines) else ""
            if _looks_like_heading(ln, prev_ended, nxt):
                flush()
                if block.units:
                    blocks.append(block)
                if title is None:
                    title = ln
                section = ln
                block = Block(section=section, page=page_no)
                prev_ended = True
                continue
            if _BULLET_RE.match(ln):
                flush()
                kind = "item"
                buffer.append(_BULLET_RE.sub("", ln, count=1))
            else:
                buffer.append(ln)
            # Wrapped body lines run close to full width; a short line without
            # punctuation (title, subtitle, end of paragraph) also closes the flow.
            prev_ended = ln.endswith((".", "!", "?", ":")) or len(ln) < 60
        flush()
        if block.units:
            blocks.append(block)

    if not any(b.units for b in blocks):
        raise ParseError("No extractable text found (the PDF may be a scanned image; OCR is not supported)")
    if progress:
        progress(0.9)
    return ParsedDocument(title=title or _title_from_filename(filename), media_type="pdf",
                          blocks=blocks, num_pages=len(page_texts))


def _norm_line(line: str) -> str:
    return re.sub(r"\d+", "#", line.lower()).strip()


def _repeated_lines(pages: list[list[str]]) -> set[str]:
    """Running headers/footers: short lines that appear on most pages."""
    if len(pages) < 3:
        return set()
    counts: Counter[str] = Counter()
    for lines in pages:
        for key in {_norm_line(ln) for ln in lines if ln and len(ln) < 120}:
            counts[key] += 1
    threshold = max(3, int(len(pages) * 0.6))
    return {k for k, c in counts.items() if c >= threshold}


def _looks_like_heading(line: str, prev_ended: bool, nxt: str) -> bool:
    numbered = re.match(r"^\d+(\.\d+)*\.?\s+[A-Z]", line) is not None  # "2. Scope", "3.1 Backups"
    if (not prev_ended and not numbered) or len(line) > 80 or line.endswith((".", ",", ";", ":", "?", "!")):
        return False
    words = line.split()
    if not words or len(words) > 10 or not (line[0].isupper() or line[0].isdigit()):
        return False
    if _BULLET_RE.match(line) and not re.match(r"^\d+(\.\d+)*\.?\s+[A-Z]", line):
        return False
    alpha_words = [w for w in words if w[0].isalpha()]
    if not alpha_words:
        return False
    capitalised = sum(1 for w in alpha_words if w[0].isupper() or w.lower() in _SMALL_WORDS)
    if line.isupper() or capitalised / len(alpha_words) >= 0.7 or re.match(r"^\d+(\.\d+)*\.?\s+[A-Z]", line):
        # A heading is followed by body text, not by a lowercase continuation.
        return not (nxt and nxt[0].islower())
    return False


_SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to", "with", "&"}


def _join_lines(lines: list[str]) -> str:
    out = ""
    for ln in lines:
        if not out:
            out = ln
        elif out.endswith("-") and ln[:1].islower():
            out += ln  # word broken across lines: keep the hyphen, drop the space
        else:
            out += " " + ln
    return normalize_ws(out)


# =========================================================================== Markdown
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_LIST_RE = re.compile(r"^(\s*)(?:[-*+]|\d{1,3}[.)])\s+(?:\[[ xX]\]\s+)?")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


def _clean_inline(text: str) -> str:
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)      # images -> alt text
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)       # links -> link text
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", text)            # bold
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"\1", text)  # italics
    text = text.replace("`", "")
    text = re.sub(r"<[^>]+>", "", text)                         # inline html
    return normalize_ws(text)


def _split_row(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [_clean_inline(c) for c in re.split(r"(?<!\\)\|", body)]


def parse_markdown(raw: str, filename: str) -> ParsedDocument:
    lines = raw.splitlines()
    i = 0
    # YAML front matter
    if lines and lines[0].strip() == "---":
        for j in range(1, min(len(lines), 200)):
            if lines[j].strip() in ("---", "..."):
                i = j + 1
                break

    title: str | None = None
    stack: list[tuple[int, str]] = []
    blocks: list[Block] = []

    def section() -> str | None:
        return " › ".join(t for _, t in stack) or None

    block = Block(section=None)

    def new_block(**kw) -> None:
        nonlocal block
        if block.units:
            blocks.append(block)
        block = Block(section=section(), **kw)

    para: list[tuple[int, str]] = []  # (line_no, text)

    def flush_para(kind: str = "sentence") -> None:
        nonlocal para
        if not para:
            return
        # Build text while remembering which line each character came from.
        text, starts = "", []
        for ln_no, t in para:
            t = _clean_inline(t)
            if not t:
                continue
            if text:
                text += " "
            starts.append((len(text), ln_no))
            text += t
        para = []
        for s, e in sentence_spans(text):
            line_no = max((ln for off, ln in starts if off <= s), default=starts[0][1] if starts else None)
            block.units.append(Unit(text[s:e], kind, line_no))

    while i < len(lines):
        line = lines[i]
        ln_no = i + 1
        stripped = line.strip()

        if _FENCE_RE.match(line):
            flush_para()
            fence = _FENCE_RE.match(line).group(1)
            code: list[str] = []
            start = ln_no
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence):
                code.append(lines[i])
                i += 1
            text = normalize_ws(" ".join(code))
            if text:
                block.units.append(Unit(text, "code", start))
            i += 1
            continue

        m = _HEADING_RE.match(line)
        if m:
            flush_para()
            level, heading = len(m.group(1)), _clean_inline(m.group(2))
            if title is None and level == 1:
                title = heading
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, heading))
            new_block()
            i += 1
            continue

        # Table: header row followed by a separator row.
        if "|" in stripped and i + 1 < len(lines) and _TABLE_SEP_RE.match(lines[i + 1]) and "-" in lines[i + 1]:
            flush_para()
            header_cells = _split_row(line)
            header = " | ".join(header_cells)
            new_block(table_header=header)
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                cells = _split_row(lines[i])
                row_text = " | ".join(cells)
                if row_text.strip(" |"):
                    block.units.append(Unit(row_text, "row", i + 1))
                i += 1
            new_block()
            continue

        if not stripped or re.match(r"^\s*([-*_])(\s*\1){2,}\s*$", line):
            flush_para()
            i += 1
            continue

        lm = _LIST_RE.match(line)
        if lm:
            flush_para()
            indent = len(lm.group(1))
            para = [(ln_no, line[lm.end():])]
            i += 1
            # Continuation lines of the same item.
            while i < len(lines) and lines[i].strip() and not _LIST_RE.match(lines[i]) \
                    and not _HEADING_RE.match(lines[i]) and (len(lines[i]) - len(lines[i].lstrip()) > indent):
                para.append((i + 1, lines[i].strip()))
                i += 1
            flush_para("item")
            continue

        if stripped.startswith(">"):
            stripped = stripped.lstrip("> ").strip()
        para.append((ln_no, stripped))
        i += 1

    flush_para()
    if block.units:
        blocks.append(block)
    if not blocks:
        raise ParseError("The file contains no text")
    return ParsedDocument(title=title or _title_from_filename(filename), media_type="markdown", blocks=blocks)


def parse_text(raw: str, filename: str) -> ParsedDocument:
    block = Block(section=None)
    para: list[tuple[int, str]] = []
    lines = raw.splitlines() + [""]
    for idx, line in enumerate(lines, start=1):
        if line.strip():
            para.append((idx, line.strip()))
            continue
        if para:
            text, starts = "", []
            for ln_no, t in para:
                if text:
                    text += " "
                starts.append((len(text), ln_no))
                text += t
            for s, e in sentence_spans(text):
                line_no = max(ln for off, ln in starts if off <= s)
                block.units.append(Unit(text[s:e], "sentence", line_no))
            para = []
    if not block.units:
        raise ParseError("The file contains no text")
    return ParsedDocument(title=_title_from_filename(filename), media_type="text", blocks=[block])


def iter_units(doc: ParsedDocument) -> Iterable[Unit]:
    for b in doc.blocks:
        yield from b.units
