# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Word (.docx) text extraction shared by RAG indexing and the file read tools."""

import re
import zipfile
import zlib
from pathlib import Path

from gaia.rag.docx_math import MATH_TAGS, equation_text

#: Uncompressed size above which a .docx is refused as a likely zip bomb.
MAX_UNCOMPRESSED_BYTES = 500 * 1024 * 1024

_PAGE_NUMBER = re.compile(
    r"(?:page\s+)?[0-9]{1,4}(?:\s*(?:of|/)\s*[0-9]{1,4})?", re.IGNORECASE
)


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


_PART_ERRORS = (KeyError, zipfile.BadZipFile, zlib.error, EOFError, RuntimeError)


def _relationships(archive, source):
    """Resolve only internal package links, relative to the part that owns them."""
    from docx.opc.constants import RELATIONSHIP_TARGET_MODE as RTM
    from docx.opc.oxml import parse_xml, qn
    from docx.opc.packuri import PackURI

    root = parse_xml(archive.read(source.rels_uri.membername))
    if root.tag != qn("pr:Relationships"):
        raise ValueError("Invalid Word relationships")
    targets = {}
    for rel in root.Relationship_lst:
        if rel.target_mode != RTM.INTERNAL:
            continue
        if not rel.target_ref:
            raise ValueError("Missing Word relationship target")
        target = PackURI.from_rel_ref(source.baseURI, rel.target_ref)
        targets.setdefault(rel.reltype, []).append((rel.rId, target))
    return targets


def _broken_part_links(archive, part):
    """A part's optional relationships and pictures are separate from its text."""
    try:
        archive.getinfo(part.rels_uri.membername)
    except KeyError:
        return False  # Parts without links have no .rels file.
    try:
        for links in _relationships(archive, part).values():
            for _, target in links:
                archive.getinfo(target.membername)
    except _PART_ERRORS + (SyntaxError, ValueError):
        return True
    return False


def _recover_parts(archive, targets, note_kinds):
    """Recover only when a note, header, footer or one of its links is broken."""
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import parse_xml

    parts = {}
    links_by_id = {}
    roots = {}
    broken = False
    for kind, links in targets.items():
        if kind in (RT.HEADER, RT.FOOTER):
            for rid, part in links:
                links_by_id[kind, rid] = part
                if part in roots:
                    continue
                try:
                    roots[part] = parse_xml(archive.read(part.membername))
                except _PART_ERRORS + (SyntaxError, ValueError) as error:
                    broken = True
                    if not isinstance(error, KeyError):
                        roots[part] = None
                else:
                    broken = broken or _broken_part_links(archive, part)
            continue
        if kind not in note_kinds:
            # A missing picture also linked by the body is a document fault.
            for _, target in links:
                archive.getinfo(target.membername)
            continue
        ((_, part),) = links
        try:
            parts[kind] = archive.read(part.membername)
        except _PART_ERRORS as error:
            broken = True
            if not isinstance(error, KeyError):
                parts[kind] = None
        else:
            broken = broken or _broken_part_links(archive, part)
    return (parts, links_by_id, roots) if broken else None


def _page_parts(sections, links_by_id, roots):
    """Follow current section references, including first and even pages."""
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml.ns import qn

    kinds = {
        qn("w:headerReference"): (RT.HEADER, "Header", qn("w:hdr")),
        qn("w:footerReference"): (RT.FOOTER, "Footer", qn("w:ftr")),
    }
    seen = set()
    for section in sections:
        for ref in section:
            if ref.tag not in kinds:
                continue
            kind, label, expected = kinds[ref.tag]
            rid = ref.get(qn("r:id"))
            part = links_by_id.get((kind, rid))
            # Different relationship IDs can point to the same part.
            key = (kind, part, rid if part is None else None)
            if key in seen:
                continue
            seen.add(key)
            if part not in roots:
                yield label, None, "missing"
            elif roots[part] is None or roots[part].tag != expected:
                yield label, None, "damaged"
            else:
                yield label, roots[part], None


def _read_document(stream, archive):
    """Keep a readable body when an optional part cannot be opened."""
    from docx import Document
    from docx.opc.constants import CONTENT_TYPE as CT
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.opc.oxml import parse_xml as parse_manifest
    from docx.opc.packuri import CONTENT_TYPES_URI, PACKAGE_URI
    from docx.oxml import parse_xml
    from docx.oxml.ns import qn

    kinds = (RT.FOOTNOTES, RT.ENDNOTES)
    try:
        doc = Document(stream)
    except _PART_ERRORS + (SyntaxError, AttributeError, TypeError):
        # Document follows every link before returning the body, even pictures
        # in a header. Confirm the damage is confined to optional parts.
        ((_, main),) = _relationships(archive, PACKAGE_URI)[RT.OFFICE_DOCUMENT]
        recovered = _recover_parts(archive, _relationships(archive, main), kinds)
        if recovered is None:
            raise
        parts, links_by_id, roots = recovered
        # Require the same main content type as Document.
        types = parse_manifest(archive.read(CONTENT_TYPES_URI.membername))
        overrides = {o.partname.lower(): o.content_type for o in types.overrides}
        defaults = {d.extension.lower(): d.content_type for d in types.defaults}
        content_type = overrides.get(main.lower(), defaults.get(main.ext.lower()))
        if content_type != CT.WML_DOCUMENT_MAIN:
            raise ValueError("Not a Word document")
        root = parse_xml(archive.read(main.membername))
    else:
        root = doc.element
        parts, links_by_id, roots = {}, {}, {}
        for rel in doc.part.rels.values():
            if rel.is_external:
                continue
            if rel.reltype in kinds:
                parts[rel.reltype] = rel.target_part.blob
            elif rel.reltype in (RT.HEADER, RT.FOOTER):
                part = rel.target_part
                links_by_id[rel.reltype, rel.rId] = part.partname
                roots[part.partname] = getattr(part, "element", None)
    body = root.find(qn("w:body"))
    if root.tag != qn("w:document") or body is None:
        raise ValueError("Missing Word document body")
    return body, _read_notes(parts), links_by_id, roots


def _note_id(element) -> str | None:
    """Compare Word's signed decimal IDs by value without converting unbounded integers."""
    from docx.oxml.ns import qn

    if element.get(qn("w:type"), "normal") != "normal":
        return None
    value = element.get(qn("w:id"), "").strip(" \t\r\n")
    digits = value[1:] if value.startswith(("+", "-")) else value
    if not digits.isascii() or not digits.isdigit():
        return None
    digits = digits.lstrip("0") or "0"
    return "-" + digits if value.startswith("-") and digits != "0" else digits


def _read_notes(parts) -> dict:
    """Read the two kinds independently. A missing key means no file, None a bad one."""
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import parse_xml
    from docx.oxml.ns import qn

    notes = {}
    references = [qn("w:footnoteReference"), qn("w:endnoteReference")]
    for kind, relation in (("footnote", RT.FOOTNOTES), ("endnote", RT.ENDNOTES)):
        tag = qn(f"w:{kind}Reference")
        by_id = {}
        data = parts.get(relation)
        reason = "is missing" if relation not in parts else "is damaged"
        try:
            root = parse_xml(data) if data is not None else None
        except (SyntaxError, ValueError):
            root = None
        if root is not None and root.tag == qn(f"w:{kind}s"):
            # A note must never recursively expand another note.
            for ref in list(root.iter(*references)):
                ref.getparent().remove(ref)
            for note in root.findall(qn(f"w:{kind}")):
                note_id = _note_id(note)
                if note_id is not None:
                    # A second note makes this ID ambiguous, even if written differently.
                    by_id[note_id] = None if note_id in by_id else note
            reason = "doesn't contain it"
        warning = f"[not readable: the file's {kind}s part {reason}]"
        notes[tag] = (kind.capitalize(), by_id, warning)
    return notes


def _load_word(docx_path):
    """Check the whole ZIP before parsing. Keep one stream so file locks surface."""
    file_name = Path(docx_path).name
    try:
        with open(docx_path, "rb") as stream, zipfile.ZipFile(stream) as archive:
            total = sum(info.file_size for info in archive.infolist())
            if total <= MAX_UNCOMPRESSED_BYTES:
                return _read_document(stream, archive)
    except OSError as e:
        raise ValueError(
            f"Could not read Word file: {file_name}\n"
            f"Reason: {e}\n"
            "Check that the path exists and points to a readable .docx file."
        ) from e
    except Exception as e:
        raise WordReadError(
            f"Could not read Word file: {file_name}\nReason: {e}\n{_CORRUPT_HINT}"
        ) from e
    raise ValueError(
        f"Word file too large after decompression: {file_name}\n"
        f"Uncompressed size: {total / (1024*1024):.0f} MB "
        f"(limit: {MAX_UNCOMPRESSED_BYTES / (1024*1024):.0f} MB)\n"
        "The file may be a zip bomb or contain very large embedded media.\n"
        "Suggestions:\n"
        "  1. Remove unnecessary images/media to reduce file size\n"
        "  2. Save as PDF and index the PDF instead"
    )


def extract_docx_text(docx_path: str, *, body_only: bool = False) -> str:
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
    endnotes follow the paragraph that holds or refers to them, with a warning
    there if a note is unreadable. The reader recurses into table cells, nested
    tables and block-level content controls, including repeating rows and cells.

    Unless body_only is set, each referenced header precedes the body once
    and each footer follows it once. Page numbers and unreadable part warnings
    alone do not count as text. Embedded images are omitted.

    Raises:
        ImportError: python-docx is not installed.
        ValueError: the file is missing, unreadable, corrupt, or a zip bomb.
    """
    try:
        from docx.oxml.ns import qn  # pylint: disable=import-outside-toplevel
    except ImportError as e:
        from gaia.agents.install_hints import (  # pylint: disable=import-outside-toplevel
            missing_package_hint,
        )

        raise ImportError(
            "python-docx is required for Word document processing. "
            + missing_package_hint("python-docx")
        ) from e

    body, notes, links_by_id, roots = _load_word(docx_path)

    w_p, w_tbl, w_sdt = qn("w:p"), qn("w:tbl"), qn("w:sdt")
    w_sdt_content, w_custom_xml = qn("w:sdtContent"), qn("w:customXml")
    w_tr, w_tc, w_tr_pr = qn("w:tr"), qn("w:tc"), qn("w:trPr")
    w_t, w_tab = qn("w:t"), qn("w:tab")
    w_ptab, w_hyphen = qn("w:ptab"), qn("w:noBreakHyphen")
    w_br, w_cr = qn("w:br"), qn("w:cr")
    w_del, w_move_from = qn("w:del"), qn("w:moveFrom")
    w_box = qn("w:txbxContent")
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
        label, by_id, warning = notes[ref.tag]
        note_id = _note_id(ref)
        if note_id not in by_id:
            parts.append(f"{label}: {warning}")
            return
        # Emit each note or ambiguity warning only at the first visible reference.
        note = by_id[note_id]
        by_id[note_id] = ()
        if note is None:
            parts.append(f"{label}: [not readable: more than one note has this id]")
            return
        note_parts = []
        for block in note:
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

    def _sections():
        # python-docx's sectPr_lst skips paragraphs inside block wrappers.
        section = qn("w:sectPr")
        path = f"{qn('w:pPr')}/{section}"
        for paragraph in _iter_children(body, w_p):
            yield from paragraph.iterfind(path)
        yield from body.iterfind(section)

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

    parts: list[str] = []
    for child in body:
        _emit(child, parts)
    if body_only:
        return "\n".join(parts)

    has_text = bool(parts)
    headers: list[str] = []
    footers: list[str] = []
    notes.clear()  # Only the main document can reference notes.
    for label, root, problem in _page_parts(_sections(), links_by_id, roots):
        if problem:
            text = f"[not readable: the file's {label.lower()} part is {problem}]"
        else:
            blocks: list[str] = []
            for child in root:
                _emit(child, blocks)
            text = "\n".join(blocks)
            if not has_text:
                has_text = any(
                    line.strip() and not _PAGE_NUMBER.fullmatch(line.strip())
                    for line in text.splitlines()
                )
        if text:
            target = headers if label == "Header" else footers
            target.append(f"{label}: {text}")
    return "\n".join(headers + parts + footers) if has_text else ""
