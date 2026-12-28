# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Unit tests for Word (.docx) extraction in gaia.rag.sdk.

Covers:
- Paragraph text extraction
- Table cell text extraction (tables must not be dropped)
- Document-order interleaving of paragraphs and tables
- Routing through the _extract_text_from_file dispatcher
- Actionable errors for corrupted / non-.docx files

Fixtures are built programmatically with python-docx so the tests remain
hermetic and don't require committing binary fixture files to the repo.
"""

from __future__ import annotations

import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

docx = pytest.importorskip("docx")

from docx import Document  # noqa: E402
from docx.opc.constants import RELATIONSHIP_TYPE as RT  # noqa: E402
from docx.opc.packuri import PackURI  # noqa: E402
from docx.opc.part import Part  # noqa: E402
from docx.oxml import parse_xml  # noqa: E402
from docx.oxml.ns import nsdecls  # noqa: E402

from gaia.rag.docx_utils import WordReadError, extract_docx_text  # noqa: E402
from gaia.rag.sdk import RAGSDK, RAGConfig  # noqa: E402

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def rag(tmp_path: Path) -> RAGSDK:
    """A RAGSDK instance scoped to tmp_path with heavy ML deps stubbed out.

    Same pattern as test_pptx_extraction.py — stubs sentence-transformers,
    the vector index, VLM, and chat/LLM initialization.
    """
    config = RAGConfig(
        cache_dir=str(tmp_path / ".gaia"),
        show_stats=False,
        use_local_llm=False,
    )

    fake_vlm = MagicMock(name="VLMClient")
    fake_vlm.check_availability.return_value = False

    with (
        patch.object(RAGSDK, "_check_dependencies", return_value=None),
        patch("gaia.rag.sdk.AgentSDK", autospec=True) as mock_agent_sdk,
        patch("gaia.llm.VLMClient", return_value=fake_vlm),
    ):
        mock_agent_sdk.return_value = MagicMock(name="AgentSDK")
        instance = RAGSDK(config=config)

    yield instance


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_docx(path: Path, paragraphs: list, table: list | None = None) -> None:
    """Create a test .docx programmatically.

    *paragraphs* is a list of paragraph strings. *table*, if given, is a
    list of rows (each a list of cell strings); the table is appended after
    the paragraphs.
    """
    doc = Document()
    for para in paragraphs:
        doc.add_paragraph(para)

    if table:
        num_rows = len(table)
        num_cols = len(table[0]) if table else 0
        tbl = doc.add_table(rows=num_rows, cols=num_cols)
        for r_idx, row in enumerate(table):
            for c_idx, cell_text in enumerate(row):
                tbl.cell(r_idx, c_idx).text = cell_text

    doc.save(str(path))


# ---------------------------------------------------------------------------
# Tests — Text Extraction
# ---------------------------------------------------------------------------


class TestDocxTextExtraction:
    """Tests for _extract_text_from_docx text handling."""

    def test_basic_paragraph_extraction(self, rag, tmp_path):
        """Paragraph text is extracted."""
        docx_path = tmp_path / "basic.docx"
        _create_docx(docx_path, ["Hello World", "This is the second paragraph."])

        text = rag._extract_text_from_docx(str(docx_path))

        assert "Hello World" in text
        assert "This is the second paragraph." in text

    def test_table_cells_extracted(self, rag, tmp_path):
        """Table cell text is extracted — tables must not be dropped."""
        docx_path = tmp_path / "table.docx"
        _create_docx(
            docx_path,
            ["Intro paragraph"],
            table=[
                ["Name", "Age", "City"],
                ["Alice", "30", "Boston"],
                ["Bob", "25", "Denver"],
            ],
        )

        text = rag._extract_text_from_docx(str(docx_path))

        # Paragraph and every table cell appear
        assert "Intro paragraph" in text
        for cell in ("Name", "Age", "City", "Alice", "30", "Boston", "Bob", "Denver"):
            assert cell in text

    def test_document_order_preserved(self, rag, tmp_path):
        """Paragraphs and tables stay in document order (table interleaved)."""
        docx_path = tmp_path / "order.docx"
        _create_docx(
            docx_path,
            ["BEFORE_TABLE"],
            table=[["CELL_VALUE"]],
        )
        # Append a paragraph after the table by re-opening
        doc = Document(str(docx_path))
        doc.add_paragraph("AFTER_TABLE")
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert text.index("BEFORE_TABLE") < text.index("CELL_VALUE")
        assert text.index("CELL_VALUE") < text.index("AFTER_TABLE")

    def test_empty_paragraphs_skipped(self, rag, tmp_path):
        """Blank paragraphs do not add empty lines/noise."""
        docx_path = tmp_path / "blanks.docx"
        _create_docx(docx_path, ["Real content", "", "   ", "More content"])

        text = rag._extract_text_from_docx(str(docx_path))

        assert "Real content" in text
        assert "More content" in text
        # No run of blank lines
        assert "\n\n\n" not in text


# ---------------------------------------------------------------------------
# Tests — Rich content (content controls, nested tables, hyperlinks)
# ---------------------------------------------------------------------------


_MATH_NS = nsdecls("w") + (
    ' xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
)


def _run(text: str) -> str:
    return f"<m:r><m:t>{text}</m:t></m:r>"


def _arg(tag: str, text: str) -> str:
    return f"<m:{tag}>{_run(text)}</m:{tag}>"


def _accent(mark: str, text: str) -> str:
    return f"<m:acc><m:accPr><m:chr m:val='{mark}'/></m:accPr>{_arg('e', text)}</m:acc>"


def _bar(pos: str, text: str) -> str:
    return f"<m:bar><m:barPr><m:pos m:val='{pos}'/></m:barPr>{_arg('e', text)}</m:bar>"


def _tracked(tag: str, text: str) -> str:
    return f"<w:{tag} w:id='1' w:author='me'><m:oMath>{_run(text)}</m:oMath></w:{tag}>"


def _add_notes(doc, kind: str, *texts: str, part_name=None, ids=None) -> None:
    """Attach a footnotes or endnotes part, laid out the way Word writes it."""
    if ids is None:
        ids = range(1, len(texts) + 1)
    notes = "".join(
        f'<w:{kind} w:id="{i}"><w:p><w:r><w:{kind}Ref/></w:r>'
        f"<w:r><w:t> {text}</w:t></w:r></w:p></w:{kind}>"
        for i, text in zip(ids, texts, strict=True)
    )
    xml = (
        f"<w:{kind}s {nsdecls('w')}>"
        f'<w:{kind} w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p>'
        f"</w:{kind}>{notes}</w:{kind}s>"
    )
    doc.part.relate_to(
        Part(
            PackURI(part_name or f"/word/{kind}s.xml"),
            "application/vnd.openxmlformats-officedocument."
            f"wordprocessingml.{kind}s+xml",
            xml.encode(),
            doc.part.package,
        ),
        f"http://schemas.openxmlformats.org/officeDocument/2006/relationships/{kind}s",
    )


def _note_ref(kind: str, note_id: int | str):
    return parse_xml(f'<w:r {nsdecls("w")}><w:{kind}Reference w:id="{note_id}"/></w:r>')


@pytest.mark.parametrize("number", ["1", "Page 1 of 3", "1 / 3"])
def test_page_numbers_and_broken_headers_do_not_make_a_scan_readable(tmp_path, number):
    doc = Document()
    doc.add_paragraph().add_run()._r.append(parse_xml(f'<w:drawing {nsdecls("w")}/>'))
    doc.sections[0].footer.paragraphs[0].text = number
    path = tmp_path / "scan.docx"
    doc.save(path)
    assert extract_docx_text(str(path)) == ""

    doc.sections[0].header.paragraphs[0].text = "Invoice INV-487"
    doc.save(path)
    assert extract_docx_text(str(path)) == f"Header: Invoice INV-487\nFooter: {number}"
    doc.part.drop_rel(doc.sections[0]._sectPr.headerReference_lst[0].rId)
    doc.save(path)
    assert extract_docx_text(str(path)) == ""


def test_headers_and_footers_follow_section_references_once(tmp_path):
    doc = Document()
    section = doc.sections[0]
    section.header.paragraphs[0].text = "Invoice GAIA11880"
    section.first_page_header.paragraphs[0].text = "Cover"
    section.even_page_header.paragraphs[0].text = "Even"
    section.footer.paragraphs[0].text = "Private Copy"
    section.first_page_footer.paragraphs[0].text = "Cover copy"
    table = section.even_page_footer.add_table(1, 2, docx.shared.Inches(4))
    table.cell(0, 0).text, table.cell(0, 1).text = "Page", "Two"
    _add_notes(doc, "footnote", "Terms")
    doc.add_paragraph("Body")._p.append(_note_ref("footnote", 1))
    doc.add_section()
    doc.add_paragraph("Linked")
    last = doc.add_section()
    last.footer.is_linked_to_previous = False
    last.footer.paragraphs[0].text = "Appendix"
    path = tmp_path / "sections.docx"
    doc.save(path)

    assert extract_docx_text(str(path)).splitlines() == [
        "Header: Invoice GAIA11880",
        "Header: Cover",
        "Header: Even",
        "Body",
        "Footnote: Terms",
        "Linked",
        "Footer: Private Copy",
        "Footer: Cover copy",
        "Footer: Page | Two",
        "Footer: Appendix",
    ]


@pytest.mark.parametrize("wrapper", ["sdt", "customXml", "nested"])
def test_wrapped_section_break_keeps_header_and_footer(tmp_path, wrapper):
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Invoice R-471"
    doc.sections[0].footer.paragraphs[0].text = "Private"
    doc.add_paragraph("Body")
    doc.add_section()
    paragraph = doc.paragraphs[-1]._p
    doc.add_paragraph("Linked")

    if wrapper in ("sdt", "nested"):
        control = parse_xml(f"<w:sdt {nsdecls('w')}><w:sdtContent/></w:sdt>")
        paragraph.addprevious(control)
        control[0].append(paragraph)
    if wrapper in ("customXml", "nested"):
        custom = parse_xml(f'<w:customXml {nsdecls("w")} w:element="section"/>')
        paragraph.addprevious(custom)
        custom.append(paragraph)

    path = tmp_path / "wrapped.docx"
    doc.save(path)
    assert extract_docx_text(str(path)) == (
        "Header: Invoice R-471\nBody\nLinked\nFooter: Private"
    )


def test_header_aliases_and_unreferenced_parts(tmp_path):
    doc = Document()
    header = doc.sections[0].header
    header.paragraphs[0].text = "Letterhead"
    header.part.partname = PackURI("/pages/letter.xml")
    doc.part.rels.add_relationship(RT.HEADER, header.part, "alias")
    doc.part.rels.add_relationship(RT.HEADER, "../pages/letter.xml", "ext", True)
    doc.add_paragraph("Body")
    section = doc.add_section()
    section.header.is_linked_to_previous = False
    section.header.paragraphs[0].text = "Obsolete"
    section._sectPr.headerReference_lst[0].rId = "alias"
    section._sectPr.insert(
        0,
        parse_xml(f'<w:headerReference {nsdecls("w", "r")} w:type="even" r:id="ext"/>'),
    )
    path = tmp_path / "aliases.docx"
    doc.save(path)

    assert extract_docx_text(str(path)) == (
        "Header: Letterhead\nHeader: [not readable: the file's header part is missing]\n"
        "Body"
    )


@pytest.mark.parametrize("damage", ["missing", "malformed", "wrong root", "crc"])
def test_unreadable_header_keeps_body_notes_and_footer(tmp_path, damage):
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Letterhead"
    doc.sections[0].footer.paragraphs[0].text = "Private"
    _add_notes(doc, "endnote", "Source")
    doc.add_paragraph("Body")._p.append(_note_ref("endnote", 1))
    path = tmp_path / "damaged.docx"
    doc.save(path)
    with zipfile.ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    header = "word/header1.xml"
    if damage == "missing":
        del parts[header]
    elif damage == "malformed":
        parts[header] = b"<broken>"
    elif damage == "wrong root":
        parts[header] = parts["word/footer1.xml"]
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    if damage == "crc":
        path.write_bytes(path.read_bytes().replace(b"Letterhead", b"LetterHEAD"))

    reason = "missing" if damage == "missing" else "damaged"
    assert extract_docx_text(str(path)) == (
        f"Header: [not readable: the file's header part is {reason}]\n"
        "Body\nEndnote: Source\nFooter: Private"
    )


def _note_picture(parts, damage):
    """An image linked from a note, including an endnote in a custom folder."""
    note = "notes/payment.xml" if damage == "endnote picture" else "word/footnotes.xml"
    folder, name = note.split("/")
    rels = f"{folder}/_rels/{name}.rels"
    target = "media/fee.jpeg" if folder == "word" else "../word/media/fee.jpeg"
    image = (
        '<Relationship Id="rIdPhoto" Type="http://schemas.openxmlformats.org/'
        f'officeDocument/2006/relationships/image" Target="{target}"/>'
    ).encode()
    parts[rels] = (
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + image
        + b"</Relationships>"
    )
    drawing = (
        f'<w:drawing {nsdecls("w", "a", "r")}><a:blip r:embed="rIdPhoto"/></w:drawing>'
    ).encode()
    parts[note] = parts[note].replace(b"</w:t>", b"</w:t>" + drawing, 1)
    if damage == "note links crc":
        parts["word/media/fee.jpeg"] = parts["docProps/thumbnail.jpeg"]
    elif damage == "note links xml":
        parts[rels] = b"<broken>"
    elif damage == "note links root":
        parts[rels] = b"<broken/>"
    elif damage == "note links target":
        parts[rels] = parts[rels].replace(b' Target="media/fee.jpeg"', b"")
    elif damage == "shared picture":
        body_rels = "word/_rels/document.xml.rels"
        parts[body_rels] = parts[body_rels].replace(
            b"</Relationships>", image + b"</Relationships>"
        )
        parts["word/document.xml"] = parts["word/document.xml"].replace(
            b"</w:t>", b"</w:t>" + drawing, 1
        )
    elif damage == "missing styles and picture":
        del parts["word/styles.xml"]


def test_decimal_note_ids_are_read_once(tmp_path):
    doc = Document()
    # The package also has a separator with id -1, which must not count.
    _add_notes(doc, "footnote", "Due.", "Zero.", "Credit.", ids=("007", "-0", "-01"))
    para = doc.add_paragraph("Terms.")
    for value in ("+7", "7", "007", "000", "-1", " -001 "):
        para._p.append(_note_ref("footnote", value))
    path = tmp_path / "decimal.docx"
    doc.save(path)
    assert extract_docx_text(str(path)) == (
        "Terms.\nFootnote: Due.\nFootnote: Zero.\nFootnote: Credit."
    )


def test_duplicate_note_ids_warn_once_for_the_affected_kind(tmp_path):
    doc = Document()
    _add_notes(doc, "footnote", "Old.", "New.", "Kept.", ids=("007", "+7", "8"))
    _add_notes(doc, "endnote", "Source.", ids=("7",))
    para = doc.add_paragraph("Terms.")
    for value in ("7", "007", "+7", "8"):
        para._p.append(_note_ref("footnote", value))
    para._p.append(_note_ref("endnote", 7))
    path = tmp_path / "ambiguous.docx"
    doc.save(path)
    assert extract_docx_text(str(path)) == (
        "Terms.\nFootnote: [not readable: more than one note has this id]\n"
        "Footnote: Kept.\nEndnote: Source."
    )


def test_invalid_note_ids_never_match_even_identical_spellings(tmp_path):
    doc = Document()
    invalid = ("+", "++7", "7.0", "0_7", "７", "7x")
    _add_notes(doc, "endnote", *(["Bad."] * len(invalid)), "Kept.", ids=(*invalid, "7"))
    para = doc.add_paragraph("Terms.")
    for value in (*invalid, "7"):
        para._p.append(_note_ref("endnote", value))
    path = tmp_path / "malformed.docx"
    doc.save(path)
    warning = "\nEndnote: [not readable: the file's endnotes part doesn't contain it]"
    assert (
        extract_docx_text(str(path))
        == "Terms." + warning * len(invalid) + "\nEndnote: Kept."
    )


def _note_document(path, damage):
    """Build a Word package with a specific fault, never extracting it to disk."""
    doc = Document()
    if damage != "no relationship":
        _add_notes(doc, "footnote", "Monthly.")
    _add_notes(doc, "endnote", "Paid Monday.", part_name="/notes/payment.xml")
    first = doc.add_paragraph("Fee ")
    first._p.append(parse_xml(f'<m:oMath {_MATH_NS}>{_run("x=5")}</m:oMath>'))
    first._p.append(_note_ref("endnote", 1))
    cells = doc.add_table(rows=1, cols=2).rows[0].cells
    cells[0].text, cells[1].text = "Rent", "900"
    note_id = 2 if damage == "no id" else 1
    cells[1].paragraphs[0]._p.append(_note_ref("footnote", note_id))
    doc.add_paragraph("Total.")
    doc.save(path)

    with zipfile.ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    if damage in ("no part", "bad body and missing note", "not Word"):
        del parts["word/footnotes.xml"]
    if damage in ("footnotes", "document"):
        parts[f"word/{damage}.xml"] = b"<broken>"
    elif damage == "endnotes":
        parts["notes/payment.xml"] = b"<broken>"
    elif damage == "bad body and missing note":
        parts["word/document.xml"] = b"<broken>"
    elif damage == "not Word":
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
            b"wordprocessingml.document.main+xml",
            b"presentationml.presentation.main+xml",
        )
    elif damage == "missing styles":
        del parts["word/styles.xml"]
    elif damage == "body links xml":
        parts["word/_rels/document.xml.rels"] = b"<broken>"
    elif damage == "no body":
        parts["word/document.xml"] = f'<w:document {nsdecls("w")}/>'.encode()
    elif damage == "wrong kind":
        parts["word/footnotes.xml"] = parts["notes/payment.xml"]
    elif damage.startswith("note links") or damage.endswith("picture"):
        _note_picture(parts, damage)
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    if damage == "crc":
        # Stored bytes, same length, stale checksum. The XML itself is still valid.
        path.write_bytes(path.read_bytes().replace(b"Monthly.", b"Weekly!!"))
    elif damage == "note links crc":
        path.write_bytes(
            path.read_bytes().replace(
                b'Target="media/fee.jpeg"', b'Target="media/tea.jpeg"'
            )
        )


@pytest.mark.parametrize(
    "damage",
    [
        "note links crc",
        "note links xml",
        "note links root",
        "note links target",
        "footnote picture",
        "endnote picture",
    ],
)
def test_note_link_damage_keeps_all_readable_text(tmp_path, damage):
    path = tmp_path / "notes.docx"
    _note_document(path, damage)
    assert extract_docx_text(str(path)) == (
        "Fee x=5\nEndnote: Paid Monday.\nRent | 900 Footnote: Monthly.\nTotal."
    )


@pytest.mark.parametrize(
    "damage, reason",
    [
        ("no relationship", "is missing"),
        ("no part", "is missing"),
        ("no id", "doesn't contain it"),
        ("footnotes", "is damaged"),
        ("wrong kind", "is damaged"),
        ("crc", "is damaged"),
    ],
)
def test_unreadable_note_is_marked_in_its_cell(tmp_path, damage, reason):
    path = tmp_path / "notes.docx"
    _note_document(path, damage)
    assert extract_docx_text(str(path)) == (
        "Fee x=5\nEndnote: Paid Monday.\n"
        f"Rent | 900 Footnote: [not readable: the file's footnotes part {reason}]\n"
        "Total."
    )


def test_unreadable_endnote_does_not_hide_footnotes(tmp_path):
    path = tmp_path / "notes.docx"
    _note_document(path, "endnotes")
    assert extract_docx_text(str(path)) == (
        "Fee x=5\nEndnote: [not readable: the file's endnotes part is damaged]\n"
        "Rent | 900 Footnote: Monthly.\nTotal."
    )


@pytest.mark.parametrize(
    "damage",
    [
        "document",
        "no body",
        "bad body and missing note",
        "not Word",
        "missing styles",
        "body links xml",
        "shared picture",
        "missing styles and picture",
    ],
)
def test_unreadable_document_still_fails(tmp_path, damage):
    path = tmp_path / "broken.docx"
    _note_document(path, damage)
    with pytest.raises(WordReadError):
        extract_docx_text(str(path))


def test_damaged_note_still_counts_against_the_archive_limit(tmp_path, monkeypatch):
    path = tmp_path / "large.docx"
    _note_document(path, "crc")
    with zipfile.ZipFile(path) as archive:
        total = sum(info.file_size for info in archive.infolist())
    monkeypatch.setattr("gaia.rag.docx_utils.MAX_UNCOMPRESSED_BYTES", total - 1)
    with patch.object(zipfile.ZipFile, "read") as read:
        with pytest.raises(ValueError, match="too large"):
            extract_docx_text(str(path))
        read.assert_not_called()


class TestDocxRichContent:
    """Form/template documents put real data in content controls and nested
    tables — extracting them is the difference between indexing the labels
    and indexing the answers."""

    def test_inline_content_control_captured(self, rag, tmp_path):
        """Text in an inline content control (w:sdt) is captured, not dropped.

        Paragraph.text only sees direct runs; a filled form field lives in a
        nested w:sdt run that would otherwise be silently lost.
        """
        doc = Document()
        para = doc.add_paragraph("Name: ")
        sdt = parse_xml(
            f"<w:sdt {nsdecls('w')}><w:sdtContent><w:r><w:t>John Smith</w:t>"
            f"</w:r></w:sdtContent></w:sdt>"
        )
        para._p.append(sdt)
        docx_path = tmp_path / "inline_cc.docx"
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert "Name:" in text
        assert "John Smith" in text

    def test_block_content_control_captured(self, rag, tmp_path):
        """A block-level content control's paragraphs are recursed into."""
        doc = Document()
        doc.add_paragraph("Before")
        sdt = parse_xml(
            f"<w:sdt {nsdecls('w')}><w:sdtContent>"
            f"<w:p><w:r><w:t>Inside content control</w:t></w:r></w:p>"
            f"</w:sdtContent></w:sdt>"
        )
        doc.element.body.append(sdt)
        docx_path = tmp_path / "block_cc.docx"
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert "Before" in text
        assert "Inside content control" in text

    def test_nested_table_in_cell_captured(self, rag, tmp_path):
        """A table nested inside a table cell is not dropped."""
        doc = Document()
        outer = doc.add_table(rows=1, cols=1)
        cell = outer.cell(0, 0)
        cell.text = "Outer cell"
        nested = cell.add_table(rows=1, cols=2)
        nested.cell(0, 0).text = "NestedA"
        nested.cell(0, 1).text = "NestedB"
        docx_path = tmp_path / "nested_table.docx"
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert "Outer cell" in text
        assert "NestedA" in text
        assert "NestedB" in text

    def test_hyperlink_text_captured(self, rag, tmp_path):
        """Hyperlink anchor text (a w:hyperlink-wrapped run) is captured."""
        doc = Document()
        para = doc.add_paragraph("See ")
        link = parse_xml(
            f'<w:hyperlink {nsdecls("w", "r")} r:id="rId99">'
            f"<w:r><w:t>the documentation</w:t></w:r></w:hyperlink>"
        )
        para._p.append(link)
        docx_path = tmp_path / "link.docx"
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert "the documentation" in text

    def test_tabs_and_breaks_become_whitespace(self, rag, tmp_path):
        """w:tab / w:br must inject whitespace so adjacent runs don't glue.

        A naive ``w:t``-only join turns a tab-separated label/value pair into
        an unsearchable concatenation (``Column1Column2``).
        """
        doc = Document()
        para = doc.add_paragraph()
        para._p.append(
            parse_xml(
                f"<w:r {nsdecls('w')}><w:t>Column1</w:t><w:tab/>"
                f"<w:t>Column2</w:t><w:br/><w:t>NextLine</w:t></w:r>"
            )
        )
        docx_path = tmp_path / "tabs.docx"
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert "Column1Column2" not in text
        assert "Column1" in text and "Column2" in text and "NextLine" in text

    def test_intra_word_runs_not_split(self, rag, tmp_path):
        """Runs split mid-word (formatting boundaries) must NOT gain spaces."""
        doc = Document()
        para = doc.add_paragraph()
        # "Hel" + "lo Wor" + "ld" — formatting splits, not word boundaries.
        para._p.append(parse_xml(f"<w:r {nsdecls('w')}><w:t>Hel</w:t></w:r>"))
        para._p.append(
            parse_xml(
                f'<w:r {nsdecls("w")}><w:t xml:space="preserve">lo Wor</w:t></w:r>'
            )
        )
        para._p.append(parse_xml(f"<w:r {nsdecls('w')}><w:t>ld</w:t></w:r>"))
        docx_path = tmp_path / "intraword.docx"
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert "Hello World" in text

    def test_textbox_text_captured_once(self, rag, tmp_path):
        """DrawingML textbox text is captured exactly once (mc:Fallback skipped).

        Word writes a shape as mc:AlternateContent with a DrawingML mc:Choice
        and a VML mc:Fallback that carries the SAME text — a recursive w:t walk
        would otherwise emit it twice and produce garbage duplicate tokens.
        """
        doc = Document()
        para = doc.add_paragraph("Body before. ")
        # Minimal AlternateContent: Choice (DrawingML) + Fallback (VML) both
        # carry the same text, exactly as Word writes a textbox/shape. The
        # walker must descend into Choice and skip Fallback.
        ns = (
            'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
        )
        alt = parse_xml(
            f"<w:r {ns}><mc:AlternateContent>"
            f'<mc:Choice Requires="wps">'
            f"<w:txbxContent><w:p><w:r><w:t>TEXTBOX_CONTENT</w:t></w:r></w:p>"
            f"</w:txbxContent></mc:Choice>"
            f"<mc:Fallback>"
            f"<w:txbxContent><w:p><w:r><w:t>TEXTBOX_CONTENT</w:t></w:r></w:p>"
            f"</w:txbxContent></mc:Fallback>"
            f"</mc:AlternateContent></w:r>"
        )
        para._p.append(alt)
        docx_path = tmp_path / "textbox.docx"
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert text.count("TEXTBOX_CONTENT") == 1
        assert "Body before." in text

    def test_text_box_is_apart_from_the_text_around_it(self, rag, tmp_path):
        """The paragraphs and tables of a text box were joined to each other and
        to the paragraph that holds the box: ``policy30 days``."""

        def p(text):
            return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"

        doc = Document()
        para = doc.add_paragraph("Orders ship ")
        para._p.append(
            parse_xml(
                f"<w:r {nsdecls('w')}><w:drawing><w:txbxContent>"
                f"{p('Refund policy')}{p('30 days')}"
                f"<w:tbl><w:tr><w:tc>{p('Fee')}</w:tc><w:tc>{p('5%')}</w:tc></w:tr></w:tbl>"
                "</w:txbxContent></w:drawing></w:r>"
            )
        )
        para.add_run("on Monday.")
        doc.add_paragraph("Next paragraph.")
        docx_path = tmp_path / "text-box.docx"
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert text.splitlines() == [
            "Orders ship on Monday.",
            "Refund policy",
            "30 days",
            "Fee | 5%",
            "Next paragraph.",
        ]

    def test_text_in_custom_xml_is_read(self, rag, tmp_path):
        """Custom XML markup can wrap blocks, table rows and cells."""

        def p(text):
            return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"

        def wrap(inner):
            return f'<w:customXml w:element="x">{inner}</w:customXml>'

        cell = f"<w:tc>{p('Fee')}</w:tc>"
        row = f"<w:tr>{wrap(cell)}<w:tc>{p('5%')}</w:tc></w:tr>"
        doc = Document()
        para = doc.add_paragraph("Anchor")
        para._p.append(
            parse_xml(
                f"<w:r {nsdecls('w')}><w:drawing><w:txbxContent>"
                f"{wrap(p('In the box'))}</w:txbxContent></w:drawing></w:r>"
            )
        )
        para._p.addnext(
            parse_xml(
                f'<w:customXml {nsdecls("w")} w:element="x">'
                f"{p('In the body')}<w:tbl>{wrap(row)}</w:tbl></w:customXml>"
            )
        )
        docx_path = tmp_path / "custom-xml.docx"
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert text.splitlines() == ["Anchor", "In the box", "In the body", "Fee | 5%"]

    def test_line_break_in_a_table_cell_stays_in_its_row(self, rag, tmp_path):
        """A line break (Shift+Enter) in a cell ended the row."""
        doc = Document()
        table = doc.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "Pro"
        table.cell(0, 1).text = "SSO\nAudit log"
        docx_path = tmp_path / "cell-break.docx"
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert text == "Pro | SSO Audit log"

    @pytest.mark.parametrize(
        "element, expected",
        [("noBreakHyphen", "2019-2021"), ("ptab", "2019\t2021")],
    )
    def test_character_elements_keep_their_text(self, rag, tmp_path, element, expected):
        """Word stores these characters as elements; dropping one joins its
        neighbours into a different number."""
        doc = Document()
        para = doc.add_paragraph()
        para._p.append(
            parse_xml(
                f"<w:r {nsdecls('w')}><w:t>2019</w:t><w:{element}/>"
                f"<w:t>2021</w:t></w:r>"
            )
        )
        docx_path = tmp_path / "character_elements.docx"
        doc.save(str(docx_path))

        assert rag._extract_text_from_docx(str(docx_path)) == expected

    def test_tracked_move_is_read_once(self, rag, tmp_path):
        """Track Changes keeps moved text in its old place too."""
        doc = Document()
        for before, tag in (("A. ", "moveFrom"), ("B. ", "moveTo")):
            para = doc.add_paragraph(before)
            para._p.append(
                parse_xml(
                    f'<w:{tag} {nsdecls("w")} w:id="1" w:author="me">'
                    f"<w:r><w:t>Pay 100.</w:t></w:r></w:{tag}>"
                )
            )
        docx_path = tmp_path / "tracked_move.docx"
        doc.save(str(docx_path))

        assert rag._extract_text_from_docx(str(docx_path)) == "A.\nB. Pay 100."

    @pytest.mark.parametrize(
        "omml, expected",
        [
            (_run("D=5 mg"), "D=5 mg"),
            (f"<m:f>{_arg('num', 'a+b')}{_arg('den', 'c')}</m:f>", "(a+b)/c"),
            (f"<m:sSup>{_arg('e', 'x')}{_arg('sup', '2')}</m:sSup>", "x^2"),
            (f"<m:sSup>{_arg('e', 'x')}{_arg('sup', '2a')}</m:sSup>", "x^(2a)"),
            (f"<m:sSup>{_arg('e', '(a+b)')}{_arg('sup', '2')}</m:sSup>", "(a+b)^2"),
            (
                f"<m:sSup>{_arg('e', '(a)+(b)')}{_arg('sup', '2')}</m:sSup>",
                "((a)+(b))^2",
            ),
            (
                f"<m:func><m:fName><m:limLow>{_arg('e', 'lim')}{_arg('lim', 'x→0')}"
                f"</m:limLow></m:fName>{_arg('e', 'f')}</m:func>",
                "lim_(x→0)(f)",
            ),
            (f"<m:limUpp>{_arg('e', 'x')}{_arg('lim', 'n')}</m:limUpp>", "x^n"),
            (f"<m:sSub>{_arg('e', 'x')}{_arg('sub', 'i+1')}</m:sSub>", "x_(i+1)"),
            (f"<m:rad><m:deg/>{_arg('e', 'x')}</m:rad>", "√(x)"),
            (f"<m:rad>{_arg('deg', '3')}{_arg('e', 'x')}</m:rad>", "root 3 of (x)"),
            (
                f"<m:nary><m:naryPr><m:chr m:val='∑'/></m:naryPr>{_arg('sub', 'i=1')}"
                f"{_arg('sup', 'n')}{_arg('e', 'i')}</m:nary>",
                "∑_(i=1)^n i",
            ),
            (f"<m:d>{_arg('e', 'a')}{_arg('e', 'b')}</m:d>", "(a|b)"),
            (
                f"<m:d><m:dPr><m:begChr m:val='['/><m:endChr m:val=''/></m:dPr>"
                f"{_arg('e', 'a')}</m:d>",
                "[a",
            ),
            (f"<m:func>{_arg('fName', 'sin')}{_arg('e', 'x')}</m:func>", "sin(x)"),
            (
                "<m:d><m:e><m:f><m:fPr><m:type m:val='noBar'/></m:fPr>"
                f"{_arg('num', 'n')}{_arg('den', 'k')}</m:f></m:e></m:d>",
                "(n¦k)",
            ),
            (_accent("\u0305", "x"), "x\u0304"),
            (_bar("top", "x"), "x\u0304"),
            (_bar("top", "A+B"), "(A+B)\u0304"),
            (_bar("top", "AB"), "(AB)\u0304"),
            (f"<m:bar>{_arg('e', 'x')}</m:bar>", "x\u0332"),
            (f"<m:acc>{_arg('e', 'θ')}</m:acc>", "θ\u0302"),
            (_accent("\u20d7", "v"), "v\u20d7"),
            (
                f"<m:m><m:mr>{_arg('e', '1')}{_arg('e', '2')}</m:mr>"
                f"<m:mr>{_arg('e', '3')}{_arg('e', '4')}</m:mr></m:m>",
                "[1, 2; 3, 4]",
            ),
            (f"<w:del w:id='1' w:author='me'>{_run('9')}</w:del>{_run('8')}", "8"),
        ],
    )
    def test_equation_text_captured(self, rag, tmp_path, omml, expected):
        """An equation is part of its sentence, not dropped from it."""
        doc = Document()
        para = doc.add_paragraph("Dose ")
        para._p.append(parse_xml(f"<m:oMath {_MATH_NS}>{omml}</m:oMath>"))
        para.add_run(" per day")
        docx_path = tmp_path / "equation.docx"
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert text == f"Dose {expected} per day"

    @pytest.mark.parametrize(
        "body, expected",
        [
            (
                f"<w:p><w:r><w:t>Dose </w:t></w:r>{_tracked('del', 'D=5')}"
                f"{_tracked('ins', 'D=10')}</w:p>",
                "Dose D=10",
            ),
            (
                f"<w:p><w:r><w:t>A </w:t></w:r>{_tracked('moveFrom', 'x=1')}</w:p>"
                f"<w:p><w:r><w:t>B </w:t></w:r>{_tracked('moveTo', 'x=1')}</w:p>",
                "A\nB x=1",
            ),
            (
                f"<w:p><w:pPr><w:rPr><w:del w:id='2'/></w:rPr></w:pPr>"
                f"{_tracked('del', 'x=1')}</w:p><w:p><w:r><w:t>B</w:t></w:r></w:p>",
                "B",
            ),
            (
                f"<w:tbl><w:tr><w:trPr><w:del w:id='2'/></w:trPr><w:tc><w:p><m:oMath>"
                f"{_run('x=1')}</m:oMath></w:p></w:tc></w:tr><w:tr><w:tc><w:p><m:oMath>"
                f"{_run('y=2')}</m:oMath></w:p></w:tc></w:tr></w:tbl>",
                "y=2",
            ),
            (
                f"<w:p><m:oMath>{_run('a')}<m:f><m:fPr><m:ctrlPr><w:del w:id='2'/>"
                f"</m:ctrlPr></m:fPr><m:num><w:del w:id='3'>{_run('b')}</w:del></m:num>"
                f"<m:den><w:del w:id='4'>{_run('c')}</w:del></m:den></m:f></m:oMath></w:p>",
                "a",
            ),
        ],
        ids=["replaced", "moved", "paragraph", "row", "fraction"],
    )
    def test_tracked_equations(self, rag, tmp_path, body, expected):
        """Track Changes keeps a deleted equation's text; only the live one is read."""
        doc = Document()
        blocks = parse_xml(f"<w:body {_MATH_NS}>{body}</w:body>")
        for block in reversed(list(blocks)):
            doc.element.body.insert(0, block)
        docx_path = tmp_path / "tracked_equation.docx"
        doc.save(str(docx_path))

        assert rag._extract_text_from_docx(str(docx_path)) == expected

    def test_display_equations_captured(self, rag, tmp_path):
        """Equations on lines of their own are kept, one per line."""
        doc = Document()
        doc.add_paragraph()._p.append(
            parse_xml(
                f"<m:oMathPara {_MATH_NS}><m:oMath>{_run('a=1')}</m:oMath>"
                f"<m:oMath>{_run('b=2')}</m:oMath></m:oMathPara>"
            )
        )
        docx_path = tmp_path / "display_equation.docx"
        doc.save(str(docx_path))

        assert rag._extract_text_from_docx(str(docx_path)) == "a=1\nb=2"

    def test_notes_follow_their_paragraph(self, rag, tmp_path):
        """Footnotes and endnotes are stored apart from the body, not dropped."""
        doc = Document()
        _add_notes(doc, "footnote", "Except in January.", "Paid monthly.")
        _add_notes(doc, "endnote", "See the 2024 report.")
        para = doc.add_paragraph("The fee is 5%")
        para._p.append(_note_ref("footnote", 1))
        para.add_run(" of sales.")
        para._p.append(_note_ref("endnote", 1))
        cell = doc.add_table(rows=1, cols=2).rows[0].cells
        cell[0].text, cell[1].text = "Rent", "900"
        cell[1].paragraphs[0]._p.append(_note_ref("footnote", 2))
        docx_path = tmp_path / "notes.docx"
        doc.save(str(docx_path))

        assert rag._extract_text_from_docx(str(docx_path)) == (
            "The fee is 5% of sales.\n"
            "Footnote: Except in January.\n"
            "Endnote: See the 2024 report.\n"
            "Rent | 900 Footnote: Paid monthly."
        )

    def test_note_with_two_paragraphs_stays_in_its_row(self, rag, tmp_path):
        """A note is one line, so it can't be taken for body text or split a row."""
        doc = Document()
        second = "</w:t></w:r></w:p><w:p><w:r><w:t>Second."
        _add_notes(doc, "footnote", f"First.{second}")
        cells = doc.add_table(rows=1, cols=3).rows[0].cells
        for cell, text in zip(cells, ("Rent", "900", "Due")):
            cell.text = text
        cells[1].paragraphs[0]._p.append(_note_ref("footnote", 1))
        docx_path = tmp_path / "long_note.docx"
        doc.save(str(docx_path))

        assert rag._extract_text_from_docx(str(docx_path)) == (
            "Rent | 900 Footnote: First. Second. | Due"
        )

    def test_crafted_notes_are_read_once(self, rag, tmp_path):
        """Notes that refer to notes, or are referred to often, stay bounded."""
        doc = Document()
        ref = '</w:t></w:r><w:r><w:footnoteReference w:id="{}"/></w:r><w:r><w:t>'
        chain = [f"Note {i}.{ref.format(i + 1)}" for i in range(1, 2000)]
        _add_notes(doc, "footnote", *chain, f"Last.{ref.format(1)}")
        para = doc.add_paragraph("Body")
        for _ in range(3):
            para._p.append(_note_ref("footnote", 1))
        docx_path = tmp_path / "crafted_notes.docx"
        doc.save(str(docx_path))

        assert rag._extract_text_from_docx(str(docx_path)) == "Body\nFootnote: Note 1."

    def test_tracked_equation_in_note(self, rag, tmp_path):
        """A footnote must contain only the current value of an edited equation."""
        doc = Document()
        revision = (
            f"Rate </w:t></w:r><w:customXml {nsdecls('m')}>"
            f"{_tracked('del', 'x=2')}{_tracked('ins', 'x=5')}"
            "</w:customXml><w:r><w:t>."
        )
        _add_notes(doc, "footnote", revision)
        doc.add_paragraph("Body")._p.append(_note_ref("footnote", 1))
        docx_path = tmp_path / "tracked_note.docx"
        doc.save(docx_path)

        assert (
            rag._extract_text_from_docx(str(docx_path)) == "Body\nFootnote: Rate x=5."
        )

    def test_deleted_note_is_not_read(self, rag, tmp_path):
        """Track Changes keeps the reference of a deleted footnote."""
        doc = Document()
        _add_notes(doc, "footnote", "Old note.")
        deleted = parse_xml(f'<w:del {nsdecls("w")} w:id="9" w:author="me"/>')
        deleted.append(_note_ref("footnote", 1))
        doc.add_paragraph("Kept.")._p.append(deleted)
        docx_path = tmp_path / "deleted_note.docx"
        doc.save(str(docx_path))

        assert rag._extract_text_from_docx(str(docx_path)) == "Kept."

    def test_sdt_wrapped_table_row_captured(self, rag, tmp_path):
        """A row wrapped in a repeating-section content control is not dropped."""
        doc = Document()
        table = doc.add_table(rows=1, cols=1)
        table.cell(0, 0).text = "PlainRow"
        # Wrap a second row in a w:sdt directly under the table element.
        sdt_row = parse_xml(
            f"<w:sdt {nsdecls('w')}><w:sdtContent>"
            f"<w:tr><w:tc><w:p><w:r><w:t>WRAPPED_ROW</w:t></w:r></w:p></w:tc></w:tr>"
            f"</w:sdtContent></w:sdt>"
        )
        table._tbl.append(sdt_row)
        docx_path = tmp_path / "sdt_row.docx"
        doc.save(str(docx_path))

        text = rag._extract_text_from_docx(str(docx_path))

        assert "PlainRow" in text
        assert "WRAPPED_ROW" in text


# ---------------------------------------------------------------------------
# Tests — Edge Cases / Errors
# ---------------------------------------------------------------------------


class TestDocxErrors:
    """Tests for corrupted / invalid .docx handling."""

    def test_corrupted_file_raises(self, rag, tmp_path):
        """Garbage bytes with a .docx extension raise an actionable ValueError."""
        docx_path = tmp_path / "corrupt.docx"
        docx_path.write_bytes(b"this is not a docx file at all")

        with pytest.raises(ValueError, match="corrupted|not a valid"):
            rag._extract_text_from_docx(str(docx_path))

    def test_error_names_the_file(self, rag, tmp_path):
        """The actionable error names the offending file."""
        docx_path = tmp_path / "broken_report.docx"
        docx_path.write_bytes(b"PK\x03\x04 not really a zip body")

        with pytest.raises(ValueError, match="broken_report.docx"):
            rag._extract_text_from_docx(str(docx_path))

    def test_index_reports_a_damaged_docx_as_corrupted(self, rag, tmp_path):
        """Indexing a damaged .docx says it is corrupted, as a damaged PDF does."""
        docx_path = tmp_path / "corrupt.docx"
        docx_path.write_bytes(b"this is not a docx file at all")

        rag.path_validator.add_allowed_path(str(tmp_path))
        result = rag.index_document(str(docx_path))

        assert result["docx_status"] == "corrupted"
        assert "corrupt.docx" in result["error"]


# ---------------------------------------------------------------------------
# Tests — Dispatcher integration
# ---------------------------------------------------------------------------


class TestDocxDispatcher:
    """Tests for .docx routing through _extract_text_from_file."""

    def test_docx_dispatches_correctly(self, rag, tmp_path):
        """_extract_text_from_file routes .docx to _extract_text_from_docx."""
        docx_path = tmp_path / "dispatch.docx"
        _create_docx(
            docx_path,
            ["Dispatch Test"],
            table=[["Works", "Fine"]],
        )

        text, metadata = rag._extract_text_from_file(str(docx_path))

        assert "Dispatch Test" in text
        assert "Works" in text
        assert "Fine" in text
        # Word has no page concept exposed by python-docx
        assert metadata["num_pages"] is None
