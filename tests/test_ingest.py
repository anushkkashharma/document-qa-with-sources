from pathlib import Path

import pytest

from app.ingest import ParseError, build_chunks, parse_file
from app.ingest.parsers import parse_markdown
from app.text import sentence_spans

from .conftest import SAMPLES


def units(doc):
    return [(b.section, b.page, b.table_header, u) for b in doc.blocks for u in b.units]


def test_markdown_sections_lines_and_tables():
    raw = (SAMPLES / "incident-response-procedure.md").read_text()
    doc = parse_markdown(raw, "incident-response-procedure.md")
    assert doc.title == "Incident Response Procedure"
    rows = [(sec, hdr, u) for sec, _, hdr, u in units(doc) if u.kind == "row"]
    assert len(rows) == 4
    sec, header, row = rows[1]
    assert sec.endswith("Severity levels")
    assert header == "Severity | Example | Response time | Who leads"
    assert row.text.startswith("SEV-2 High")
    # The line number points at the row in the original file.
    assert raw.splitlines()[row.line - 1].startswith("| SEV-2 High")


def test_markdown_list_items_and_inline_markup():
    doc = parse_markdown("# T\n\n## Rules\n\n- Use **bold** and [links](http://x).\n  Continued here.\n- Second\n",
                         "t.md")
    items = [u for _, _, _, u in units(doc) if u.kind == "item"]
    assert items[0].text == "Use bold and links."
    assert items[1].text == "Continued here."
    assert items[2].text == "Second" and items[2].line == 7


def test_pdf_pages_and_numbered_sections():
    doc = parse_file(SAMPLES / "password-and-mfa-policy.pdf", "password-and-mfa-policy.pdf")
    assert doc.title == "Password and MFA Policy"
    assert doc.num_pages == 1
    sections = [b.section for b in doc.blocks]
    assert "2. Password Requirements" in sections
    quote = next(u for _, _, _, u in units(doc) if "14 characters" in u.text)
    assert quote.text == "Passwords must be at least 14 characters long."


def test_chunks_keep_unit_spans_verbatim():
    doc = parse_file(SAMPLES / "device-and-laptop-policy.md", "device-and-laptop-policy.md")
    for ch in build_chunks(doc):
        for start, end, _line, _kind in ch.units:
            assert ch.text[start:end].strip() == ch.text[start:end]
            assert ch.text[start:end]


def test_sentence_splitter_ignores_abbreviations():
    text = "Use an app, e.g. an authenticator. Then sign in. Version 2.1 applies."
    assert [text[s:e] for s, e in sentence_spans(text)] == [
        "Use an app, e.g. an authenticator.", "Then sign in.", "Version 2.1 applies."]


def test_rejects_garbage_pdf(tmp_path: Path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 this is not really a pdf")
    with pytest.raises(ParseError):
        parse_file(bad, "bad.pdf")


def test_empty_markdown_is_a_parse_error(tmp_path: Path):
    empty = tmp_path / "e.md"
    empty.write_text("\n\n   \n")
    with pytest.raises(ParseError):
        parse_file(empty, "e.md")
