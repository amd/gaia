#!/usr/bin/env python3
# Copyright(C) 2024-2025 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
PDF image extraction utilities for multi-modal RAG.

Extracts individual images from PDF pages (not whole page conversion).
"""

import base64
import contextlib
import functools
import hashlib
import io
import re
import zlib
from typing import Dict, Iterable, List, Optional, Tuple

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


def damaged_pages_note(pages: Iterable[int], partly_read: Iterable[int] = ()) -> str:
    """``"Page 23 is damaged and couldn't be read."``, then the *partly_read* pages."""
    notes = []
    for numbers, what in (
        (list(pages), "couldn't be read"),
        (list(partly_read), "only partly read"),
    ):
        if numbers:
            subject = "Page" if len(numbers) == 1 else "Pages"
            verb = "is" if len(numbers) == 1 else "are"
            notes.append(f"{subject} {page_ranges(numbers)} {verb} damaged and {what}.")
    return " ".join(notes)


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


_PDF_WHITESPACE = b"\x00\t\n\x0c\r "
_HEX_DIGITS = b"0123456789abcdefABCDEF"

# A stream that ends in this many zeros was never fully saved to the disk.
_ZEROED_TAIL = bytes(16)

# The header of a last, uncompressed deflate block of 8 bytes.
_LAST_BLOCK = b"\x01\x08\x00\xf7\xff"

# How a filter's data ended. Same rule as ``enum class Ending`` in cpp/src/pdf_text.cpp.
_MARKED = "marked"  # it reached the end marker, so nothing is missing
_UNMARKED = "unmarked"  # it ran out between two pieces; only the marker is missing
_DAMAGED = "damaged"  # it could not be decoded to its end


def _inflate(data: bytes) -> Tuple[bytes, str]:
    from pypdf import get_configuration  # pylint: disable=import-outside-toplevel
    from pypdf.errors import (  # pylint: disable=import-outside-toplevel
        LimitReachedError,
    )

    if not data.strip(b"\t\n\x0c\r "):
        return b"", _UNMARKED
    limit = get_configuration().zlib_maximum_output_length
    wrapped = data[0] & 0x0F == 8 and int.from_bytes(data[:2], "big") % 31 == 0
    body = data[2:] if wrapped else data
    if len(data) < 2 or not body:
        return b"", _DAMAGED
    decoder = zlib.decompressobj(-zlib.MAX_WBITS)
    out = bytearray()

    def feed(piece: bytes) -> None:
        room = limit - len(out) + 1 if limit else 0
        out.extend(decoder.decompress(piece, room))
        if limit and len(out) > limit:
            raise LimitReachedError(f"decompressed data is over {limit} bytes")

    try:
        feed(body)
    except zlib.error:
        # An error discards what that call decoded, so close in on the bad byte.
        decoder = zlib.decompressobj(-zlib.MAX_WBITS)
        out.clear()
        at, step = 0, 4096
        while step:
            before = decoder.copy()
            try:
                feed(body[at : at + step])
                at += step
            except zlib.error:
                decoder = before
                step //= 8
        return bytes(out), _DAMAGED
    if not decoder.eof:
        # A last block added here comes back whole only if no block was cut.
        probe = decoder.copy()
        try:
            complete = probe.decompress(_LAST_BLOCK + b"complete") == b"complete"
        except zlib.error:
            complete = False
        return bytes(out), _UNMARKED if complete else _DAMAGED
    checksum = int.from_bytes(decoder.unused_data[:4], "big")
    if wrapped and len(decoder.unused_data) >= 4 and checksum:
        # Flipped bits often decode to the end; only the checksum tells.
        if checksum != zlib.adler32(out):
            return bytes(out), _DAMAGED
    return bytes(out), _MARKED


def _ascii85(data: bytes) -> Tuple[bytes, str]:
    data = data.translate(None, _PDF_WHITESPACE)
    if data.startswith(b"<~"):
        data = data[2:]
    body, marker, rest = data.partition(b"~")
    ending = _UNMARKED
    if marker:
        ending = _MARKED if rest in (b"", b">") else _DAMAGED
    good = re.match(rb"(?:z|[!-u]{5})*[!-u]{0,4}", body).group()
    if len(good) < len(body):
        ending = _DAMAGED
    # A group over 2**32 is damage too; the groups before it are not.
    groups = re.findall(rb"z|[!-u]{1,5}", good)
    out = bytearray()
    for group in groups:
        try:
            out += base64.a85decode(group)
        except ValueError:
            return bytes(out), _DAMAGED
    return bytes(out), ending


def _ascii_hex(data: bytes) -> Tuple[bytes, str]:
    body, marker, rest = data.partition(b">")
    digits = body.translate(None, _PDF_WHITESPACE)
    clean = bytes(c for c in digits if c in _HEX_DIGITS)
    ending = _MARKED if marker else _UNMARKED
    if len(clean) < len(digits) or rest.strip(_PDF_WHITESPACE):
        ending = _DAMAGED
    return bytes.fromhex((clean + b"0" * (len(clean) % 2)).decode("ascii")), ending


def _lzw(data: bytes, early: bool) -> Tuple[bytes, str]:
    from pypdf import get_configuration  # pylint: disable=import-outside-toplevel
    from pypdf.errors import (  # pylint: disable=import-outside-toplevel
        LimitReachedError,
    )

    limit = get_configuration().lzw_maximum_output_length
    start = [bytes([n]) for n in range(256)] + [b"", b""]
    table, width, previous = list(start), 9, b""
    out = bytearray()
    held = bits = 0
    for byte in data:
        held = (held << 8 | byte) & 0xFFFFFF
        bits += 8
        if bits < width:
            continue
        bits -= width
        code = held >> bits & (1 << width) - 1
        if code == 256:
            table, width, previous = list(start), 9, b""
            continue
        if code == 257:
            return bytes(out), _MARKED
        if code < len(table):
            entry = table[code]
        elif code == len(table) and previous:
            entry = previous + previous[:1]
        else:
            return bytes(out), _DAMAGED
        out += entry
        if len(out) > limit:
            raise LimitReachedError(f"decompressed data is over {limit} bytes")
        if previous and len(table) < 4096:
            table.append(previous + entry[:1])
        previous = entry
        width = min(max((len(table) + early).bit_length(), 9), 12)
    return bytes(out), _UNMARKED


def _run_length(data: bytes) -> Tuple[bytes, str]:
    out = bytearray()
    at = 0
    while at < len(data):
        length = data[at]
        if length == 128:
            return bytes(out), _MARKED
        end = at + 2 + (length if length < 128 else 0)
        if end > len(data):
            if not data[at:].strip(_PDF_WHITESPACE):
                break
            return bytes(out + (data[at + 1 :] if length < 128 else b"")), _DAMAGED
        piece = data[at + 1 : end]
        out += piece if length < 128 else piece * (257 - length)
        at = end
    return bytes(out), _UNMARKED


def _decode_filter(name: str, data: bytes, params) -> Tuple[bytes, str]:
    """*data* through one filter, as far as it decodes, and how it ended."""
    if name in ("/FlateDecode", "/Fl"):
        return _inflate(data)
    if name in ("/LZWDecode", "/LZW"):
        return _lzw(data, params.get("/EarlyChange", 1) != 0)
    if name in ("/ASCII85Decode", "/A85"):
        return _ascii85(data)
    if name in ("/ASCIIHexDecode", "/AHx"):
        return _ascii_hex(data)
    if name in ("/RunLengthDecode", "/RL"):
        return _run_length(data)
    if name == "/Crypt":
        return data, _UNMARKED  # pypdf has already decrypted an encrypted file
    return b"", _DAMAGED  # an image codec: no text inside


def _undo_predictor(data: bytes, params) -> Tuple[bytes, bool]:
    """The whole rows of *data*, with a PNG predictor taken off, and if one is bad."""
    from pypdf.filters import (  # pylint: disable=import-outside-toplevel
        FlateDecode,
    )

    if params.get("/Predictor", 1) < 10:
        return data, False
    bits = params.get("/Colors", 1) * params.get("/BitsPerComponent", 8)
    row = (params.get("/Columns", 1) * bits + 7) // 8 + 1
    end = len(data) - len(data) % row
    good = next((at for at in range(0, end, row) if data[at] > 4), end)
    rows = FlateDecode.decode(zlib.compress(data[:good]), params) if good else b""
    return rows, good < end


def _recover(stream) -> Tuple[bytes, bool]:
    """*stream*'s data as far as it decodes, and whether some of it is lost."""

    def listed(key):
        value = stream.get(key)
        value = None if value is None else value.get_object()
        return list(value) if isinstance(value, list) else [value]

    names = [n.get_object() for n in listed("/Filter") if n is not None]
    all_params = listed("/DecodeParms")
    data = stream._data  # pylint: disable=protected-access
    lost = data.endswith(_ZEROED_TAIL)
    for index, name in enumerate(names):
        params = all_params[index] if index < len(all_params) else None
        params = None if params is None else params.get_object()
        # Indexing follows a reference; ``get`` does not.
        params = (
            type(params)({key: params[key] for key in params})
            if isinstance(params, dict)
            else {}
        )
        data, ending = _decode_filter(name, data, params)
        # Data that reached its own end marker is whole, whatever followed it.
        if ending != _UNMARKED:
            lost = ending == _DAMAGED
        if name in ("/FlateDecode", "/Fl", "/LZWDecode", "/LZW"):
            data, bad_row = _undo_predictor(data, params)
            lost = lost or bad_row
    return data, lost


def _whole_operators(data: bytes) -> bytes:
    """Keep complete drawing commands, even if a final operand is cut short."""
    from pypdf.generic import (  # pylint: disable=import-outside-toplevel
        ContentStream,
    )

    # A space can be inside a string. Trying successively shorter byte prefixes
    # can therefore discard a complete text command after that space.
    content = ContentStream(None, None)
    content.set_data(data)
    try:
        complete = content.operations
    except MemoryError:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # pypdf appends each finished command before reading the next operand.
        # A corrupt tail can even exceed the length limit for a single operator.
        # Keep only what the parser already accepted, without retrying the tail.
        logger.debug("Damaged page content ends inside a command: %s", exc)
        complete = content._operations  # pylint: disable=protected-access
    # Discard the unparsed tail, including operands without an operator.
    content.operations = complete
    return content.get_data()


@functools.lru_cache(maxsize=None)
def _cut_stream_type():
    """The stand-in for a damaged stream's data."""
    from pypdf.generic import (  # pylint: disable=import-outside-toplevel
        DecodedStreamObject,
    )

    class CutStream(DecodedStreamObject):
        """What decoded of a damaged stream."""

        limit_message: Optional[str] = None

    return CutStream


def _repair_stream(stream, *, is_content: bool = True) -> bool:
    """Make pypdf read *stream* as far as it decodes. True when some of it is lost."""
    from pypdf.generic import (  # pylint: disable=import-outside-toplevel
        DecodedStreamObject,
        EncodedStreamObject,
    )

    cut_type = _cut_stream_type()
    if not isinstance(stream, EncodedStreamObject):
        if isinstance(stream, cut_type):
            return True
        if not _recover(stream)[1]:
            return False
        if is_content:
            stream.set_data(_whole_operators(stream.get_data()))
        stream.__class__ = cut_type
        return True
    if stream.decoded_self is None:
        data, lost = _recover(stream)
        if lost and is_content:
            data = _whole_operators(data)
        decoded = cut_type() if lost else DecodedStreamObject()
        decoded.set_data(data)
        stream.decoded_self = decoded
    return isinstance(stream.decoded_self, cut_type)


def _entry(parent, key):
    """The dictionary under *key* of *parent*, or None."""
    from pypdf.errors import (  # pylint: disable=import-outside-toplevel
        LimitReachedError,
    )
    from pypdf.generic import (  # pylint: disable=import-outside-toplevel
        DictionaryObject,
    )

    try:
        value = parent.get(key) if isinstance(parent, DictionaryObject) else None
        value = None if value is None else value.get_object()
    except (LimitReachedError, MemoryError):
        raise
    except Exception as e:  # pylint: disable=broad-exception-caught
        # pypdf meets the same object, and says so, if the page draws it.
        logger.debug("Unreadable page resource %s: %s", key, e)
        return None
    return value if isinstance(value, DictionaryObject) else None


def _repair_resource(stream, *, is_content: bool) -> bool:
    """:func:`_repair_stream` for a form or a character map.

    One that can't be decoded at all reads as empty, and costs the page no other text.
    """
    from pypdf.errors import (  # pylint: disable=import-outside-toplevel
        LimitReachedError,
    )

    try:
        return _repair_stream(stream, is_content=is_content)
    except MemoryError:
        raise
    except LimitReachedError as exc:
        # pypdf loads even unused fonts and catches exceptions inside forms.
        # Save the limit with the resource until the page actually uses it.
        cut = _cut_stream_type()()
        cut.limit_message = str(exc)
    except Exception as e:  # pylint: disable=broad-exception-caught
        logger.debug("Undecodable page resource: %s", e)
        cut = _cut_stream_type()()
    cut.set_data(b"")
    stream.decoded_self = cut
    return True


def _damaged_fonts(resources) -> Dict[str, Optional[str]]:
    """Unreadable font maps by name, with the limit message if one was exceeded."""
    from pypdf.generic import (  # pylint: disable=import-outside-toplevel
        StreamObject,
    )

    # pypdf reads no character map from ``/Encoding``, so damage there loses nothing more.
    fonts = _entry(resources, "/Font")
    maps = {name: _entry(_entry(fonts, name), "/ToUnicode") for name in fonts or {}}
    return {
        name: getattr(cmap.decoded_self, "limit_message", None)
        for name, cmap in maps.items()
        if isinstance(cmap, StreamObject) and _repair_resource(cmap, is_content=False)
    }


def _form(resources, name):
    """The form *name* draws, or None when it is a picture or isn't there."""
    from pypdf.generic import (  # pylint: disable=import-outside-toplevel
        StreamObject,
    )

    form = _entry(_entry(resources, "/XObject"), name)
    is_form = isinstance(form, StreamObject) and form.get("/Subtype") == "/Form"
    return form if is_form else None


class PageDamage:
    """What damage cost a page's text, complete once its text is extracted."""

    def __init__(self, page, lost: Optional[str] = None):
        #: Why some text may be missing; None while nothing is.
        self.lost = lost
        self._limit_message: Optional[str] = None
        # The resources in effect, and their damaged fonts: the page's, then each open form's.
        self._scopes: List[tuple] = [self._scope(page)]

    @staticmethod
    def _scope(owner) -> tuple:
        resources = None if owner is None else _entry(owner, "/Resources")
        return resources, _damaged_fonts(resources) if resources is not None else {}

    def _note(self, limit: Optional[str], damage: str) -> None:
        if limit is not None:
            self._limit_message = limit
        else:
            self.lost = self.lost or damage

    def before_operator(self, operator: bytes, operands) -> None:
        """Note what the page is about to use, and repair a form it draws."""
        resources, damaged_fonts = self._scopes[-1]
        if operator == b"Tf" and operands and str(operands[0]) in damaged_fonts:
            self._note(
                damaged_fonts[str(operands[0])],
                "the character map of a font it uses is damaged",
            )
        elif operator == b"Do":
            form = _form(resources, operands[0]) if resources and operands else None
            if form is not None and _repair_resource(form, is_content=True):
                self._note(
                    getattr(form.decoded_self, "limit_message", None),
                    "some of its content can't be decoded",
                )
            self._scopes.append(self._scope(form))

    def check_limits(self) -> None:
        """Report limits outside the visitor, where a nested form cannot hide them."""
        if self._limit_message is not None:
            from pypdf.errors import (  # pylint: disable=import-outside-toplevel
                LimitReachedError,
            )

            raise LimitReachedError(self._limit_message)

    def after_operator(self, operator: bytes) -> None:
        """Leave the form that :meth:`before_operator` entered."""
        if operator == b"Do":
            self._scopes.pop()


def lists_damage(page) -> bool:
    """Whether *page*, or a form it could draw, is damaged. Extracts no text."""
    if check_page_content(page).lost:
        return True
    queue, seen = [_entry(page, "/Resources")], set()
    while queue:
        resources = queue.pop()
        if resources is None or id(resources) in seen:
            continue
        seen.add(id(resources))
        if _damaged_fonts(resources):
            return True
        for name in _entry(resources, "/XObject") or {}:
            form = _form(resources, name)
            if form is not None:
                if _repair_resource(form, is_content=True):
                    return True
                queue.append(_entry(form, "/Resources"))
    return False


def check_page_content(page) -> PageDamage:
    """Find what *page* lost to damage, and make pypdf read the rest.

    pypdf reads content that isn't there, or that won't decode, as blank, and
    gives up on a page whose content stops partway. Raises ``PdfReadError`` when
    none of the page's content is there. An absent part of a ``/Contents`` array
    is fine while another part holds content. What the page draws from a form is
    checked as the text is extracted, by the :class:`PageDamage` returned. Same rule as ``PageReader`` in
    ``cpp/src/pdf_text.cpp``. Call it inside :func:`pdf_parse_limits`.
    """
    try:
        from pypdf.errors import (  # pylint: disable=import-outside-toplevel
            LimitReachedError,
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
        return PageDamage(None)

    source = page.get("/Contents")
    if not isinstance(source, PdfObject) or isinstance(source, NullObject):
        return PageDamage(page)  # a blank page
    contents = source.get_object()
    if not isinstance(contents, (ArrayObject, StreamObject)):
        raise PdfReadError("its content is missing")
    why = None
    pieces = []
    if isinstance(contents, StreamObject):
        pieces.append(contents)
    else:
        missing = False
        unreadable = []
        for index, part in enumerate(contents):
            try:
                piece = part.get_object()
            except (LimitReachedError, MemoryError):
                raise
            except Exception as e:  # pylint: disable=broad-exception-caught
                # pypdf raises many types on a damaged object.
                why = why or str(e)
                unreadable.append(index)
                continue
            if piece is None or isinstance(piece, NullObject):
                missing = missing or isinstance(part, IndirectObject)
            elif isinstance(piece, StreamObject):
                pieces.append(piece)
            else:
                why = why or "part of its content is not page content"
        if missing and not pieces:
            raise PdfReadError("its content is missing")
        for index in reversed(unreadable):
            del contents[index]
    if any([_repair_stream(piece) for piece in pieces]):
        why = why or "some of its content can't be decoded"
    return PageDamage(page, why)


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
