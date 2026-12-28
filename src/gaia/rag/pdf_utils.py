#!/usr/bin/env python3
# Copyright(C) 2024-2025 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
PDF image extraction utilities for multi-modal RAG.

Extracts individual images from PDF pages (not whole page conversion).
"""

import contextlib
import hashlib
import io
from typing import Dict, Iterable, List, Tuple

from gaia.logger import get_logger
from gaia.utils.parsing import PDFIUM_LOCK, password_protected_message

logger = get_logger(__name__)

# pypdf's own cap is 100,000; SEC filings' catalogs pass it. Bounded, because
# each element costs memory on a hostile file.
PDF_MAX_ARRAY_ELEMENTS = 1_000_000


def pdf_parse_limits():
    """pypdf limits for one read, with the array cap raised to PDF_MAX_ARRAY_ELEMENTS.

    pypdf parses lazily, so hold this around every use of the reader, not
    just its construction.
    """
    try:
        from pypdf import apply_configuration  # pylint: disable=import-outside-toplevel
    except ImportError:
        # PyPDF2 has no array cap to raise.
        return contextlib.nullcontext()
    return apply_configuration(array_maximum_element_count=PDF_MAX_ARRAY_ELEMENTS)


# pypdf's own page-tree limits, and the most pages lost groups can add to a document.
_MAX_TREE_ENTRIES = 100_000
_MAX_TREE_DEPTH = 100
_MAX_LOST_PAGES = 10_000


def page_ranges(pages: Iterable[int]) -> str:
    """Ascending page numbers as ranges: ``"3, 5-9"``."""
    runs: List[List[int]] = []
    for page in pages:
        if runs and page == runs[-1][1] + 1:
            runs[-1][1] = page
        else:
            runs.append([page, page])
    return ", ".join(
        str(first) if first == last else f"{first}-{last}" for first, last in runs
    )


def damaged_pages_note(pages: List[int]) -> str:
    """``"Page 23 is damaged and couldn't be read."``"""
    if len(pages) == 1:
        return f"Page {pages[0]} is damaged and couldn't be read."
    return f"Pages {page_ranges(pages)} are damaged and couldn't be read."


def take_out_lost_pages(reader) -> List[int]:
    """Take page entries that can't be read out of *reader*; return their page numbers.

    pypdf skips an entry it can't find, which renumbers every page after it, and
    refuses the whole file over one it can't parse. Afterwards ``reader.pages``
    holds the other pages, in order. Call it before the first use of
    ``reader.pages``, inside :func:`pdf_parse_limits`.
    """
    try:
        from pypdf.errors import (  # pylint: disable=import-outside-toplevel
            LimitReachedError,
        )
        from pypdf.generic import (  # pylint: disable=import-outside-toplevel
            ArrayObject,
            DictionaryObject,
            NameObject,
            NumberObject,
        )
    except ImportError:  # pragma: no cover - PyPDF2 reads its pages as it always did
        return []

    def read(raw):
        """The object behind *raw*, or None when it is missing or can't be parsed."""
        try:
            return None if raw is None else raw.get_object()
        except (LimitReachedError, MemoryError):
            raise
        except Exception as e:  # pylint: disable=broad-exception-caught
            # pypdf raises many types on a damaged object.
            logger.debug("Unreadable object in the page tree: %s", e)
            return None

    seen = 0
    room = _MAX_LOST_PAGES
    unreadable: Dict[int, Tuple[list, set]] = {}

    def readable_pages(node, path) -> List[bool]:
        """One entry per page under *node*: whether its own entry can be read."""
        nonlocal seen, room
        kids = read(node.get("/Kids"))
        slots: List[bool] = []
        lost: List[int] = []
        for index, raw in enumerate(kids):
            seen += 1
            if seen > _MAX_TREE_ENTRIES or len(path) > _MAX_TREE_DEPTH:
                raise LimitReachedError("its page tree is too large")
            kid = read(raw)
            kind = None
            if isinstance(kid, DictionaryObject) and kid:
                if any(kid is above for above in path):
                    continue  # pypdf refuses a page tree that loops
                kind = read(kid.get("/Type"))
                if kind is None:
                    kind = "/Pages" if "/Kids" in kid else "/Page"
            if kind == "/Page":
                slots.append(True)
            elif kind == "/Pages" and isinstance(read(kid.get("/Kids")), ArrayObject):
                slots.extend(readable_pages(kid, [*path, kid]))
            else:
                lost.append(len(slots))
                slots.append(False)
                unreadable.setdefault(id(kids), (kids, set()))[1].add(index)
        count = read(node.get("/Count")) if lost else None
        if not isinstance(count, int) or count < 0:
            return slots
        # /Count says how many pages the lost entries held: none for a dangling
        # one, several for a lost group.
        surplus = min(max(len(slots) - count, 0), len(lost))
        if surplus:
            dropped = set(lost[-surplus:])
            return [slot for at, slot in enumerate(slots) if at not in dropped]
        missing = min(count - len(slots), room)
        if missing > 0:
            room -= missing
            slots[lost[-1] : lost[-1]] = [False] * missing
        return slots

    catalog = getattr(reader, "root_object", None)
    root = (
        read(catalog.get("/Pages")) if isinstance(catalog, DictionaryObject) else None
    )
    if not isinstance(root, DictionaryObject) or not isinstance(
        read(root.get("/Kids")), ArrayObject
    ):
        return []  # reader.pages says what is wrong with the file
    slots = readable_pages(root, [root])
    for kids, gone in unreadable.values():
        kids[:] = [raw for index, raw in enumerate(kids) if index not in gone]
    if unreadable:
        reader.flattened_pages = None
        # pypdf counts an encrypted file's pages from here, not from its page tree.
        root[NameObject("/Count")] = NumberObject(sum(slots))
    return [number for number, slot in enumerate(slots, 1) if not slot]


def check_page_content(page) -> None:
    """Raise ``PdfReadError`` when *page* points at content that isn't there.

    pypdf reads such a page as blank. An absent part of a ``/Contents`` array is
    fine while another part holds content. Same rule as ``PageReader::read`` in
    ``cpp/src/pdf_text.cpp``.
    """
    try:
        from pypdf.errors import (  # pylint: disable=import-outside-toplevel
            PdfReadError,
        )
        from pypdf.generic import (  # pylint: disable=import-outside-toplevel
            ArrayObject,
            IndirectObject,
            NullObject,
            PdfObject,
            StreamObject,
        )
    except ImportError:  # pragma: no cover - PyPDF2 reads its pages as it always did
        return

    source = page.get("/Contents")
    if not isinstance(source, PdfObject) or isinstance(source, NullObject):
        return  # a blank page
    contents = source.get_object()
    if isinstance(contents, StreamObject):
        return
    if not isinstance(contents, ArrayObject):
        raise PdfReadError("its content is missing")
    missing = found = False
    for part in contents:
        piece = part.get_object()
        if piece is None or isinstance(piece, NullObject):
            missing = missing or isinstance(part, IndirectObject)
        elif isinstance(piece, StreamObject):
            found = True
        else:
            raise PdfReadError("part of its content is not page content")
    if missing and not found:
        raise PdfReadError("its content is missing")


def prepare_image_for_vlm(image_bytes: bytes) -> dict:
    """Downscale and re-encode an image as the PNG or JPEG the VLM is sent.

    Returns a dict with ``image_bytes``, ``width``, ``height``, ``format`` and
    ``size_kb``. Raises ``PIL.UnidentifiedImageError`` (an ``OSError``) when
    Pillow cannot decode the bytes.
    """
    from PIL import Image

    return prepare_pil_image_for_vlm(Image.open(io.BytesIO(image_bytes)))


def prepare_pil_image_for_vlm(img) -> dict:
    """:func:`prepare_image_for_vlm` for an already-decoded ``PIL.Image``."""
    from PIL import Image

    # Get dimensions
    width, height = img.size

    # A plain convert("RGB") clips 16-bit samples to 255: the image turns white.
    if img.mode.startswith("I;16"):
        img = img.convert("I").point(lambda v: v * (1 / 257)).convert("L")

    # Convert to RGB if needed
    if img.mode not in ["RGB", "RGBA"]:
        logger.debug(f"Converting {img.mode} to RGB")
        img = img.convert("RGB")

    # Resize if too large
    MAX_DIMENSION = 1600
    if width > MAX_DIMENSION or height > MAX_DIMENSION:
        scale = min(MAX_DIMENSION / width, MAX_DIMENSION / height)
        new_width = int(width * scale)
        new_height = int(height * scale)

        logger.info(f"   Resizing: {width}x{height} → {new_width}x{new_height}")
        img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)

    # Save as optimized PNG
    png_buffer = io.BytesIO()
    img.save(png_buffer, format="PNG", optimize=True, compress_level=6)
    image_bytes = png_buffer.getvalue()
    image_format = "png"

    # Halving a scan to fit makes small print unreadable, so change encoding.
    MAX_PNG_KB = 300
    if len(image_bytes) / 1024 > MAX_PNG_KB:
        logger.info(f"   Re-encoding as JPEG: {len(image_bytes) / 1024:.0f}KB PNG")
        if img.mode == "RGBA":
            background = Image.new("RGB", img.size, "white")
            background.paste(img, mask=img.getchannel("A"))
            img = background
        jpeg_buffer = io.BytesIO()
        img.save(jpeg_buffer, format="JPEG", quality=88, optimize=True)
        image_bytes = jpeg_buffer.getvalue()
        image_format = "jpeg"

    return {
        "image_bytes": image_bytes,
        "width": img.width,
        "height": img.height,
        "format": image_format,
        "size_kb": len(image_bytes) / 1024,
    }


class PdfImageExtractionError(RuntimeError):
    """A page's images could not be extracted.

    ``images`` holds whatever did extract, so a caller can still use the
    partial result while reporting the page as degraded.
    """

    def __init__(self, message: str, page_num: int = 0, images=None):
        self.page_num = page_num
        self.images: List[dict] = list(images or [])
        super().__init__(message)


def _open_pdf_page(pdf_path, page_index: int):
    """Open *pdf_path* with PDFium and return ``(document, page)``.

    The caller holds ``PDFIUM_LOCK`` and closes both before releasing it.
    Raises :class:`PdfImageExtractionError` naming the file and page when
    either cannot be opened.
    """
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(pdf_path)
    except pdfium.PdfiumError as e:
        if "password" in str(e).lower():
            raise PdfImageExtractionError(
                password_protected_message(pdf_path), page_index + 1
            ) from e
        raise PdfImageExtractionError(
            f"could not open {pdf_path} to read page {page_index + 1}: "
            f"{str(e).rstrip('.')}. "
            "The file may be damaged or password-protected; re-save it from a "
            "PDF viewer (or remove the password) and index it again.",
            page_index + 1,
        ) from e
    if not 0 <= page_index < len(pdf):
        pages = len(pdf)
        pdf.close()
        raise PdfImageExtractionError(
            f"page {page_index + 1} is not in {pdf_path} (it has {pages} pages)",
            page_index + 1,
        )
    try:
        return pdf, pdf[page_index]
    except pdfium.PdfiumError as e:
        pdf.close()
        raise PdfImageExtractionError(
            f"could not read page {page_index + 1} of {pdf_path}: {e}",
            page_index + 1,
        ) from e


def extract_images_from_page_pdfium(pdf_path: str, page_num: int) -> List[dict]:
    """Extract the embedded images on one PDF page, ready for the VLM.

    Args:
        pdf_path: Path to PDF file
        page_num: Page number (1-indexed)

    Returns:
        One :func:`prepare_image_for_vlm` dict per distinct image; ``[]`` only
        when the page genuinely has no images.

    Raises:
        FileNotFoundError: *pdf_path* does not exist.
        PdfImageExtractionError: the file or page could not be opened, or an
            image on it could not be decoded. ``images`` carries the ones that
            did decode.
    """
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    failures: List[str] = []
    decoded = []
    with PDFIUM_LOCK:
        pdf, page = _open_pdf_page(pdf_path, page_num - 1)
        try:
            try:
                image_objects = page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE])
                for img_index, obj in enumerate(image_objects, 1):
                    try:
                        bitmap = obj.get_bitmap(render=False)
                        try:
                            # to_pil() shares the bitmap's buffer; copy before closing.
                            decoded.append((img_index, bitmap.to_pil().copy()))
                        finally:
                            bitmap.close()
                    except (pdfium.PdfiumError, ValueError, OSError) as e:
                        failures.append(f"image {img_index}: {e}")
            finally:
                page.close()
        finally:
            pdf.close()

    images: List[dict] = []
    seen = set()
    for img_index, pil in decoded:
        # One image placed twice is one image to the VLM.
        key = (pil.size, pil.mode, hashlib.sha256(pil.tobytes()).digest())
        if key in seen:
            continue
        seen.add(key)
        try:
            image = prepare_pil_image_for_vlm(pil)
        except (ValueError, OSError) as e:
            failures.append(f"image {img_index}: {e}")
            continue
        images.append(image)
        logger.debug(
            f"Extracted image {img_index}: "
            f"{image['width']}x{image['height']}, {image['size_kb']:.1f}KB"
        )

    if failures:
        raise PdfImageExtractionError(
            f"{len(failures)} image(s) on page {page_num} of {pdf_path} could not "
            f"be decoded ({'; '.join(failures)})",
            page_num,
            images,
        )
    return images


class PdfPageInspectionError(RuntimeError):
    """A page's image inventory could not be read (#3551).

    Distinct from "this page has no images". The old code returned ``(False,
    0)`` for both, and that boolean is the only gate on the vision path — so a
    damaged page was silently indexed as blank, indistinguishable from a page
    that genuinely had nothing on it.
    """

    def __init__(self, message: str, page_num: int = 0):
        self.page_num = page_num
        super().__init__(message)


def count_images_in_page(page, page_num: int = 0) -> Tuple[bool, int]:
    """
    Fast check for image presence without extraction.

    Args:
        page: pypdf page object
        page_num: 1-based page number, for the error message

    Returns:
        (has_images: bool, count: int)

    Raises:
        PdfPageInspectionError: the page's resources could not be resolved, so
            whether it has images is unknown. Never reported as "no images" —
            that is the gate on the vision path (#3551).
    """
    count = 0

    try:
        if "/XObject" in page.get("/Resources", {}):
            xobject = page["/Resources"]["/XObject"].get_object()
            for obj_name in xobject:
                obj = xobject[obj_name]
                if obj.get("/Subtype") == "/Image":
                    count += 1
    except Exception as e:  # pylint: disable=broad-except
        raise PdfPageInspectionError(
            f"could not read the image inventory of page {page_num}: {e}",
            page_num,
        ) from e

    return (count > 0, count)
