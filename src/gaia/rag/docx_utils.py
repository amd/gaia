# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Word (.docx) text extraction shared by RAG indexing and the file read tools."""

import zipfile
from pathlib import Path

from gaia.rag.docx_math import MATH_TAGS, equation_text

#: Uncompressed size above which a .docx is refused as a likely zip bomb.
MAX_UNCOMPRESSED_BYTES = 500 * 1024 * 1024


class WordReadError(ValueError):
    """A .docx that is damaged or not a real Word file; ``status`` is its error kind."""

    status = "corrupted"


_CORRUPT_HINT = (
    "The file appears to be corrupted or not a valid .docx file.\n"
    "Suggestions:\n"
    "  1. Re-download or re-export the document\n"
    "  2. Try opening the file in Word to confirm it is readable\n"
    "  3. Save as PDF and index the PDF instead"
)


def _read_notes(doc) -> dict:
    """Map each note reference tag to its label and that kind's notes by id.

    Word stores footnotes and endnotes in parts of their own.
    """
    from docx.oxml import parse_xml  # pylint: disable=import-outside-toplevel
    from docx.oxml.ns import qn  # pylint: disable=import-outside-toplevel

    notes = {}
    references = [qn("w:footnoteReference"), qn("w:endnoteReference")]
    for kind in ("footnote", "endnote"):
        for rel in doc.part.rels.values():
            if not rel.is_external and rel.reltype.endswith(f"/{kind}s"):
                root = parse_xml(rel.target_part.blob)
                # Word has no notes in notes, but a crafted file can have notes
                # that refer to each other without end.
                for ref in list(root.iter(*references)):
                    ref.getparent().remove(ref)
                by_id = {note.get(qn("w:id")): note for note in root}
                notes[qn(f"w:{kind}Reference")] = (kind.capitalize(), by_id)
    return notes


def extract_docx_text(docx_path: str) -> str:
    """Extract the text of a Word (.docx) document in reading order.

    Walks the document body in order so paragraphs and tables stay
    interleaved. Paragraph text is collected by walking the inline tree,
    so runs nested in hyperlinks, **content controls** (``w:sdt`` — the
    fields used by form/template documents), and textboxes are captured —
    not just the direct runs that ``Paragraph.text`` exposes. Equations are
    written on one line (``(a+b)/c``, ``x^2``). Tabs and
    line/page breaks become whitespace so adjacent words don't glue
    together, and the ``mc:Fallback`` (VML) twin of a DrawingML textbox is
    skipped so shape text isn't emitted twice. So is the old place of text
    moved with Track Changes (``w:moveFrom``). Text boxes, footnotes and
    endnotes follow the paragraph that holds or refers to them. Table cells (including
    tables nested in a cell, and rows/cells wrapped in repeating-section
    content controls) and block-level content controls are recursed into.

    Known omissions: header/footer text (separate XML parts, usually
    repeated boilerplate) and embedded images.

    Raises:
        ImportError: python-docx is not installed.
        ValueError: the file is missing, unreadable, corrupt, or a zip bomb.
    """
    file_name = Path(docx_path).name

    try:
        from docx import Document  # pylint: disable=import-outside-toplevel
        from docx.oxml.ns import qn  # pylint: disable=import-outside-toplevel
    except ImportError as e:
        from gaia.agents.install_hints import (  # pylint: disable=import-outside-toplevel
            missing_package_hint,
        )

        raise ImportError(
            "python-docx is required for Word document processing. "
            + missing_package_hint("python-docx")
        ) from e

    # .docx is a ZIP container: check the uncompressed size before parsing.
    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            total_uncompressed = sum(info.file_size for info in zf.infolist())
    except zipfile.BadZipFile as e:
        raise WordReadError(
            f"Could not read Word file: {file_name}\nReason: {e}\n{_CORRUPT_HINT}"
        ) from e
    except OSError as e:
        raise ValueError(
            f"Could not read Word file: {file_name}\n"
            f"Reason: {e}\n"
            "Check that the path exists and points to a readable .docx file."
        ) from e
    if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
        raise ValueError(
            f"Word file too large after decompression: {file_name}\n"
            f"Uncompressed size: {total_uncompressed / (1024*1024):.0f} MB "
            f"(limit: {MAX_UNCOMPRESSED_BYTES / (1024*1024):.0f} MB)\n"
            "The file may be a zip bomb or contain very large embedded media.\n"
            "Suggestions:\n"
            "  1. Remove unnecessary images/media to reduce file size\n"
            "  2. Save as PDF and index the PDF instead"
        )

    try:
        # A stream, not the path: given a path, python-docx's is_zipfile check
        # swallows a lock and reports the file as not a package.
        with open(docx_path, "rb") as stream:
            doc = Document(stream)
        notes = _read_notes(doc)
    except Exception as e:
        raise WordReadError(
            f"Could not read Word file: {file_name}\nReason: {e}\n{_CORRUPT_HINT}"
        ) from e

    w_p, w_tbl, w_sdt = qn("w:p"), qn("w:tbl"), qn("w:sdt")
    w_sdt_content, w_custom_xml = qn("w:sdtContent"), qn("w:customXml")
    w_tr, w_tc, w_tr_pr = qn("w:tr"), qn("w:tc"), qn("w:trPr")
    w_t, w_tab = qn("w:t"), qn("w:tab")
    w_ptab, w_hyphen = qn("w:ptab"), qn("w:noBreakHyphen")
    w_br, w_cr = qn("w:br"), qn("w:cr")
    w_del, w_move_from = qn("w:del"), qn("w:moveFrom")
    w_id, w_box = qn("w:id"), qn("w:txbxContent")
    # ``mc`` (markup-compatibility) isn't in python-docx's prefix map,
    # so qn() can't resolve it — use the namespace URI directly.
    mc_fallback = (
        "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
    )

    def _para_runs(elem, out, after):
        # Walk a paragraph's inline tree in document order, translating
        # leaf elements to text. Descends through runs, hyperlinks,
        # and inline content controls (w:sdt) so their
        # text is captured — but skips ``mc:Fallback`` (the VML twin of
        # a DrawingML textbox) and ``w:moveFrom`` (where moved text used
        # to be) so their text is not emitted twice, and ``w:del`` (deleted
        # text). Text boxes and references to notes are collected in
        # ``after``: they have paragraphs of their own.
        for child in elem:
            tag = child.tag
            if tag == w_t:
                out.append(child.text or "")
            elif tag in (w_tab, w_ptab):
                out.append("\t")
            elif tag == w_hyphen:
                out.append("-")
            elif tag in (w_br, w_cr):
                out.append("\n")
            elif tag in MATH_TAGS:
                out.append(equation_text(child))
            elif tag == w_box or tag in notes:
                after.append(child)
            elif tag in (mc_fallback, w_del, w_move_from):
                continue
            else:
                _para_runs(child, out, after)

    def _paragraph_text(p_elem, after):
        out = []
        _para_runs(p_elem, out, after)
        return "".join(out).strip()

    def _emit_note(ref, parts):
        label, by_id = notes[ref.tag]
        note_parts = []
        # Each note has one reference, so it is read once, whatever the file says.
        for block in by_id.pop(ref.get(w_id), ()):
            _emit(block, note_parts)
        # On one line, so that it stays apart from the text and in its table row.
        text = " ".join(" ".join(note_parts).split())
        if text:
            parts.append(f"{label}: {text}")

    def _iter_children(elem, wanted):
        # Yield direct ``wanted`` children, transparently descending
        # through w:sdt wrappers (repeating-section / row / cell content
        # controls keep their rows and cells inside w:sdtContent).
        for child in elem:
            if child.tag == wanted:
                yield child
            elif child.tag == w_sdt:
                content = child.find(w_sdt_content)
                if content is not None:
                    yield from _iter_children(content, wanted)
            elif child.tag == w_custom_xml:
                yield from _iter_children(child, wanted)

    def _emit(elem, parts):
        # Recursively walk a block element in document order, appending
        # text fragments. Unknown tags (section props, etc.) are skipped.
        if elem.tag == w_p:
            after = []
            para_text = _paragraph_text(elem, after)
            if para_text:
                parts.append(para_text)
            for item in after:
                if item.tag == w_box:
                    for block in item:
                        _emit(block, parts)
                else:
                    _emit_note(item, parts)
        elif elem.tag == w_tbl:
            for row in _iter_children(elem, w_tr):
                if row.find(f"{w_tr_pr}/{w_del}") is not None:
                    continue
                cells = []
                for cell in _iter_children(row, w_tc):
                    cell_parts = []
                    for cell_child in cell:
                        _emit(cell_child, cell_parts)
                    # On one line: a line break would end the row.
                    cells.append(" ".join(" ".join(cell_parts).split()))
                if any(cells):
                    parts.append(" | ".join(cells))
        elif elem.tag == w_sdt:
            # Block-level content control — descend into its content.
            content = elem.find(w_sdt_content)
            if content is not None:
                for sdt_child in content:
                    _emit(sdt_child, parts)
        elif elem.tag == w_custom_xml:
            for block in elem:
                _emit(block, parts)

    parts = []
    for child in doc.element.body:
        _emit(child, parts)
    return "\n".join(parts)
