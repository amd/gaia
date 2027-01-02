#!/usr/bin/env python3
# Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
GAIA RAG SDK - Simple PDF document retrieval and Q&A
"""

import codecs
import contextlib
import errno
import hashlib
import hmac
import io
import json
import math
import os
import re
import secrets
import threading
import time
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple

import numpy as np

try:
    from pypdf import PdfReader
except ImportError:
    try:
        from PyPDF2 import PdfReader
    except ImportError:
        PdfReader = None

# RAG embeds via Lemonade (self.embedder.embeddings); never sentence-transformers.

from gaia import config as gaia_config
from gaia.chat.sdk import AgentConfig, AgentSDK
from gaia.credential_shapes import redact_config_secrets
from gaia.daemon.broker_client import LeaseWaitCancelled
from gaia.llm.lemonade_client import (
    DEFAULT_EMBEDDING_MODEL,
    EMBED_MAX_CHARS,
    EMBEDDER_LLAMACPP_ARGS,
    EMBEDDER_MODELS,
    EMBEDDER_UBATCH_TOKENS,
    RERANK_QUERY_MAX_CHARS,
    RERANKER_LLAMACPP_ARGS,
    model_load_id,
    resident_vision_model,
    resolve_default_vision_model,
    resolve_lemonade_base_url,
    resolve_local_chat_model,
    vision_off_reason,
)
from gaia.llm.local_model import downloaded_on_this_pc, runs_on_this_pc
from gaia.llm.vlm_client import VisionAnswerCutOffError, VLMExtractionError
from gaia.logger import get_logger
from gaia.rag import cache_json
from gaia.rag.arabic_text import extract_pdf_page_text, normalize_arabic_pdf_text
from gaia.rag.docx_utils import WordReadError
from gaia.rag.extraction_worker import OFFLOADABLE_EXTENSIONS
from gaia.rag.html_utils import HTML_EXTENSIONS, extract_html_text
from gaia.rag.normalize import search_form
from gaia.rag.pdf_tables import looks_tabular, tables_as_rows
from gaia.rag.pdf_utils import (
    check_page_content,
    damaged_pages_note,
    lists_damage,
    pdf_parse_limits,
    take_out_lost_pages,
)
from gaia.rag.text_units import (
    SENTENCE_BREAK,
    estimate_tokens,
    join_pieces,
    last_tokens,
)
from gaia.security import PathValidator
from gaia.utils.document_formats import (
    CODE_EXTENSIONS,
    FOLDER_INDEX_EXTENSIONS,
    SETTINGS_EXTENSIONS,
    TEXT_DOCUMENT_EXTENSIONS,
    UNSUPPORTED_DOCUMENTS,
    unsupported_document_message,
)
from gaia.utils.file_lock import (
    FileLockError,
    FileLockTimeout,
    file_lock,
    held_by_another_program,
    lock_dir_unwritable,
    write_bytes_atomic,
    write_text_atomic,
)
from gaia.utils.image_alpha import flatten_transparency
from gaia.utils.image_formats import IMAGE_EXTENSIONS
from gaia.utils.parsing import one_line, password_protected_message
from gaia.utils.text_decoding import TRIED_ENCODINGS, decode_text
from gaia.utils.vector_index import METRIC_L2, FlatIndex
from gaia.utils.xlsx_formulas import (
    UncalculatedFormula,
    is_uncalculated,
    uncalculated_formula,
)

#: Raise when settings files hide more: indexes built with less are rebuilt.
_SETTINGS_MASK = 2

#: Raise a format's number when its reader's text changes: older indexes are rebuilt.
_READER_VERSIONS = {".docx": 4, ".pdf": 1, ".pptx": 1, ".xlsx": 2}

_TEXT_BOM_ENCODINGS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


def folder_index_skip_reason(file_path) -> Optional[str]:
    """Why a folder walk should skip *file_path*, or None when it is indexable."""
    path = Path(file_path)
    ext = path.suffix.lower()
    if ext in FOLDER_INDEX_EXTENSIONS:
        return None
    if ext in UNSUPPORTED_DOCUMENTS:
        return unsupported_document_message(path.name, ext)
    if ext == ".env":
        return (
            ".env files usually hold secrets and are not indexed from a folder; "
            "index the file on its own if it is safe to."
        )
    if ext in IMAGE_EXTENSIONS:
        return (
            f"{ext} images are read by the vision model and are not indexed "
            "from a folder; index the image file on its own."
        )
    if not ext:
        return "no file extension, so the document type is unknown"
    return f"{ext} files are not a supported document type"


# --- PDF extraction errors ---------------------------------------------------
# These inherit from ValueError so existing `except ValueError` blocks in
# callers (and the index_document error path) keep working, while allowing
# callers that care to distinguish the specific failure mode.


class PDFExtractionError(ValueError):
    """Base class for PDF extraction failures with actionable messages."""

    #: Short stable status code (e.g. "encrypted", "corrupted", "empty")
    #: suitable for surfacing in document metadata / telemetry.
    status: str = "unreadable"


class EncryptedPDFError(PDFExtractionError):
    """Raised when a PDF is password-protected and cannot be decrypted."""

    status = "encrypted"


class CorruptedPDFError(PDFExtractionError):
    """Raised when a PDF is malformed, truncated, or otherwise unreadable."""

    status = "corrupted"


class EmptyPDFError(PDFExtractionError):
    """Raised when a PDF parses successfully but contains no extractable text.

    Typical causes: scanned image-only PDFs (no OCR layer), or documents
    where all pages are blank / contain only non-text glyphs.
    """

    status = "empty"


class ImageExtractionError(ValueError):
    """Raised when an image file cannot be read into text, with a remedy."""


class VisionModelFailedError(ValueError):
    """The vision model kept failing before it read any image in the document."""

    error_type = "vision_model_failed"


# A vision model that fails this many images with none read is broken, not unlucky.
VISION_FAILURE_LIMIT = 2
# Stop rereading a saved PDF when a model that can read some pictures keeps
# missing others. A complete outage must not use up a retry.
_PDF_PARTIAL_READ_LIMIT = 3


class _VisionAttempts:
    """Stops reading a document's images once the vision model looks broken."""

    def __init__(self, file_name: str, model: Optional[str]):
        self.file_name = file_name
        self.model = model
        self.reads = 0
        self.failures = 0

    def record_read(self) -> None:
        self.reads += 1

    def record_failure(self, error: Exception) -> None:
        """Count a failed image; raise once the model has failed with nothing read."""
        if getattr(error, "image_num", 1) > 1 or isinstance(
            error, VisionAnswerCutOffError
        ):
            # The page's earlier images were read before this one failed, or the
            # model answered and only ran out of tokens on this one.
            self.reads += 1
        self.failures += 1
        if self.reads == 0 and self.failures >= VISION_FAILURE_LIMIT:
            raise VisionModelFailedError(
                f"Could not read the images in {self.file_name}: the vision model "
                f"{self.model} failed {self.failures} times in a row without "
                "reading any of them.\n"
                f"Last error: {error}\n"
                "Check Lemonade's log for errors from that model, fix it or "
                "restart Lemonade, then index this file again."
            ) from error


# Each page is one VLM call (seconds to tens of seconds), so a fax-sized TIFF is
# fine and a 500-page archive is a mistake to stop early.
MAX_IMAGE_PAGES = 50
# Past this much text a page's images are logos and photos, not its content.
IMAGE_PAGE_TEXT_LIMIT = 200


def _flatten_for_vlm(img):
    """Upright, opaque copy of *img*: EXIF rotation applied, alpha on white.

    Image files only. PDF-embedded images are shown as the PDF places them, so
    the PDF path must not rotate them by their own EXIF tag.
    """
    from PIL import ImageOps  # pylint: disable=import-outside-toplevel

    return flatten_transparency(ImageOps.exif_transpose(img))


def _image_pages_for_vlm(img, file_name: str) -> list:
    """The prepared VLM inputs for an opened image file, one per page."""
    from PIL import ImageSequence  # pylint: disable=import-outside-toplevel

    from gaia.rag.pdf_utils import (  # pylint: disable=import-outside-toplevel
        prepare_pil_image_for_vlm,
    )

    if img.format != "TIFF":
        return [prepare_pil_image_for_vlm(_flatten_for_vlm(img))]

    page_count = getattr(img, "n_frames", 1)
    if page_count > MAX_IMAGE_PAGES:
        raise ImageExtractionError(
            f"Cannot index image {file_name}: it has {page_count} pages, and GAIA "
            f"reads at most {MAX_IMAGE_PAGES} pages from one image file.\n"
            "Split the TIFF into smaller files and index each one."
        )
    return [
        prepare_pil_image_for_vlm(_flatten_for_vlm(frame))
        for frame in ImageSequence.Iterator(img)
    ]


class SpreadsheetReadError(ValueError):
    """An Excel workbook that can't be read; ``status`` is its error kind."""

    def __init__(self, message: str, status: str):
        super().__init__(message)
        self.status = status

    def __reduce__(self):
        return (type(self), (str(self), self.status))


class PresentationReadError(ValueError):
    """A .pptx that is damaged or not a real presentation."""

    status = "corrupted"


# Legacy .xls and password-protected .xlsx are both OLE2 compound files.
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# Bounds on what one .xlsx may unpack to: openpyxl holds every cell in memory,
# and a few KB of zip can declare gigabytes of sheet XML.
XLSX_MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
XLSX_MAX_ROWS = 500_000
XLSX_MAX_CELLS = 2_000_000

_XLSX_SHEET_PART = re.compile(r"xl/worksheets/[^/]+\.xml")


def _workbook_too_large(name: str, what: str) -> SpreadsheetReadError:
    return SpreadsheetReadError(
        f"Could not index {name}: it is too large to read safely ({what}). "
        "Split it into smaller workbooks, or save a copy with only the sheets "
        "you need, then index that.",
        "workbook_too_large",
    )


def _check_xlsx_size(xlsx_path: str, name: str) -> bool:
    """Refuse a workbook whose unpacked size, rows or cells pass the caps.

    Returns whether any formula in it has no saved result.

    Reads the zip's own size headers and streams the sheet XML, so nothing is
    held in memory. zipfile never unpacks a member past its declared size, so
    the declared sizes bound what the full read can unpack.

    Raises:
        SpreadsheetReadError: ``workbook_too_large`` past a cap.
        zipfile.BadZipFile: The file is not a zip.
        xml.etree.ElementTree.ParseError: A sheet is not valid XML.
    """
    from xml.etree.ElementTree import (  # pylint: disable=import-outside-toplevel
        iterparse,
    )

    with zipfile.ZipFile(xlsx_path) as zf:
        members = zf.infolist()
        unpacked = sum(m.file_size for m in members)
        if unpacked > XLSX_MAX_UNCOMPRESSED_BYTES:
            raise _workbook_too_large(
                name,
                f"{unpacked / 1024 / 1024:,.0f} MB unpacked, over the "
                f"{XLSX_MAX_UNCOMPRESSED_BYTES // (1024 * 1024)} MB limit",
            )
        rows = cells = 0
        uncalculated = False
        for member in members:
            if not _XLSX_SHEET_PART.fullmatch(member.filename):
                continue
            with zf.open(member) as sheet:
                for _event, element in iterparse(sheet):
                    tag = element.tag.rsplit("}", 1)[-1]
                    if tag == "c":
                        cells += 1
                        uncalculated = uncalculated or is_uncalculated(element)
                        if cells > XLSX_MAX_CELLS:
                            raise _workbook_too_large(
                                name, f"over {XLSX_MAX_CELLS:,} cells"
                            )
                    elif tag == "row":
                        rows += 1
                        if rows > XLSX_MAX_ROWS:
                            raise _workbook_too_large(
                                name, f"over {XLSX_MAX_ROWS:,} rows"
                            )
                        element.clear()
    return uncalculated


def _missing_package_hint(*packages: str) -> str:
    from gaia.agents.install_hints import (  # pylint: disable=import-outside-toplevel
        missing_package_hint,
    )

    return missing_package_hint(*packages)


def _is_connection_failure(exc: BaseException) -> bool:
    """Whether *exc*, or anything it was raised from, is a failed connection."""
    import requests  # pylint: disable=import-outside-toplevel

    from gaia.llm.providers.lemonade import (  # pylint: disable=import-outside-toplevel
        CONNECTION_FAILURE_RE,
    )

    seen = set()
    current: Optional[BaseException] = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(
            current,
            (ConnectionError, requests.exceptions.ConnectionError),
        ) or CONNECTION_FAILURE_RE.search(str(current)):
            return True
        current = current.__cause__ or current.__context__
    return False


class IndexingStopped(Exception):
    """Raised from an ``index_document`` callback to stop indexing.

    It leaves ``index_document`` as raised: the document is not indexed, and
    any cache it had is kept.
    """


def _stop_behind(error: BaseException) -> Optional[Exception]:
    """The stop *error* was raised from, if any.

    A stop (:class:`IndexingStopped`, or :class:`LeaseWaitCancelled` from a
    cancelled model-slot wait) can be wrapped by the client on the way out.
    """
    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        if isinstance(current, (IndexingStopped, LeaseWaitCancelled)):
            return current
        seen.add(id(current))
        current = _next_in_chain(current)
    return None


def _next_in_chain(error: BaseException) -> Optional[BaseException]:
    """The exception Python's traceback shows *error* as raised from or during."""
    if error.__cause__ is not None:
        return error.__cause__
    if error.__suppress_context__:
        return None
    return error.__context__


def name_file_for_user(text: str, file_path: str, display_name: str) -> str:
    """Replace every spelling of *file_path* in *text* with *display_name*.

    Indexing often runs on a private copy of the user's file; this keeps the
    copy's path and name out of messages the user reads.
    """
    path = Path(file_path)
    spellings = {str(file_path), str(path), path.as_posix(), os.path.realpath(path)}
    for spelling in sorted(spellings, key=len, reverse=True):
        text = text.replace(spelling, display_name)
    # Any other spelling of the copy's folder (8.3 names, a symlinked temp dir).
    return re.sub(
        r"(?:[^\s'\"()]*[\\/])?" + re.escape(path.name), lambda _m: display_name, text
    )


# The running index_document's ``heartbeat`` on this thread, called once per
# extracted page, so a long extraction shows progress and can be stopped.
_HEARTBEAT = threading.local()


def _beat() -> None:
    heartbeat = getattr(_HEARTBEAT, "fn", None)
    if heartbeat is not None:
        heartbeat()


def _is_read_timeout(exc: BaseException) -> bool:
    """Whether *exc*, or anything it was raised from, is a read timeout."""
    import requests  # pylint: disable=import-outside-toplevel

    seen = set()
    current: Optional[BaseException] = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, requests.exceptions.ReadTimeout):
            return True
        current = current.__cause__ or current.__context__
    return False


# _merge_page_texts writes a second [Page N] header for a slide's pictures.
# A converted deck can also have a separate speaker-notes appendix.
_CAPTIONS = re.compile(
    r"^\[Page (\d+)\]\n\*\*Content Extracted from Images:\*\*\n.*?"
    r"(?=^\[Page \d+\](?:\n| \*\*Speaker Notes:\*\*)|\Z)",
    re.MULTILINE | re.DOTALL,
)


def _caption_blocks(text: str) -> Dict[str, str]:
    return {m[1]: m[0].rstrip() for m in _CAPTIONS.finditer(text)}


def _captions_after_lost_pages(
    saved: Dict[str, str], lost: set, total: int
) -> Dict[str, str]:
    """Captions saved by the PDF reader before version 1, under today's numbers.

    That reader skipped a lost page, so every later page had a lower number.
    """
    kept = [page for page in range(1, total + 1) if page not in lost]
    return {
        str(page): saved[str(old)].replace(f"[Page {old}]", f"[Page {page}]")
        for old, page in enumerate(kept, 1)
        if str(old) in saved
    }


def _picture_numbers(block: str) -> set:
    return set(re.findall(r"^\[Page \d+\] ### 🖼️ IMAGE (\d+)$", block, re.MULTILINE))


def _gained_captions(saved: Dict[str, str], text: str) -> bool:
    """A partial retry may add pictures, but must keep every previous one."""
    if not saved:
        return False
    captions = _caption_blocks(text)
    before = {page: _picture_numbers(block) for page, block in saved.items()}
    after = {page: _picture_numbers(block) for page, block in captions.items()}
    return before != after and all(
        numbers and numbers <= after.get(page, set())
        for page, numbers in before.items()
    )


def _pdf_retries_exhausted(metadata: dict) -> bool:
    return metadata.get("pdf_partial_reads", 0) >= _PDF_PARTIAL_READ_LIMIT


def _count_partial_pdf_read(saved: dict, fresh: dict) -> None:
    """Carry a partial read with whichever copy stays searchable."""
    # A complete pass may find no words in any photo. Only a model error
    # alongside new text is a partial read.
    if fresh.get("vision_errors") and fresh.get("vlm_pages"):
        count = saved.get("pdf_partial_reads", 0) + 1
        saved["pdf_partial_reads"] = fresh["pdf_partial_reads"] = count
        if _pdf_retries_exhausted(saved) and not saved.get("unread_image_pages"):
            saved["unread_image_pages"] = fresh["vision_errors"] - fresh.get(
                "restored_image_pages", 0
            )


def _missing_image_text(results: list, expected: int) -> bool:
    """A successful model response can still contain an empty caption."""
    return len(results) != expected or any(not item["text"].strip() for item in results)


def _cut_off_error(results: list) -> Optional[Exception]:
    """Why a picture among *results* was not read, if one was cut off."""
    return next((item["error"] for item in results if "error" in item), None)


def _vision_record(extracted: Dict[str, Any]) -> Dict[str, Any]:
    """What the cache keeps about reading images, so a later load can redo them."""
    return {
        key: extracted[key]
        for key in (
            "vlm_checked",
            "vlm_available",
            "unread_image_pages",
            "failed_image_pages",
            "vision_errors",
            "restored_image_pages",
            "only_unsupported_vectors",
        )
        if key in extracted
    }


class _ImagesReadableNow(Exception):
    """A cached document left image text unread, and the vision model is up now."""


class _EmbedderWarmingUp(Exception):
    """The embedder answered with no vectors: it is still loading."""


class _EmbedderSwapLock:
    """Embedding requests share the embedder; reloading it waits for them all.

    Every ``RAGSDK`` in this process (one per upload, one per chat) unloads and
    reloads the embedder on its first embed. Without this, that swap dropped
    the requests other instances had in flight. A waiting reload also holds
    back new requests, so it is not starved by a busy chat.
    """

    def __init__(self):
        self._cond = threading.Condition()
        self._requests = 0
        self._swapping = False
        self._swaps_waiting = 0

    @contextlib.contextmanager
    def request(self):
        with self._cond:
            self._cond.wait_for(lambda: not self._swapping and not self._swaps_waiting)
            self._requests += 1
        try:
            yield
        finally:
            with self._cond:
                self._requests -= 1
                self._cond.notify_all()

    @contextlib.contextmanager
    def swap(self):
        with self._cond:
            self._swaps_waiting += 1
            self._cond.wait_for(lambda: not self._swapping and not self._requests)
            self._swaps_waiting -= 1
            self._swapping = True
        try:
            yield
        finally:
            with self._cond:
                self._swapping = False
                self._cond.notify_all()


_EMBEDDER_SWAP = _EmbedderSwapLock()

#: How long after the last document is embedded the embedder is reloaded.
#: llama.cpp grows a buffer of about 1 MiB of host RAM per token of the longest
#: input and keeps it until the process is replaced (0.7 GB after one document).
EMBEDDER_RELEASE_DELAY_S = 20.0


CLI_EMBEDDER_DOWNLOAD_HINT = (
    f"Run `gaia init --download-model {DEFAULT_EMBEDDING_MODEL}`."
)


class _MissingEmbedderError(RuntimeError):
    """The server answered but didn't list the requested model as downloaded."""


def _require_downloaded_embedder(client: Any, model: str) -> None:
    """Check the same server that will embed the document, before any model swap."""
    catalog = client.list_models(show_all=True)
    # /unload and /embeddings use the configured id, but /load may add
    # user. for a registered model. Check both before disturbing either.
    targets = dict.fromkeys((model, model_load_id(model)))
    if not all(downloaded_on_this_pc(name, catalog=catalog) for name in targets):
        # Setup knows how to register the default embedder, but an SDK
        # caller's base_url can point at a different server than setup uses.
        hint = "Download it in that server's Model Manager."
        if model in EMBEDDER_MODELS and client.base_url == resolve_lemonade_base_url():
            hint = CLI_EMBEDDER_DOWNLOAD_HINT
        raise _MissingEmbedderError(
            f"The embedding model {model} isn't downloaded on this Lemonade server. "
            f"{hint}"
        )
    if not all(runs_on_this_pc(name, catalog=catalog) for name in targets):
        raise RuntimeError(
            "Lemonade can't confirm it runs locally. Choose a downloaded local "
            "embedding model for document search."
        )


class _EmbedderRelease:
    """Reloads the embedder once indexing has gone quiet, freeing what it grew.

    One reload follows a run of documents, however many were indexed.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._timer: Optional[threading.Timer] = None

    def cancel(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

    def schedule(self, client: Any, model: str, log: Any) -> None:
        timer = threading.Timer(
            EMBEDDER_RELEASE_DELAY_S, self.release, args=(client, model, log)
        )
        timer.daemon = True
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = timer
        timer.start()

    @staticmethod
    def release(client: Any, model: str, log: Any) -> None:
        from gaia.daemon.broker_client import model_lease

        try:
            _require_downloaded_embedder(client, model)
            with model_lease(model, priority="background"), _EMBEDDER_SWAP.swap():
                client.unload_model(model, ignore_if_not_loaded=True)
                client.load_model(model, llamacpp_args=EMBEDDER_LLAMACPP_ARGS)
        except Exception as e:  # pylint: disable=broad-exception-caught
            # A timer thread has no caller to raise to.
            log.warning(
                f"Could not reload the embedding model {model} to free the memory "
                f"indexing used ({e}). It keeps that memory until the next "
                "document is indexed or GAIA restarts."
            )
            return
        log.info(f"Reloaded the embedding model {model} to free indexing memory")


_EMBEDDER_RELEASE = _EmbedderRelease()


class EmbeddingUnavailableError(RuntimeError):
    """The embedding model could not run, so nothing was embedded or searched.

    ``unreachable`` is True when Lemonade Server itself could not be reached,
    as opposed to the server answering with an error. ``busy`` is True when
    the server was reached but did not answer in time — the hardware it runs
    on is shared with other work. ``missing`` means the model must be
    downloaded on the server before a retry can work.
    """

    def __init__(self, model: str, cause: BaseException):
        self.model = model
        self.missing = isinstance(cause, _MissingEmbedderError)
        self.unreachable = _is_connection_failure(cause)
        self.busy = not self.unreachable and _is_read_timeout(cause)
        if self.missing:
            super().__init__(str(cause))
            return
        if self.unreachable:
            what = (
                f"Lemonade Server is not reachable, so the embedding model "
                f"{model} could not run"
            )
        elif self.busy:
            what = (
                f"The embedding model {model} did not answer within "
                f"{EMBED_BATCH_TIMEOUT_S}s; the GPU or CPU it runs on is likely "
                "busy with another model or app"
            )
        else:
            what = f"The embedding model {model} failed"
        super().__init__(f"{what}: {cause}")


_CACHE_LOCK_NAME = "rag-cache"

#: A file written this close to when its stat was taken may be rewritten
#: within the same timestamp tick, so that stat alone is not trusted.
_RACY_STAT_NS = 2_000_000_000


def _cache_lock_target(cache_path: str) -> Path:
    """Every chunk cache in one directory shares one lock (``rag-cache.lock``)."""
    return Path(cache_path).parent / _CACHE_LOCK_NAME


# Letter ranges -> script name for document_scripts(); first match wins.
_SCRIPT_RANGES = (
    (
        "Arabic",
        (
            (0x0600, 0x06FF),
            (0x0750, 0x077F),
            (0x08A0, 0x08FF),
            (0xFB50, 0xFDFF),
            (0xFE70, 0xFEFF),
        ),
    ),
    ("Hebrew", ((0x0590, 0x05FF),)),
    ("Cyrillic", ((0x0400, 0x04FF),)),
    ("Devanagari", ((0x0900, 0x097F),)),
    ("CJK", ((0x3040, 0x30FF), (0x4E00, 0x9FFF), (0xAC00, 0xD7AF))),
)


def _script_of(ch: str) -> Optional[str]:
    """The script of a letter, "Latin" for ASCII/Latin letters, None for the rest."""
    if not ch.isalpha():
        return None
    code = ord(ch)
    if code < 0x0250:
        return "Latin"
    for name, ranges in _SCRIPT_RANGES:
        if any(lo <= code <= hi for lo, hi in ranges):
            return name
    return None


def text_scripts(text: str) -> List[str]:
    """Writing systems that make up at least 10% of ``text``'s letters, largest first."""
    counts: Dict[str, int] = {}
    for ch in text:
        script = _script_of(ch)
        if script:
            counts[script] = counts.get(script, 0) + 1
    total = sum(counts.values())
    return sorted(
        (name for name, n in counts.items() if n / total >= 0.1),
        key=lambda name: -counts[name],
    )


# Files the RAG cache writes: signed chunk caches, their sidecar signatures,
# saved vectors, and extracted-text markdown. clear_cache() deletes nothing else.
_CACHE_OWNED_FILE = re.compile(
    r"^(?:[0-9a-f]{16}_[0-9a-f]{32}|[0-9a-f]{64}_notfound)(?:_[0-9a-f]{8})?"
    r"\.json(?:\.(?:sig|image-retry))?$"
    r"|_extracted\.md$"
    r"|^vectors_[0-9a-f]{24}\.npy$"
)


#: Chunks embedded between two progress reports during indexing.
PROGRESS_SLICE_CHUNKS = 250

#: Chunks sent in one ``/embeddings`` request.
EMBED_BATCH_SIZE = 25
#: How long one batch may wait for the embedder. It is sent once: resending a
#: timed-out batch queues the same work again on hardware too busy to finish it.
EMBED_BATCH_TIMEOUT_S = 300
#: Seconds between "still waiting" reports while a batch is outstanding.
EMBED_WAIT_REPORT_S = 15
#: Tries for a batch the embedder answers with no vectors (still loading).
EMBED_WARMUP_ATTEMPTS = 3
EMBED_WARMUP_PAUSE_S = 2
#: Lemonade catalog reranker named when none is downloaded.
_SUGGESTED_RERANKER = "bge-reranker-v2-m3-GGUF"
#: llama-server's error when an input is longer than the loaded ubatch.
_RERANK_BATCH_TOO_SMALL = "increase the physical batch size"

# Windows' sharing and lock violations: another program has the file open.
_SHARING_WINERRORS = frozenset({32, 33})


def _open_state(file_path: str) -> Optional[str]:
    """Why *file_path* can't be opened for reading now, or None when it can."""
    try:
        with open(file_path, "rb"):
            return None
    except FileNotFoundError:
        return "missing"
    except PermissionError as e:
        if getattr(e, "winerror", None) in _SHARING_WINERRORS:
            return "locked"
        return "denied"
    except OSError:
        return "unreadable"


def _split_at_whitespace(text: str, max_chars: int) -> List[str]:
    """Split *text* into pieces of at most *max_chars*, dropping nothing but whitespace.

    Breaks at the last newline, else the last space, in the back half of each
    window; a run with neither is cut at exactly *max_chars*.
    """
    if max_chars < 1:
        raise ValueError(f"max_chars must be at least 1, got {max_chars}")
    floor = max(1, max_chars // 2)
    pieces = []
    rest = text.strip()
    while len(rest) > max_chars:
        window = rest[: max_chars + 1]
        cut = window.rfind("\n")
        if cut < floor:
            cut = window.rfind(" ")
        if cut < floor:
            cut = max_chars
        piece = rest[:cut].strip()
        if piece:
            pieces.append(piece)
        rest = rest[cut:].strip()
    if rest:
        pieces.append(rest)
    return pieces


def split_for_embedding(text: str, max_chars: int = EMBED_MAX_CHARS) -> List[str]:
    """Split *text* into pieces whose embedded form is at most *max_chars* long.

    The embedder reads :func:`search_form`, which a ligature such as U+FDFA
    lengthens, so a piece that grows past the limit is cut finer.
    """
    fitted = []
    for piece in _split_at_whitespace(text, max_chars):
        size = max_chars
        parts = [piece]
        while size > 1 and any(len(search_form(p)) > max_chars for p in parts):
            size = max(1, size * 3 // 4)
            parts = _split_at_whitespace(piece, size)
        fitted.extend(parts)
    return fitted


def default_rag_cache_dir() -> str:
    """Absolute default RAG cache directory: ``<GAIA_CONFIG_DIR>/cache/rag``."""
    return str(Path(gaia_config.GAIA_CONFIG_DIR).absolute() / "cache" / "rag")


def _vectors_file_name(embedding_model: str, chunks: List[str]) -> str:
    """``vectors_<digest>.npy`` for *chunks* embedded by *embedding_model*."""
    digest = hashlib.sha256(embedding_model.encode("utf-8"))
    for chunk in chunks:
        digest.update(b"\x1e" + search_form(chunk).encode("utf-8"))
    return f"vectors_{digest.hexdigest()[:24]}.npy"


def forget_cached_document(
    file_hash: str,
    embedding_models: Iterable[str],
    cache_dir: Optional[str] = None,
) -> List[Path]:
    """Delete the RAG cache files made from a document's bytes.

    *file_hash* is the document's SHA-256 hex digest. Its extracted text, its
    chunk caches (under any path and chunking) and the vectors
    *embedding_models* made of those chunks are removed. Returns the removed
    paths.

    Raises:
        ValueError: When *file_hash* is not a SHA-256 hex digest.
        OSError: When a cache file cannot be read or removed.
    """
    if not re.fullmatch(r"[0-9a-f]{64}", file_hash or ""):
        raise ValueError(f"not a SHA-256 hex digest: {file_hash!r}")
    folder = Path(cache_dir or default_rag_cache_dir())
    if not folder.is_dir():
        return []
    content = file_hash[:32]
    owned = re.compile(
        rf"^[0-9a-f]{{16}}_{content}(?:_[0-9a-f]{{8}})?\.json(?:\.(?:sig|image-retry))?$"
        rf"|^[0-9a-f]{{16}}_{content}_extracted\.md$"
    )
    removed: List[Path] = []
    with file_lock(folder / _CACHE_LOCK_NAME):
        entries = sorted(e for e in folder.iterdir() if owned.match(e.name))
        vectors = set()
        for entry in entries:
            if entry.suffix != ".json" or entry.is_symlink():
                continue
            chunks = cache_json.load(entry.read_bytes()).get("chunks", [])
            for model in embedding_models:
                vectors.add(folder / _vectors_file_name(model, chunks))
        for path in [*entries, *sorted(vectors)]:
            if path.is_symlink() or path.is_file():
                path.unlink()
                removed.append(path)
    return removed


@dataclass
class JsonLoaderConfig:
    """Index each object of a JSON array as its own record.

    Every chunk of a record starts with that record's ``metadata_fields`` as
    ``key: value`` lines, so a retrieved chunk carries its citation.
    """

    #: Fields whose values are the searchable text, in order.
    content_fields: List[str]
    #: Fields copied onto every chunk of the record (id, title, url, ...).
    metadata_fields: List[str] = field(default_factory=list)
    #: Dotted path to the array of records; "" means the file is the array.
    document_array_path: str = ""

    def __post_init__(self):
        if isinstance(self.content_fields, str) or not self.content_fields:
            raise ValueError(
                "JsonLoaderConfig.content_fields must be a non-empty list of "
                "field names, e.g. ['bodyText', 'summary']."
            )
        if isinstance(self.metadata_fields, str):
            raise ValueError(
                "JsonLoaderConfig.metadata_fields must be a list of field names."
            )


_JSON_RECORD_MARKER = re.compile(r"^=== JSON record \d+ ===\n", re.MULTILINE)
# Any content line that is exactly a marker, the last line included.
_JSON_MARKER_LINE = re.compile(r"^(?==== JSON record \d+ ===$)", re.MULTILINE)

_CSV_HEADER_PREFIX = "Columns: "
#: Longest text the sentence splitter runs over in one call.
_SENTENCE_SCAN_MAX_CHARS = 200_000


# Accents, variation selectors, skin tones and the zero-width joiner: they
# belong to the character before them. chunking.cpp keeps the same list.
_JOINS_PREVIOUS = re.compile(
    "[\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u200d\u20d0-\u20ff"
    "\ufe00-\ufe0f\ufe20-\ufe2f\U0001f3fb-\U0001f3ff]"
)


class _Glued(str):
    """A piece cut off the one before it with no space between them."""


def _cut_long_line(text: str, max_chars: int) -> List[str]:
    """``text`` cut into stripped parts of at most ``max_chars``.

    Each cut is in the back half of its window: at whitespace, else after
    punctuation (a minified file has no spaces), else between two characters.
    Walks offsets instead of re-slicing the remainder, so a multi-megabyte
    line costs one pass. A part with no space before it is :class:`_Glued`.
    ``cutLongLine`` in chunking.cpp makes the same cuts.
    """
    parts = []

    def add(start: int, end: int) -> None:
        part = text[start:end].strip()
        if part:
            spaced = not parts or text[start].isspace() or text[start - 1].isspace()
            parts.append(part if spaced else _Glued(part))

    start, end_of_text = 0, len(text)
    while end_of_text - start > max_chars:
        end = start + max_chars
        floor = start + max(1, max_chars // 2)
        cut = max(text.rfind(c, floor, end + 1) for c in " \t\n\v\f\r")
        if cut == -1:
            cut = max(text.rfind(c, floor, end) for c in ",;}]>") + 1
        if cut == 0:
            cut = end
            while cut > floor and (
                _JOINS_PREVIOUS.match(text, cut) or text[cut - 1] == "\u200d"
            ):
                cut -= 1
            if cut == floor:
                cut = end
        add(start, cut)
        start = cut
    add(start, end_of_text)
    return parts


def _json_to_text_lines(obj, indent: int = 0) -> List[str]:
    """Render parsed JSON as indented ``key: value`` lines."""
    lines = []
    prefix = "  " * indent
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(value, (dict, list)):
                lines.append(f"{prefix}{key}:")
                lines.extend(_json_to_text_lines(value, indent + 1))
            else:
                lines.append(f"{prefix}{key}: {value}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            if isinstance(item, (dict, list)):
                lines.append(f"{prefix}Item {i + 1}:")
                lines.extend(_json_to_text_lines(item, indent + 1))
            else:
                lines.append(f"{prefix}- {item}")
    else:
        lines.append(f"{prefix}{obj}")
    return lines


def _json_value_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (dict, list)):
        return "\n".join(_json_to_text_lines(value)).strip()
    return str(value)


def _json_metadata_value(value) -> str:
    """One-line form of a metadata value; a newline would end the header."""
    if isinstance(value, list):
        value = ", ".join(_json_value_text(v) for v in value)
    elif isinstance(value, dict):
        value = json.dumps(value, ensure_ascii=False)
    return " ".join(_json_value_text(value).split())


def _json_records(data, loader: JsonLoaderConfig, source: str) -> List[dict]:
    """The record array *loader* points at inside *data*."""
    node = data
    walked = []
    for key in [k for k in loader.document_array_path.split(".") if k]:
        if not isinstance(node, dict) or key not in node:
            where = ".".join(walked) or "the top level"
            found = sorted(node) if isinstance(node, dict) else type(node).__name__
            raise ValueError(
                f"document_array_path '{loader.document_array_path}' not found in "
                f"{source}: no key '{key}' at {where} (found: {found}). Fix "
                "JsonLoaderConfig.document_array_path."
            )
        node = node[key]
        walked.append(key)
    if not isinstance(node, list):
        where = loader.document_array_path or "the top level"
        raise ValueError(
            f"{source}: expected an array of records at {where}, found "
            f"{type(node).__name__}. Set JsonLoaderConfig.document_array_path "
            "to the array that holds the records."
        )
    for i, record in enumerate(node):
        if not isinstance(record, dict):
            raise ValueError(
                f"{source}: record {i + 1} is a {type(record).__name__}, not an "
                "object; JsonLoaderConfig needs an array of objects."
            )
    return node


@dataclass
class RAGConfig:
    """Configuration for RAG SDK."""

    # The PC's default from setup: a small PC never downloads Gemma.
    model: str = field(default_factory=resolve_local_chat_model)
    max_tokens: int = 1024
    chunk_size: int = 500
    chunk_overlap: int = 100  # Increased to 20% overlap for better context preservation
    max_chunks: int = 5  # Increased to retrieve more context
    embedding_model: str = DEFAULT_EMBEDDING_MODEL  # Lemonade GGUF embedding model
    cache_dir: str = field(default_factory=default_rag_cache_dir)
    show_stats: bool = False
    use_local_llm: bool = True
    # Lemonade API URL; None resolves at use (LEMONADE_BASE_URL, else GAIA's own).
    base_url: Optional[str] = None
    # Memory management settings
    max_indexed_files: int = 100  # Maximum number of files to keep indexed
    max_total_chunks: int = 10000  # Maximum total chunks across all files
    enable_lru_eviction: bool = (
        True  # Enable automatic eviction of least recently used documents
    )
    # File size limits (prevent OOM)
    max_file_size_mb: int = 100  # Maximum file size in MB (default: 100MB)
    warn_file_size_mb: int = 50  # Warn if file exceeds this size (default: 50MB)
    # LLM-based chunking
    use_llm_chunking: bool = (
        False  # Enable LLM-based intelligent chunking (requires LLM client)
    )
    # VLM settings (enabled if available, errors out if model can't be loaded)
    # None while chat runs on an NPU model that reads no images: images are then not read.
    vlm_model: Optional[str] = field(default_factory=resolve_default_vision_model)
    # False skips image text extraction even when the VLM is installed
    use_vlm: bool = True
    # Optional second-stage retrieval: off unless set, never downloads a reranker.
    enable_reranking: bool = False
    reranking_model: Optional[str] = None
    reranking_candidate_multiplier: int = 3
    reranking_timeout: int = 30
    # Security settings
    allowed_paths: Optional[List[str]] = None
    # Index each object of a JSON array as its own record (None: whole file)
    json_loader: Optional[JsonLoaderConfig] = None


@dataclass
class RAGResponse:
    """Response from RAG operations with enhanced metadata."""

    text: str
    chunks: Optional[List[str]] = None
    chunk_scores: Optional[List[float]] = None
    stats: Optional[Dict[str, Any]] = None
    # Enhanced metadata
    source_files: Optional[List[str]] = None  # List of source files for each chunk
    chunk_metadata: Optional[List[Dict[str, Any]]] = None  # Detailed metadata per chunk
    query_metadata: Optional[Dict[str, Any]] = None  # Query-level metadata


def _same_file(a: str, b: str) -> bool:
    """Whether *a* and *b* name one file, however spelled.

    Case, 8.3 short names, UNC and extended-length paths all name the same file.
    A file that no longer exists is compared by its normalised real path.
    """
    try:
        return os.path.samefile(a, b)
    except (OSError, ValueError):
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(
            os.path.realpath(b)
        )


def _locked_cause(
    error: Optional[BaseException], file_path: str
) -> Optional[PermissionError]:
    """The lock on *file_path* in *error*'s chain, if any.

    Parsers wrap the OS error they hit, so the chain is walked the way Python
    prints it. A lock that names another file (a temp or cache file) is not
    this document's; a read error carries no filename, an open names the file.
    """
    seen = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, PermissionError) and held_by_another_program(error):
            name = error.filename
            if name is None or _same_file(os.fsdecode(name), file_path):
                return error
        seen.add(id(error))
        error = _next_in_chain(error)
    return None


class RAGSDK:
    """
    Simple RAG SDK for document Q&A (PDF, TXT, MD, RST, LOG, CSV, JSON, XLSX,
    HTML, and more) following GAIA patterns.

    Example usage:
        ```python
        from gaia.rag.sdk import RAGSDK, RAGConfig

        # Initialize
        config = RAGConfig(show_stats=True)
        rag = RAGSDK(config)

        # Index document
        rag.index_document("document.pdf")

        # Query
        response = rag.query("What are the key features?")
        print(response.text)
        ```
    """

    def __init__(
        self,
        config: Optional[RAGConfig] = None,
        path_validator: Optional[PathValidator] = None,
    ):
        """Initialize RAG SDK.

        Args:
            config: RAG settings; defaults to ``RAGConfig()``.
            path_validator: The host's validator, shared so a path the user
                grants mid-session is readable here too. Defaults to one built
                from ``config.allowed_paths``.
        """
        self.config = config or RAGConfig()
        self.log = get_logger(__name__)
        if self.config.chunk_size * 4 > EMBED_MAX_CHARS:
            self.log.warning(
                f"chunk_size={self.config.chunk_size} asks for ~"
                f"{self.config.chunk_size * 4}-char chunks, but the embedder takes "
                f"at most {EMBED_MAX_CHARS} chars, so chunks are capped there "
                f"(~{EMBED_MAX_CHARS // 4} tokens). Set chunk_size <= "
                f"{EMBED_MAX_CHARS // 4} to silence this."
            )

        # Check dependencies
        self._check_dependencies()

        # Initialize components
        self._hmac_key: Optional[bytes] = None  # Lazy-loaded, cached for session
        self.embedder = None
        self.llm_client = None
        self.use_lemonade_embeddings = False
        # Set by a host to read and chunk documents elsewhere (see
        # gaia.rag.extraction_worker); None reads them on this thread.
        self.extraction_runner: Optional[Callable[..., tuple]] = None
        self._embedding_cache = None  # content-keyed query-embed cache (lazy)
        self._reranking_model: Optional[str] = None
        self._reranking_checked = False
        self.index = None
        self.chunks = []
        self.indexed_files = set()

        # Per-file indexing: maps file paths to their chunk indices
        # This enables efficient per-file searches
        self.file_to_chunk_indices = {}  # {file_path: [chunk_idx1, chunk_idx2, ...]}
        self._scripts_cache = {}  # {file_path: ((first_idx,), n_chunks), scripts)}
        self._words_cache = {}  # {file_path: ((first_idx,), n_chunks), words)}
        self.chunk_to_file = {}  # {chunk_idx: file_path} for reverse lookup

        # Per-file vector indices and embeddings (CACHED for performance)
        self.file_indices = {}  # {file_path: FlatIndex}
        self.file_embeddings = {}  # {file_path: numpy.array}

        # Per-file metadata (for /dump command and stats)
        self.file_metadata = (
            {}
        )  # {file_path: {'full_text': str, 'num_pages': int, 'vlm_pages': int, ...}}

        # LRU tracking for memory management
        # Uses a monotonic counter (not time.time()) to guarantee strict ordering
        # even on platforms with coarse clock resolution (e.g. ~15ms on Windows).
        self._access_counter = 0
        self.file_access_times = {}  # {file_path: monotonic access counter}
        self.file_index_times = {}  # {file_path: index_time (wall clock for display)}
        # {file_path: _content_key of the bytes that were indexed}
        self.file_content_keys = {}
        # {file_path: (_stat_key, ns it was taken)} of those same bytes
        self.file_stat_keys = {}
        # A load pushed a document out to fit under max_total_chunks.
        self._evicted_for_size = False
        self._state_lock = threading.RLock()

        # Keep the original profile protected if a caller later changes directories.
        self._config_dir = Path(gaia_config.GAIA_CONFIG_DIR).absolute()
        self._gaia_home = gaia_config.gaia_home().absolute()
        os.makedirs(self.config.cache_dir, exist_ok=True)

        # Initialize chat SDK for LLM responses
        chat_config = AgentConfig(
            model=self.config.model,
            max_tokens=self.config.max_tokens,
            show_stats=self.config.show_stats,
            use_local_llm=self.config.use_local_llm,
            base_url=self.config.base_url,
        )
        self.chat = AgentSDK(chat_config)

        if path_validator is None:
            path_validator = PathValidator(self.config.allowed_paths)
        self.path_validator = path_validator

        self.log.debug("RAG SDK initialized")

    def _check_dependencies(self):
        """Check if required dependencies are available."""
        if PdfReader is None:
            from gaia.agents.install_hints import (  # pylint: disable=import-outside-toplevel
                missing_extra_hint,
            )

            raise ImportError(
                "\n❌ Error: Missing required RAG dependencies: pypdf (or PyPDF2)\n\n"
                f"{missing_extra_hint('rag')}\n"
            )

    def _log_read_failure(
        self, error: BaseException, file_path: str, message: str
    ) -> None:
        """A warning for a lock, which the caller may retry; *message* otherwise."""
        locked = _locked_cause(error, file_path)
        if locked is not None:
            self.log.warning(
                f"Could not read {file_path}: another program may have it locked, "
                f"or it is not readable: {locked}"
            )
        else:
            self.log.error(message)

    def _vision_off(self) -> str:
        """Why images aren't read while ``vlm_model`` is None."""
        return vision_off_reason(getattr(self.config, "base_url", None))

    def _read_images_remedy(self, lead: str) -> str:
        """How to get images read: a download, or why it can't happen on the NPU."""
        if self.config.vlm_model is None:
            return f"{lead}images aren't read here: {self._vision_off()}"
        return (
            f"{lead}enable VLM image extraction by downloading "
            f"{self.config.vlm_model} in Lemonade"
        )

    def _vision_unavailable(self, vlm_available: bool) -> bool:
        """Images were meant to be read, but the vision model couldn't be reached."""
        return (
            not vlm_available
            and self.config.use_vlm
            and self.config.vlm_model is not None
        )

    def _unread_images_note(
        self,
        pages: int,
        *,
        repair_failed: bool = False,
        retries_exhausted: bool = False,
    ) -> str:
        """Tell the user which images went unread and how to get them read."""
        if retries_exhausted and not repair_failed:
            return (
                f"Images on {pages} page(s) could not be read after repeated attempts. "
                "The saved text is still available. Index a fresh export of the PDF "
                "to try again."
            )
        if repair_failed:
            return (
                f"Images on {pages} page(s) could not be read. The saved PDF text "
                "is still available, but its page numbers may be out of date. "
                "Index a fresh export of the PDF to try again."
            )
        return (
            f"Text in images on {pages} page(s) was not read because the vision "
            f"model ({self.config.vlm_model}) was not available. Once it is, "
            "index this file again and those images are read."
        )

    def _note_unread_pages(
        self, stats: Dict[str, Any], metadata: Dict[str, Any]
    ) -> None:
        """Keep the same warning on a fresh read, a cache hit or a repeated request."""
        if metadata.get("unread_image_pages"):
            stats["unread_image_pages"] = metadata["unread_image_pages"]
            stats["unread_images_note"] = self._unread_images_note(
                metadata["unread_image_pages"],
                repair_failed=metadata.get("pdf_page_repair") == "failed",
                retries_exhausted=_pdf_retries_exhausted(metadata),
            )
        pages = metadata.get("damaged_pages")
        if pages:
            stats["damaged_pages"] = pages
        partly_read = metadata.get("partly_read_pages")
        if partly_read:
            stats["partly_read_pages"] = partly_read
        if pages or partly_read:
            stats["damaged_pages_note"] = damaged_pages_note(
                pages or [], partly_read or []
            )

    @staticmethod
    def _waiting_for_images(metadata: Dict[str, Any]) -> bool:
        if _pdf_retries_exhausted(metadata):
            return False
        state = metadata.get("pdf_page_repair")
        if state:
            return state == "waiting"
        # Even if separate passes covered every page, allow a complete read
        # to replace the combined captions while there are retries left.
        if metadata.get("pdf_partial_reads"):
            return True
        return bool(metadata.get("unread_image_pages")) and (
            metadata.get("vlm_available") is False
            or bool(metadata.get("vision_errors"))
        )

    def _images_readable_now(self, metadata: Dict[str, Any]) -> bool:
        """Whether a cache made without the vision model should be re-extracted.

        Only a cache that recorded unread images qualifies, and only once the
        model answers now. Older caches never recorded it and are left alone.
        """
        return self._waiting_for_images(metadata) and self._vision_model_answers()

    def _vision_model_answers(self) -> bool:
        """Whether images can be read now: they are wanted and the model is up."""
        if not self.config.use_vlm or self.config.vlm_model is None:
            return False
        try:
            from gaia.llm import VLMClient  # pylint: disable=import-outside-toplevel

            vlm = VLMClient(
                vlm_model=resident_vision_model(
                    self.config.vlm_model, self.config.base_url
                ),
                base_url=self.config.base_url,
            )
            return vlm.check_availability()
        except Exception as e:  # pylint: disable=broad-except
            # The same probe extraction makes; failing it means images still can't be read.
            self.log.warning(
                f"Could not reach the vision model, keeping the cache: {e}"
            )
            return False

    @staticmethod
    def _pdf_needs_page_repair(file_path: str) -> bool:
        """Look for missing page entries or contents without reading any pictures."""
        with pdf_parse_limits():
            reader = PdfReader(file_path)
            if reader.is_encrypted and not reader.decrypt(""):
                raise EncryptedPDFError("Cannot check the saved PDF without a password")
            if take_out_lost_pages(reader):
                return True
            for page in reader.pages:
                _beat()
                try:
                    if lists_damage(page):
                        return True
                except Exception as exc:  # pylint: disable=broad-except
                    # A PDF library can report several errors for a missing stream.
                    if _stop_behind(exc) is not None or isinstance(exc, MemoryError):
                        raise
                    return True
        return False

    def _refresh_saved_pdf(
        self, file_path: str, cache_path: str, cached: dict
    ) -> Optional[tuple]:
        """Repair old page numbers once. Keep searchable text if the repair fails."""
        metadata = cached.setdefault("metadata", {})
        state = metadata.get("pdf_page_repair")
        if state == "failed" or _pdf_retries_exhausted(metadata):
            self.log.warning(
                "Using saved PDF text. Page numbers may be outdated: %s", file_path
            )
            return None
        try:
            # The page tree need only be checked once, even if the vision
            # model cannot read a scan until a later session.
            repair = state == "waiting" or self._pdf_needs_page_repair(file_path)
            if not repair:
                metadata["reader_version"] = _READER_VERSIONS[".pdf"]
            elif (
                metadata.get("vlm_pages") or self._waiting_for_images(metadata)
            ) and not self._vision_model_answers():
                if state == "waiting":
                    return None
                self.log.warning(
                    "Keeping saved PDF text until the vision model is available"
                )
                metadata["pdf_page_repair"] = "waiting"
            else:
                if metadata.get("vlm_pages"):
                    fresh = self._read_images_again(
                        file_path,
                        ".pdf",
                        cached,
                        cache_path,
                        repairing_pdf=True,
                    )
                else:
                    fresh = self._extract_and_chunk(file_path, ".pdf")
                    _count_partial_pdf_read(metadata, fresh[1])
                if fresh and (
                    fresh[1].get("vision_errors") or fresh[1].get("unread_image_pages")
                ):
                    raise VisionModelFailedError(
                        "the vision model could not read every page"
                    )
                if fresh and fresh[0].strip() and fresh[2]:
                    return fresh
                raise PDFExtractionError(
                    "The new read could not preserve the saved text"
                )
        except Exception as exc:  # pylint: disable=broad-except
            stop = _stop_behind(exc)
            if stop is not None:
                raise stop from exc
            self.log.warning(
                "Keeping saved text for %s. Page numbers may be outdated: %s",
                file_path,
                exc,
            )
            metadata["pdf_page_repair"] = (
                "waiting" if isinstance(exc, VisionModelFailedError) else "failed"
            )
            if _pdf_retries_exhausted(metadata):
                metadata["pdf_page_repair"] = "failed"
        return None

    def _retry_pdf_images(
        self, file_path: str, cache_path: str, cached: dict
    ) -> Optional[tuple]:
        """Keep the saved PDF searchable when the model goes away mid-read."""
        try:
            if cached["metadata"].get("vlm_pages"):
                fresh = self._read_images_again(file_path, ".pdf", cached, cache_path)
                if fresh is None:
                    return None
            else:
                fresh = self._extract_and_chunk(file_path, ".pdf")
                _count_partial_pdf_read(cached["metadata"], fresh[1])
            text, metadata, chunks = fresh
            if not text.strip() or not chunks or metadata.get("unread_image_pages"):
                self._warn_older_text_kept("could not read the PDF's images")
                return None
            if metadata.get("vision_errors"):
                if not metadata.get("vlm_pages") or metadata.get("damaged_pages"):
                    self._warn_older_text_kept(
                        "the vision model could not read every page"
                    )
                    return None
                # A failed model call can still leave the page fully covered
                # when its earlier captions were restored.
                metadata["unread_image_pages"] = metadata[
                    "vision_errors"
                ] - metadata.pop("restored_image_pages", 0)
            return fresh
        except Exception as exc:  # pylint: disable=broad-except
            stop = _stop_behind(exc)
            if stop is not None:
                raise stop from exc
            self.log.warning(
                "Keeping saved PDF text until its images can be read: %s", exc
            )
            return None

    def _read_by_older_reader(self, file_type: str, metadata: Dict[str, Any]) -> bool:
        """Whether a cached document should be read again by the current reader.

        Text read from images is kept until the vision model can read it again.
        """
        if metadata.get("reader_version") == _READER_VERSIONS.get(file_type):
            return False
        if metadata.get("vlm_pages") and not self._vision_model_answers():
            self._warn_older_text_kept("the vision model is not available")
            return False
        return True

    def _warn_older_text_kept(self, reason: str) -> None:
        self.log.warning(
            "Keeping text an older reader extracted because a new read "
            "would lose text from its images (%s)",
            reason,
        )

    def _read_images_again(
        self,
        file_path: str,
        file_type: str,
        cached: dict,
        cache_path: str,
        *,
        repairing_pdf: bool = False,
    ) -> Optional[tuple]:
        """:meth:`_extract_and_chunk`, or None when text in an image would be lost."""
        try:
            # Presentations stay in process. Check the read before chunking,
            # which may itself ask a model and must only happen once.
            old = _caption_blocks(cached.get("full_text", ""))
            text, metadata = self._extract_text_from_file(file_path, previous=old)
            # Count only this pass, before including captions from earlier ones.
            if file_type == ".pdf":
                _count_partial_pdf_read(cached["metadata"], metadata)
            if metadata.get("vision_errors") or metadata.get("unread_image_pages"):
                if repairing_pdf:
                    raise VisionModelFailedError(
                        "the vision model could not read every page"
                    )
                # Different attempts can recover different pages. The PDF reader
                # has already put back the saved captions on pages it missed.
                if (
                    file_type != ".pdf"
                    or metadata.get("unread_image_pages")
                    or metadata.get("damaged_pages")
                    or not _gained_captions(old, text)
                ):
                    self._warn_older_text_kept(
                        "the vision model could not read every page"
                    )
                    return None
            permanent = metadata.pop("only_unsupported_vectors", False)
            if metadata.get("failed_image_pages"):
                if not old:
                    self._warn_older_text_kept(
                        "the saved captions have no page numbers"
                    )
                    return None
                if (
                    file_type != ".pdf"
                    and not permanent
                    and self._first_incomplete_read(cache_path, file_type)
                ):
                    self._warn_older_text_kept(
                        "a picture was skipped or its caption was empty"
                    )
                    return None
                self.log.warning(
                    "Keeping saved captions where a picture "
                    "could not be read in %s.",
                    file_path,
                )
                captions = _caption_blocks(text)
                metadata["vlm_pages"] = len(captions)
                metadata["total_images"] = sum(
                    len(_picture_numbers(block)) for block in captions.values()
                )
            return text, metadata, self._split_text_into_chunks(text)
        except Exception as e:  # pylint: disable=broad-except
            stop = _stop_behind(e)
            if stop is not None:
                raise stop from e
            if repairing_pdf:
                raise
            self._warn_older_text_kept(str(e))
            return None

    def _first_incomplete_read(self, cache_path: str, file_type: str) -> bool:
        """Allow a partial decode or empty answer one retry on the next open.

        Keep just the reader version beside the unchanged signed cache. A new
        document has a different cache key. A model failure never consumes this
        retry, and a successful refresh removes the marker.
        """
        marker = Path(cache_path + ".image-retry")
        version = str(_READER_VERSIONS[file_type]).encode("ascii")
        try:
            with file_lock(_cache_lock_target(cache_path)):
                if marker.is_file():
                    with marker.open("rb") as saved:
                        if saved.read(len(version) + 1) == version:
                            return False
                write_bytes_atomic(marker, version)
        except (FileLockError, OSError) as exc:
            self.log.warning("Could not record the image retry: %s", exc)
        return True

    def _left_images_unread(self, file_path: str) -> bool:
        """Whether *file_path*'s indexed text skipped images the vision model should read.

        Call with ``_state_lock`` held.
        """
        return self._waiting_for_images(self.file_metadata.get(file_path, {}))

    def unread_images_readable(self, file_path: str) -> bool:
        """Whether indexing *file_path* again would read images it left unread."""
        file_path = str(Path(file_path).absolute())
        with self._state_lock:
            if not self._left_images_unread(file_path):
                return False
            metadata = dict(self.file_metadata[file_path])
        return self._images_readable_now(metadata)

    def _note_images_skipped(self) -> None:
        """Say once per file that its images aren't read, because no model reads them."""
        reason = self._vision_off()
        self.log.info(f"Images in this file are not read: {reason}")
        if self.config.show_stats:
            print(f"  ⚠️  Images not read: {reason}")

    def _safe_open(self, file_path: str, mode="rb"):
        """
        Safely open file with path validation and O_NOFOLLOW to prevent symlink attacks.

        Args:
            file_path: Path to file
            mode: Open mode ('rb', 'r', 'w', 'wb', etc.)

        Returns:
            File handle

        Raises:
            PermissionError: If file is outside allowed paths or is a symlink
            IOError: If file cannot be opened
        """
        # Security check: Validate path against allowed directories
        # Use prompt_user=False to prevent blocking on input() in server contexts
        read_only = "r" in mode and "+" not in mode
        allowed = (
            self.path_validator.validate_read(file_path, prompt_user=False)[0]
            if read_only
            else self.path_validator.is_path_allowed(file_path, prompt_user=False)
        )
        if not allowed:
            raise PermissionError(f"Access denied: {file_path} is not in allowed paths")

        import stat

        # Determine flags based on mode
        if "r" in mode and "+" not in mode:
            flags = os.O_RDONLY
        elif "w" in mode:
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        elif "a" in mode:
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        else:
            flags = os.O_RDONLY

        # CRITICAL: Add O_NOFOLLOW to reject symlinks
        # This prevents TOCTOU attacks where symlinks are swapped
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY  # Ensure binary mode on Windows

        try:
            # Open file descriptor with O_NOFOLLOW
            fd = os.open(str(file_path), flags)
        except OSError as e:
            if e.errno == errno.ELOOP:  # too many symbolic links
                raise PermissionError(f"Symlinks not allowed: {file_path}")
            # Keep the errno: it is how a caller tells a locked file apart.
            raise OSError(
                e.errno, f"Cannot open file: {e.strerror}", str(file_path)
            ) from e

        # Verify it's a regular file (not directory or special file)
        try:
            file_stat = os.fstat(fd)
            if not stat.S_ISREG(file_stat.st_mode):
                raise PermissionError(f"Not a regular file: {file_path}")

            # Convert to file object with appropriate mode
            mode_str = "rb" if "b" in mode else "r"
            if "w" in mode:
                mode_str = "wb" if "b" in mode else "w"
            elif "a" in mode:
                mode_str = "ab" if "b" in mode else "a"

            return os.fdopen(fd, mode_str)

        except Exception:
            os.close(fd)
            raise

    def _get_hmac_key(self) -> bytes:
        """
        Get or create HMAC key for cache integrity verification.

        The key is stored per-installation in <gaia_home>/cache/hmac.key
        and is used to sign cache files to prevent tampering. Cached in
        memory after first load to avoid repeated disk reads.

        Returns:
            32-byte HMAC key
        """
        if self._hmac_key is not None:
            return self._hmac_key

        key_dir = self._gaia_home / "cache"
        key_path = key_dir / "hmac.key"

        # Locked so two first-run processes cannot each mint a key and leave
        # every cache the other signed failing verification.
        with file_lock(key_path):
            if key_path.exists():
                self._hmac_key = key_path.read_bytes()
                return self._hmac_key

            key = secrets.token_bytes(32)
            write_bytes_atomic(key_path, key, mode=0o600)
        self.log.info("Generated new HMAC key for cache integrity verification")
        self._hmac_key = key
        return self._hmac_key

    def _save_cache(
        self,
        cache_path: str,
        cache_data: dict,
        *,
        unchanged_since: Optional[os.stat_result] = None,
    ):
        """
        Save cache data as JSON with HMAC-SHA256 integrity signature.

        Creates two files:
        - {cache_path} — JSON-serialized cache data
        - {cache_path}.sig — HMAC-SHA256 signature (hex-encoded)

        Args:
            cache_path: Path to the cache file (should end in .json)
            cache_data: Dictionary with 'chunks', 'full_text', and 'metadata' keys
            unchanged_since: Skip a metadata-only update if a newer cache replaced this one.
        """
        json_bytes = b"".join(cache_json.dump_pieces(cache_data))
        key = self._get_hmac_key()
        signature = hmac.new(key, json_bytes, hashlib.sha256).hexdigest()

        # One lock over both files, so a reader never pairs new JSON with an old .sig.
        with file_lock(_cache_lock_target(cache_path)):
            if unchanged_since is not None and not os.path.samestat(
                unchanged_since, os.stat(cache_path)
            ):
                return
            write_bytes_atomic(cache_path, json_bytes)
            write_bytes_atomic(cache_path + ".sig", signature.encode("utf-8"))
            if cache_data.get("metadata", {}).get("reader_version") is not None:
                try:
                    Path(cache_path + ".image-retry").unlink(missing_ok=True)
                except OSError as exc:
                    self.log.warning("Could not remove the image retry marker: %s", exc)

        self.log.debug(f"Saved signed cache: {cache_path}")

    def _verify_and_load_cache(self, cache_path: str) -> dict:
        """
        Load cache data with HMAC-SHA256 integrity verification.

        Verifies the signature before deserializing to prevent
        loading tampered cache files.

        Args:
            cache_path: Path to the cache file

        Returns:
            Deserialized cache data dictionary

        Raises:
            ValueError: If signature is missing, invalid, or verification fails
            json.JSONDecodeError: If cache file contains invalid JSON
        """
        sig_path = cache_path + ".sig"

        with file_lock(_cache_lock_target(cache_path)):
            if not os.path.exists(sig_path):
                raise ValueError(
                    "Cache signature file missing — cannot verify integrity"
                )

            with open(cache_path, "rb") as f:
                json_bytes = f.read()

            with open(sig_path, "r", encoding="utf-8") as f:
                stored_sig = f.read().strip()

        key = self._get_hmac_key()
        expected_sig = hmac.new(key, json_bytes, hashlib.sha256).hexdigest()

        if not hmac.compare_digest(stored_sig, expected_sig):
            raise ValueError(
                "Cache integrity check failed — file may have been tampered with"
            )

        return cache_json.load(json_bytes)

    def _chunking_fingerprint(self) -> str:
        """Short hash of the settings that shape the chunks a cache entry holds.

        The chunk key excludes the embedder. A separate vector file is keyed
        by the embedding model and the normalized text of the chunks.
        ``EMBED_MAX_CHARS`` is in it because it caps how long a chunk is cut.
        """
        spec = json.dumps(
            {
                "chunk_size": self.config.chunk_size,
                "chunk_overlap": self.config.chunk_overlap,
                "use_llm_chunking": bool(self.config.use_llm_chunking),
                "embed_max_chars": EMBED_MAX_CHARS,
                # Only when off, so existing caches keep their keys.
                **({} if self.config.use_vlm else {"use_vlm": False}),
                **(
                    {"json_loader": asdict(self.config.json_loader)}
                    if self.config.json_loader is not None
                    else {}
                ),
            },
            sort_keys=True,
        )
        return hashlib.sha256(spec.encode("utf-8")).hexdigest()[:8]

    def _content_key(self, file_path: str, raise_locked: bool = False) -> str:
        """``<path hash>_<content hash>``: the shared stem of a document's cache files.

        The content hash (not mtime/size) makes same-size edits and sub-second
        rewrites invalidate; the path hash names each path's own entry, though
        :meth:`_cache_of_same_bytes` reuses another path's for identical bytes. An
        unreadable file gets a path-only ``<hash>_notfound`` key, which
        :meth:`index_document` refuses to index or cache under.

        Raises:
            PermissionError: With ``raise_locked``, when the read is refused as
                :func:`held_by_another_program`. Hashing reads every byte, so
                this sees a lock in any format before a parser misreports it.
        """
        path = Path(file_path).absolute()
        try:
            hasher = hashlib.sha256()
            # _safe_open refuses symlinks.
            with self._safe_open(path, "rb") as f:
                while chunk := f.read(8192):
                    hasher.update(chunk)
        except OSError as e:
            if raise_locked and held_by_another_program(e):
                raise
            self.log.warning(f"Cannot read file for cache key: {e}")
            return f"{hashlib.sha256(str(path).encode()).hexdigest()}_notfound"
        path_hash = hashlib.sha256(str(path).encode()).hexdigest()[:16]
        return f"{path_hash}_{hasher.hexdigest()[:32]}"

    @staticmethod
    def _stat_key(file_path: str) -> Tuple[int, ...]:
        """Size, mtime, inode and (POSIX) ctime: what an edit almost always moves.

        Raises:
            OSError: When the file cannot be stat'ed.
        """
        st = os.stat(file_path)
        key = (st.st_size, st.st_mtime_ns, st.st_ino)
        if os.name != "nt":
            # Windows has no change time; POSIX ctime moves on every write.
            key += (st.st_ctime_ns,)
        return key

    def _taken_stat(self, file_path: str) -> Optional[Tuple[Tuple[int, ...], int]]:
        """``(_stat_key, ns)``, taken before the bytes it vouches for are hashed."""
        taken_at = time.time_ns()
        try:
            return self._stat_key(file_path), taken_at
        except OSError:
            return None

    def _record_stat(self, file_path: str, taken) -> None:
        """Keep *taken* as the indexed bytes' stat. Call with ``_state_lock`` held."""
        if taken is None:
            self.file_stat_keys.pop(file_path, None)
        else:
            self.file_stat_keys[file_path] = taken

    def document_scripts(self, file_path: str) -> List[str]:
        """Writing systems that make up at least 10% of an indexed file's letters.

        Lets the agent search a document in its own language when the question
        is asked in another (an English question over an Arabic report).
        """
        with self._state_lock:
            indices = list(self.file_to_chunk_indices.get(file_path, []))
            chunks = [self.chunks[i] for i in indices if i < len(self.chunks)]
        key = (tuple(indices[:1]), len(chunks))
        cached = self._scripts_cache.get(file_path)
        if cached and cached[0] == key:
            return list(cached[1])
        scripts = text_scripts("".join(chunks))
        self._scripts_cache[file_path] = (key, scripts)
        return list(scripts)

    def document_words(self, file_path: str) -> FrozenSet[str]:
        """Lower-case words of four or more letters in an indexed file.

        Lets the agent tell a question about a document ("are contractors
        eligible for health benefits?") from one it can answer without it.
        """
        with self._state_lock:
            indices = list(self.file_to_chunk_indices.get(file_path, []))
            chunks = [self.chunks[i] for i in indices if i < len(self.chunks)]
        key = (tuple(indices[:1]), len(chunks))
        cached = self._words_cache.get(file_path)
        if cached and cached[0] == key:
            return cached[1]
        words = frozenset(
            word
            for chunk in chunks
            for word in re.findall(r"[^\W\d_]{4,}", str(chunk).lower())
        )
        self._words_cache[file_path] = (key, words)
        return words

    def _get_cache_path(self, file_path: str, content_key: Optional[str] = None) -> str:
        """Chunk-cache path: :meth:`_content_key` plus :meth:`_chunking_fingerprint`.

        The fingerprint makes a change to ``chunk_size``, ``chunk_overlap`` or
        ``use_llm_chunking`` re-chunk instead of reusing chunks cut to the old
        settings. Pass ``content_key`` to skip re-hashing the file.
        """
        key = content_key or self._content_key(file_path)
        return os.path.join(
            self.config.cache_dir, f"{key}_{self._chunking_fingerprint()}.json"
        )

    def _cache_of_same_bytes(self, cache_path: str, content_key: str) -> str:
        """``cache_path``, or the entry another path of these exact bytes left.

        The library indexes an upload's temp copy and chats index the original,
        so without this a chat reads every page again, images included.
        """
        if os.path.exists(cache_path):
            return cache_path
        content_hash = content_key.rsplit("_", 1)[-1]
        if content_hash == "notfound":
            return cache_path
        suffix = f"_{content_hash}_{self._chunking_fingerprint()}.json"
        try:
            names = sorted(os.listdir(self.config.cache_dir))
        except FileNotFoundError:
            return cache_path
        match = next((name for name in names if name.endswith(suffix)), None)
        return os.path.join(self.config.cache_dir, match) if match else cache_path

    def _extracted_markdown_path(self, content_key: str) -> str:
        """Extracted text depends on content alone, so no chunking fingerprint."""
        return os.path.join(self.config.cache_dir, f"{content_key}_extracted.md")

    def _load_embedder(self):
        """Load embedding model via Lemonade server for hardware acceleration.

        Model-scoped refresh: unload ONLY the embedder slot, then reload it
        with --ubatch-size 2048 (a fresh load avoids llama.cpp issues after VLM
        processing). Lemonade holds the chat model and embedder at the same
        time, so the chat model is never evicted (issue #1544). A scoped-unload
        or load failure surfaces — no fall-back to a global unload, which would
        evict the co-resident chat model and trigger a ~100s cold reload.
        """
        if self.embedder is None:
            try:
                self._start_embedder()
            except EmbeddingUnavailableError:
                raise
            except Exception as e:
                stop = _stop_behind(e)
                if stop is not None:
                    raise stop from e
                raise EmbeddingUnavailableError(self.config.embedding_model, e) from e

    def _start_embedder(self):
        """Load a downloaded local embedder. Setup owns registration and downloads."""
        self.log.info(
            f"Loading embedding model via Lemonade: {self.config.embedding_model}"
        )

        from gaia.llm.lemonade_client import LemonadeClient

        if not hasattr(self, "llm_client") or self.llm_client is None:
            self.llm_client = LemonadeClient(base_url=self.config.base_url)

        _require_downloaded_embedder(self.llm_client, self.config.embedding_model)

        # Serialize the whole unload→load swap through the broker (#2248).
        # Not an eviction guard — per #1544 the embedder is co-resident in
        # its own slot, so a chat load will not evict it. It is a guard on
        # the *load* itself: concurrent loads contend for GPU memory and
        # backend startup, which is what the broker arbitrates. Background
        # priority so a warm-up never makes an interactive turn wait.
        from gaia.daemon.broker_client import model_lease

        with (
            model_lease(self.config.embedding_model, priority="background"),
            _EMBEDDER_SWAP.swap(),
        ):
            # Scoped unload of the embedder ONLY — a global /unload would evict
            # the co-resident chat model and trigger a ~100s cold reload (#1544).
            # ignore_if_not_loaded: on a cold start the embedder slot is empty
            # and Lemonade 404s "Model not loaded" — a benign no-op here, since
            # we reload it on the next line anyway.
            if not self.llm_client.is_users_server():
                self.llm_client.unload_model(
                    self.config.embedding_model, ignore_if_not_loaded=True
                )
            self.llm_client.load_model(
                self.config.embedding_model,
                llamacpp_args=EMBEDDER_LLAMACPP_ARGS,
            )

        self.embedder = self.llm_client
        self.use_lemonade_embeddings = True

        self.log.info(
            f"Loaded embedding model (ubatch-size={EMBEDDER_UBATCH_TOKENS}); "
            "chat model left resident"
        )

    def _encode_texts(
        self,
        texts: List[str],
        show_progress: bool = False,
        wait_callback: Optional[Callable[[int], None]] = None,
    ) -> "np.ndarray":
        """
        Encode texts to embeddings using Lemonade server with batching and timing.

        Each batch is sent once and waits up to ``EMBED_BATCH_TIMEOUT_S``. Only
        two failures are tried again, both logged: an embedder still loading
        (no vectors back, up to ``EMBED_WARMUP_ATTEMPTS`` tries) and one
        reloaded with too small a batch (reloaded once). Everything else raises
        ``EmbeddingUnavailableError`` at once.

        Args:
            texts: List of text strings to encode
            show_progress: Whether to show progress
            wait_callback: Called every ``EMBED_WAIT_REPORT_S`` with the seconds
                the current batch has waited, and with 0 once it answers.

        Returns:
            numpy array of embeddings with shape (num_texts, embedding_dim)
        """

        # Documents and queries are embedded in one search form; NFKC also turns
        # no-break spaces, which can exceed one token per character, into spaces.
        safe_texts = [search_form(text) for text in texts]
        # Chunks are cut to fit, so a longer text here is a caller bug that
        # the embedder would answer with a 500.
        oversized = [len(t) for t in safe_texts if len(t) > EMBED_MAX_CHARS]
        if oversized:
            raise ValueError(
                f"{len(oversized)}/{len(texts)} texts exceed the embedder's "
                f"{EMBED_MAX_CHARS}-char input limit (longest: {max(oversized)} "
                "chars). Split them with gaia.rag.sdk.split_for_embedding first."
            )

        all_embeddings = []

        total_batches = (len(safe_texts) + EMBED_BATCH_SIZE - 1) // EMBED_BATCH_SIZE
        total_start = time.time()

        for batch_idx in range(0, len(safe_texts), EMBED_BATCH_SIZE):
            batch_texts = safe_texts[batch_idx : batch_idx + EMBED_BATCH_SIZE]
            batch_num = (batch_idx // EMBED_BATCH_SIZE) + 1

            batch_start = time.time()

            if show_progress or self.config.show_stats:
                self.log.info(
                    f"   📦 Embedding batch {batch_num}/{total_batches} ({len(batch_texts)} chunks)..."
                )

            expected_dim = len(all_embeddings[0]) if all_embeddings else None
            batch_embeddings = self._embed_batch(
                batch_texts, batch_num, expected_dim, wait_callback
            )

            batch_duration = time.time() - batch_start

            all_embeddings.extend(batch_embeddings)

            if show_progress or self.config.show_stats:
                chunks_per_sec = (
                    len(batch_texts) / batch_duration if batch_duration > 0 else 0
                )
                self.log.info(
                    f"   ✅ Batch {batch_num} complete in {batch_duration:.2f}s ({chunks_per_sec:.1f} chunks/sec)"
                )

        total_duration = time.time() - total_start
        if len(safe_texts) > EMBED_BATCH_SIZE:
            overall_rate = len(safe_texts) / total_duration if total_duration > 0 else 0
            self.log.info(
                f"   🎯 Total embedding time: {total_duration:.2f}s ({overall_rate:.1f} chunks/sec, {total_batches} batches)"
            )

        # Convert to numpy array
        return np.array(all_embeddings, dtype=np.float32)

    def _embed_batch(
        self,
        batch_texts: List[str],
        batch_num: int,
        expected_dim: Optional[int],
        wait_callback: Optional[Callable[[int], None]],
    ) -> List[List[float]]:
        """One batch's vectors, in input order, under the policy in ``_encode_texts``."""
        warmup_attempt = 1
        reloaded = False
        while True:
            try:
                with _EMBEDDER_SWAP.request():
                    response = self._request_embeddings(batch_texts, wait_callback)
            except Exception as e:  # noqa: BLE001 — classified, then re-raised
                stop = _stop_behind(e)
                if stop is not None:
                    raise stop from e
                if "physical batch size" in str(e) and not reloaded:
                    self.log.warning(
                        f"   ⚠️  Batch {batch_num}: the embedder was reloaded with a "
                        "smaller batch than RAG chunks need; reloading it with "
                        f"{EMBEDDER_LLAMACPP_ARGS} and sending the batch once more."
                    )
                    reloaded = True
                    self.embedder = None
                    self._load_embedder()
                    continue
                self.log.error(f"   ❌ Batch {batch_num} failed: {e}")
                raise EmbeddingUnavailableError(self.config.embedding_model, e) from e

            try:
                return self._vectors_from_response(
                    response, batch_texts, batch_num, expected_dim
                )
            except _EmbedderWarmingUp as e:
                if warmup_attempt >= EMBED_WARMUP_ATTEMPTS:
                    raise EmbeddingUnavailableError(
                        self.config.embedding_model,
                        RuntimeError(
                            f"it is still loading: batch {batch_num} came back with "
                            f"no vectors {EMBED_WARMUP_ATTEMPTS} times. Check "
                            "Lemonade Server's log for a load error, then retry."
                        ),
                    ) from e
                self.log.warning(
                    f"   ⏳ Batch {batch_num}: the embedding model is still loading "
                    f"(no vectors back); try {warmup_attempt + 1}/"
                    f"{EMBED_WARMUP_ATTEMPTS} in {EMBED_WARMUP_PAUSE_S}s."
                )
                warmup_attempt += 1
                time.sleep(EMBED_WARMUP_PAUSE_S)
            except RuntimeError as e:
                self.log.error(f"   ❌ Batch {batch_num} failed: {e}")
                raise EmbeddingUnavailableError(self.config.embedding_model, e) from e

    def _request_embeddings(
        self,
        batch_texts: List[str],
        wait_callback: Optional[Callable[[int], None]],
    ) -> Dict[str, Any]:
        """Send one batch, reporting how long it has waited while it is out."""
        if wait_callback is None:
            return self.embedder.embeddings(
                batch_texts,
                model=self.config.embedding_model,
                timeout=EMBED_BATCH_TIMEOUT_S,
            )

        answered = threading.Event()
        started = time.monotonic()

        def _report_waiting():
            while not answered.wait(EMBED_WAIT_REPORT_S):
                wait_callback(max(1, int(time.monotonic() - started)))

        reporter = threading.Thread(
            target=_report_waiting, name="rag-embed-wait", daemon=True
        )
        reporter.start()
        try:
            response = self.embedder.embeddings(
                batch_texts,
                model=self.config.embedding_model,
                timeout=EMBED_BATCH_TIMEOUT_S,
            )
        finally:
            answered.set()
            reporter.join()
        # Cleared only on success so a raising callback can't mask the real error.
        wait_callback(0)
        return response

    @staticmethod
    def _vectors_from_response(
        response: Dict[str, Any],
        batch_texts: List[str],
        batch_num: int,
        expected_dim: Optional[int],
    ) -> List[List[float]]:
        """The batch's vectors in input order, or why the response is unusable.

        Raises:
            _EmbedderWarmingUp: no vectors at all — the model is still loading.
            RuntimeError: a malformed response; sending it again won't help.
        """
        if not isinstance(response, dict) or "data" not in response:
            detail = response.get("error") if isinstance(response, dict) else None
            raise RuntimeError(
                f"Embedding backend sent no 'data' for batch {batch_num}"
                f"{f': {detail}' if detail else ''}. Check Lemonade Server's log, "
                "then retry indexing."
            )
        data = response["data"]
        if not isinstance(data, list) or not all(
            isinstance(item, dict) and isinstance(item.get("embedding", []), list)
            for item in data
        ):
            raise RuntimeError(
                f"Embedding backend sent a malformed reply for batch {batch_num}; "
                "verify the backend and retry indexing."
            )
        if not any(item.get("embedding") for item in data):
            raise _EmbedderWarmingUp()
        if any("index" in item for item in data):
            indices = [item.get("index") for item in data]
            if any(
                not isinstance(i, int) or isinstance(i, bool) for i in indices
            ) or sorted(indices) != list(range(len(batch_texts))):
                raise RuntimeError(
                    "Embedding response has missing or duplicate indices; verify the backend and retry indexing."
                )
            data = sorted(data, key=lambda item: item["index"])
        batch_embeddings = [item.get("embedding", []) for item in data]

        if len(batch_embeddings) != len(batch_texts):
            raise RuntimeError(
                f"Embedding backend returned {len(batch_embeddings)}/{len(batch_texts)} "
                f"vectors for batch {batch_num}. "
                "Verify Lemonade Server is reachable and the embedding model is "
                "fully loaded, or lower chunk_size if inputs exceed the model token limit. "
                "Then retry indexing. No partial batch was accepted."
            )
        for embedding in batch_embeddings:
            if not embedding or (
                expected_dim is not None and len(embedding) != expected_dim
            ):
                raise RuntimeError(
                    f"Embedding backend returned an empty or inconsistent vector "
                    f"in batch {batch_num}. "
                    "Verify the embedding model is fully loaded or lower chunk_size if "
                    "inputs exceed its token limit, then retry indexing."
                )
            expected_dim = len(embedding)
        return batch_embeddings

    def _get_embedding_cache(self):
        """Lazy-init the content-keyed embedding cache (per-instance)."""
        from gaia.llm.embedding_cache import cache_for

        return cache_for(self)

    def _encode_query(self, query: str) -> "np.ndarray":
        """Encode a single query to a (1, dim) array, served from the
        content-keyed cache so identical queries across turns skip the embed.

        Falls back to ``_encode_texts`` on a miss. Stored/doc-chunk vectors
        are persisted elsewhere; this targets repeated *query* embeds only.
        """
        query = search_form(query)
        if len(query) > EMBED_MAX_CHARS:
            self.log.warning(
                f"Search query is {len(query)} chars; only the first "
                f"{EMBED_MAX_CHARS} are embedded, the last "
                f"{len(query) - EMBED_MAX_CHARS} are ignored for retrieval. "
                "Shorten the query to search on all of it."
            )
            query = query[:EMBED_MAX_CHARS]
        cache = self._get_embedding_cache()
        model_id = self.config.embedding_model
        cached = cache.get(model_id, None, query)
        if cached is not None:
            return np.array([cached], dtype=np.float32)

        embedding = self._encode_texts([query], show_progress=False)
        if embedding.shape[0] > 0:
            cache.put(model_id, None, query, embedding[0])
        return embedding

    def _get_file_type(self, file_path: str) -> str:
        """Detect file type from extension."""
        ext = Path(file_path).suffix.lower()
        return ext if ext else ".unknown"

    def _page_tables_as_rows(self, page, page_num: int, text: str, header):
        """``text`` with the page's tables as header-named rows (see pdf_tables)."""
        try:
            layout = page.extract_text(extraction_mode="layout") or ""
        except Exception as e:  # pylint: disable=broad-exception-caught
            # pypdf's layout mode fails on some fonts; the plain text is still whole.
            self.log.warning(
                "Page %d: table rows not rebuilt, layout extraction failed: %s",
                page_num,
                e,
            )
            return text, header
        return tables_as_rows(text, layout, header)

    def _extract_text_from_pdf(
        self, pdf_path: str, *, previous=None, expected_pages=None
    ) -> tuple:
        """:meth:`_read_pdf_text` under :func:`pdf_parse_limits`.

        pypdf parses lazily, so the whole read, not just the open, runs under them.
        """
        try:
            from pypdf.errors import (  # pylint: disable=import-outside-toplevel
                LimitReachedError,
            )
        except ImportError:  # pragma: no cover - PyPDF2 has no such limit
            LimitReachedError = ()  # type: ignore[assignment,misc]

        try:
            with pdf_parse_limits():
                if previous is None:
                    return self._read_pdf_text(pdf_path)
                return self._read_pdf_text(
                    pdf_path, previous=previous, expected_pages=expected_pages
                )
        except LimitReachedError as e:
            file_name = Path(pdf_path).name
            self.log.error(f"PDF past GAIA's parsing limits {pdf_path}: {e}")
            raise PDFExtractionError(
                f"Could not read PDF: {file_name}\n"
                "Reason: the file is too complex for GAIA to read safely "
                f"(pypdf: {e}).\n"
                "Suggestions:\n"
                "  1. Print it to a new PDF (Print, then 'Save as PDF' or "
                "'Microsoft Print to PDF') and index the new file\n"
                "  2. Or split it into smaller PDFs and index those"
            ) from e

    def _read_pdf_text(
        self, pdf_path: str, *, previous=None, expected_pages=None
    ) -> tuple:
        """
        Extract text from PDF file with VLM for images (always enabled if available).

        Returns:
            (text, num_pages, metadata) tuple where metadata contains:
            - num_pages: int
            - vlm_pages: int (number of pages enhanced with VLM)
            - total_images: int (total images processed)
            - image_pages_skipped: int (pages whose images were left unread)
            - pdf_status: str ("readable", "degraded", "encrypted",
              "corrupted", "empty"). "degraded" means the document indexed but
              at least one page may be incomplete — see degraded_pages.
            - degraded_pages: list[int], present only when pdf_status is
              "degraded"
            - page_warnings: dict[int, str], why each degraded page is listed
            - damaged_pages: list[int], the degraded pages whose text could not
              be read at all; present only when there are any
            - partly_read_pages: list[int], the degraded pages that lost some of
              their text; present only when there are any

        Raises:
            EncryptedPDFError: PDF needs a password to open.
            CorruptedPDFError: PDF is malformed / unreadable.
            EmptyPDFError: PDF parsed OK but contained no extractable text.
        """
        import time as time_module  # pylint: disable=reimported

        file_name = Path(pdf_path).name

        # Step 0: Open the PDF. pypdf raises EmptyFileError / PdfStreamError
        # (both subclasses of PdfReadError) for empty/corrupted files. We map
        # those to our own exceptions so callers can react and users get
        # actionable guidance instead of a generic stack trace.
        try:
            from pypdf.errors import (  # pylint: disable=import-outside-toplevel
                LimitReachedError,
                PdfReadError,
            )
        except ImportError:  # pragma: no cover - pypdf is required for PDFs
            LimitReachedError = ()  # type: ignore[assignment,misc]
            PdfReadError = Exception  # type: ignore[assignment,misc]

        try:
            reader = PdfReader(pdf_path)
        except PdfReadError as e:
            msg = (
                f"Could not read PDF: {file_name}\n"
                f"Reason: {e}\n"
                "The file appears to be corrupted, truncated, or not a valid PDF.\n"
                "Suggestions:\n"
                "  1. Re-download or re-export the PDF from the original source\n"
                "  2. Try opening the file in a PDF viewer to confirm it is readable\n"
                "  3. If the source is a scan, re-run OCR and export a fresh PDF"
            )
            self.log.error(f"Corrupted PDF {pdf_path}: {e}")
            raise CorruptedPDFError(msg) from e

        # Step 1: Refuse PDFs that need a user password up-front, or every page
        # extracts as empty text (#451). Owner-password-only PDFs (permission
        # restrictions, common in SEC filings) open with the empty password.
        if getattr(reader, "is_encrypted", False) and not reader.decrypt(""):
            msg = password_protected_message(file_name)
            self.log.error(f"Encrypted PDF rejected: {pdf_path}")
            raise EncryptedPDFError(msg)

        try:
            extract_start = time_module.time()
            lost_pages = set(take_out_lost_pages(reader))
            total_pages = len(reader.pages) + len(lost_pages)
            if previous and lost_pages and expected_pages is None:
                previous = _captions_after_lost_pages(previous, lost_pages, total_pages)
            if expected_pages is not None and total_pages != expected_pages:
                # A hidden slide can shift all subsequent captions. Fall back
                # before asking the model to describe any pages twice.
                raise ValueError("Converted page count differs from the slide count")
            self.log.info(f"📄 Extracting text from {total_pages} pages...")

            # Initialize VLM client (auto-enabled if available)
            vlm = None
            vlm_available = False
            from gaia.rag.pdf_utils import (  # pylint: disable=import-outside-toplevel
                PdfImageExtractionError,
                PdfPageInspectionError,
                count_images_in_page,
                extract_images_from_page_pdfium,
            )

            try:
                from gaia.llm import VLMClient

                if self.config.vlm_model is None:
                    self._note_images_skipped()
                else:
                    vlm = VLMClient(
                        vlm_model=resident_vision_model(
                            self.config.vlm_model, self.config.base_url
                        ),
                        base_url=self.config.base_url,
                    )
                    vlm_available = self.config.use_vlm and vlm.check_availability()

                if vlm_available and self.config.show_stats:
                    print("  🔍 VLM enabled: Will extract text from images")
                elif (
                    not vlm_available
                    and self.config.use_vlm
                    and self.config.vlm_model is not None
                    and self.config.show_stats
                ):
                    print("  ⚠️  VLM not available - images will not be processed")
                    print("  📥 To enable VLM image extraction:")
                    print(
                        "     1. Open Lemonade Model Manager (http://localhost:13305)"
                    )
                    print(f"     2. Download model: {self.config.vlm_model}")

            except Exception as vlm_error:
                if self.config.show_stats:
                    print(f"  ⚠️  VLM initialization failed: {vlm_error}")
                self.log.warning(f"VLM initialization failed: {vlm_error}")
                vlm_available = False

            if self.config.show_stats:
                print(f"\n{'='*60}")
                print("  📄 COMPUTE INTENSIVE: PDF Text Extraction")
                print(f"  📊 Total pages: {total_pages}")
                print(f"  ⏱️  Estimated time: {total_pages * 0.2:.1f} seconds")
                if vlm_available:
                    print("  🖼️  VLM: Enabled for image text extraction")
                else:
                    print("  🖼️  VLM: Disabled (text-only extraction)")
                print(f"{'='*60}")

            pages_data = []
            vlm_pages_count = 0
            restored_image_pages = 0
            total_images_processed = 0
            image_pages_skipped = 0
            # Pages whose images the vision model would have read, had it been up.
            unread_image_pages = 0
            failed_image_pages = set()
            unavailable = self._vision_unavailable(vlm_available)
            degraded_pages = []
            damaged_pages = []
            partly_read_pages = []
            page_warnings = {}
            table_header = None
            attempts = _VisionAttempts(
                file_name, vlm.vlm_model if vlm else self.config.vlm_model
            )

            readable_pages = iter(reader.pages)
            for i in range(1, total_pages + 1):
                _beat()
                page_start = time_module.time()

                if i in lost_pages:
                    damaged_pages.append(i)
                    degraded_pages.append(i)
                    page_warnings[i] = f"page {i} is damaged, its entry can't be read"
                    pages_data.append({"page": i, "text": ""})
                    continue
                page = next(readable_pages)

                # Step 1: Extract text with pypdf
                text_warning = None
                try:
                    damage = check_page_content(page)
                    pypdf_text = normalize_arabic_pdf_text(
                        extract_pdf_page_text(page, damage)
                    )
                    lost = damage.lost
                    if lost and not pypdf_text.strip():
                        raise ValueError(lost)
                    if lost:
                        text_warning = (
                            f"page {i} is damaged, only part was read: {lost}"
                        )
                        self.log.warning("%s: %s", file_name, text_warning)
                        partly_read_pages.append(i)
                except LimitReachedError:
                    raise
                except MemoryError:
                    raise
                except Exception as e:  # pylint: disable=broad-exception-caught
                    # pypdf raises many types on a damaged page; the others still read.
                    pypdf_text = ""
                    text_warning = f"page {i} is damaged, its text was not read: {e}"
                    self.log.warning("%s: %s", file_name, text_warning)
                    damaged_pages.append(i)
                if looks_tabular(pypdf_text):
                    pypdf_text, table_header = self._page_tables_as_rows(
                        page, i, pypdf_text, table_header
                    )

                # Step 2: Check for images
                has_imgs = False
                num_imgs = 0
                page_warning = None
                if vlm_available:
                    try:
                        has_imgs, num_imgs = count_images_in_page(page, page_num=i)
                    except PdfPageInspectionError as e:
                        # Unknown, not "none". The inventory comes from pypdf
                        # and the extraction from PDFium, so a page pypdf
                        # cannot inspect may still extract — try it rather than
                        # indexing the page as blank (#3551).
                        page_warning = str(e)
                        self.log.warning("%s - attempting extraction anyway", e)
                        has_imgs = True
                        # Not zero — unknown. Reporting 0 alongside
                        # has_images=True is a contradiction on the record.
                        num_imgs = None
                elif unavailable and len(pypdf_text.strip()) < IMAGE_PAGE_TEXT_LIMIT:
                    try:
                        if count_images_in_page(page, page_num=i)[0]:
                            unread_image_pages += 1
                    except PdfPageInspectionError:
                        unread_image_pages += 1  # may hold images: unknown

                # Step 3: Extract from images if present
                image_texts = []
                read_images = len(pypdf_text.strip()) < IMAGE_PAGE_TEXT_LIMIT
                if has_imgs and vlm_available and not read_images:
                    image_pages_skipped += 1
                elif has_imgs and vlm_available:
                    failed = None
                    try:
                        try:
                            images = extract_images_from_page_pdfium(
                                pdf_path, page_num=i
                            )
                        except PdfImageExtractionError as e:
                            page_warning = f"image extraction failed on page {i}: {e}"
                            self.log.warning(page_warning)
                            images = e.images
                        if images:
                            image_texts = vlm.extract_from_page_images(
                                images, page_num=i
                            )
                            # A photo can have no words. The model still answered,
                            # but only captions add searchable text to the PDF.
                            failed = _cut_off_error(image_texts)
                            if failed is None:
                                attempts.record_read()
                            image_texts = [
                                item for item in image_texts if item["text"].strip()
                            ]
                            if image_texts:
                                vlm_pages_count += 1
                                total_images_processed += len(image_texts)
                    except VLMExtractionError as img_error:
                        failed = img_error
                    if failed:
                        page_warning = f"image extraction failed on page {i}: {failed}"
                        self.log.warning(page_warning)
                        attempts.record_failure(failed)
                        if previous and num_imgs:
                            saved = previous.get(str(i), "")
                            if len(_picture_numbers(saved)) == num_imgs:
                                restored_image_pages += 1
                    # PDFium may have returned only the images it could decode.
                    if page_warning or _missing_image_text(image_texts, len(images)):
                        failed_image_pages.add(i)

                # Step 4: Merge
                merged_text = self._page_with_captions(
                    pypdf_text, image_texts, i, previous, failed_image_pages
                )

                page_record = {
                    "page": i,
                    "text": merged_text,
                    "has_images": has_imgs,
                    "num_images": num_imgs,
                    "vlm_used": len(image_texts) > 0,
                }
                page_warning = "; ".join(filter(None, (text_warning, page_warning)))
                if page_warning:
                    # Into the metadata, which is what leaves this function.
                    # pages_data is local — a key written here would be a
                    # record nothing could read.
                    degraded_pages.append(i)
                    page_warnings[i] = page_warning
                pages_data.append(page_record)

                page_duration = time_module.time() - page_start

                if self.config.show_stats:
                    # Update progress with timing info
                    progress_pct = (i / total_pages) * 100
                    avg_time_per_page = (time_module.time() - extract_start) / i
                    eta = avg_time_per_page * (total_pages - i)
                    vlm_indicator = " 🖼️" if len(image_texts) > 0 else ""
                    print(
                        f"  📄 Page {i}/{total_pages} ({progress_pct:.0f}%){vlm_indicator} | "
                        f"⏱️  {page_duration:.2f}s | ETA: {eta:.1f}s" + " " * 10,
                        end="\r",
                        flush=True,
                    )

            # Cleanup VLM
            if vlm_available and vlm:
                try:
                    vlm.cleanup()
                except Exception as e:  # pylint: disable=broad-except
                    self.log.debug("VLM cleanup failed: %s", e)

            extract_duration = time_module.time() - extract_start

            # Build full text
            full_text = "\n\n".join(
                [f"[Page {p['page']}]\n{p['text']}" for p in pages_data]
            )

            if self.config.show_stats:
                print(
                    f"\n  ✅ Extracted {len(full_text):,} characters from {total_pages} pages"
                )
                pages_per_sec = (
                    total_pages / extract_duration
                    if extract_duration > 0
                    else float("inf")
                )
                print(
                    f"  ⏱️  Total extraction time: {extract_duration:.2f}s ({pages_per_sec:.1f} pages/sec)"
                )
                print(f"  💾 Text size: {len(full_text) / 1024:.1f} KB")
                if vlm_pages_count > 0:
                    print(
                        f"  🖼️  VLM enhanced: {vlm_pages_count} pages, {total_images_processed} images"
                    )
                print(f"{'='*60}\n")

            self.log.info(
                f"📝 Extracted {len(full_text):,} characters in {extract_duration:.2f}s (VLM: {vlm_pages_count} pages, {image_pages_skipped} text pages' images left unread)"
            )

            # If pypdf parsed the file but every page came back blank, surface
            # this as EmptyPDFError rather than pretending it succeeded. The
            # common cause is a scanned image-only PDF without an OCR layer.
            #
            # NOTE: `full_text` always carries `[Page N]` prefix lines even for
            # blank pages (see the join above), so we can't just check
            # full_text.strip(). Inspect the per-page content instead.
            has_any_content = any((p["text"] or "").strip() for p in pages_data)
            if not has_any_content and damaged_pages:
                self.log.error(f"Corrupted PDF {pdf_path}: {page_warnings}")
                raise CorruptedPDFError(
                    f"Could not read PDF: {file_name}\n"
                    f"Reason: {len(damaged_pages)} of its {total_pages} page(s) are "
                    f"damaged and no other page has text ({page_warnings[damaged_pages[0]]}).\n"
                    "Suggestions:\n"
                    "  1. Re-download or re-export the PDF from the original source\n"
                    "  2. Try opening the file in a PDF viewer to confirm it is readable"
                )
            if not has_any_content:
                msg = (
                    f"No extractable text in PDF: {file_name}\n"
                    f"The file has {total_pages} page(s) but none contained "
                    "machine-readable text.\n"
                    "Common causes:\n"
                    "  1. The PDF is a scan with no OCR layer\n"
                    "  2. All content is rendered as images or vector glyphs\n"
                    "Suggestions:\n"
                    "  1. Run OCR on the PDF (e.g. `ocrmypdf input.pdf output.pdf`)\n"
                    + self._read_images_remedy("  2. Or ")
                )
                self.log.error(f"Empty PDF (no text): {pdf_path}")
                raise EmptyPDFError(msg)

            # Build metadata
            metadata = {
                "num_pages": total_pages,
                "vlm_pages": vlm_pages_count,
                "total_images": total_images_processed,
                "image_pages_skipped": image_pages_skipped,
                "unread_image_pages": unread_image_pages,
                "vlm_checked": True,  # Indicates this cache was created with VLM capability check
                "vlm_available": vlm_available,  # Whether VLM was actually available
                "pdf_status": "degraded" if degraded_pages else "readable",
            }
            if attempts.failures:
                metadata["vision_errors"] = attempts.failures
            if restored_image_pages:
                metadata["restored_image_pages"] = restored_image_pages
            if failed_image_pages:
                metadata["failed_image_pages"] = len(failed_image_pages)
            if degraded_pages:
                metadata["degraded_pages"] = degraded_pages
                metadata["page_warnings"] = page_warnings
                if damaged_pages:
                    metadata["damaged_pages"] = damaged_pages
                if partly_read_pages:
                    metadata["partly_read_pages"] = partly_read_pages
                self.log.warning(
                    "%s: %d of %d page(s) may be incomplete: %s",
                    file_name,
                    len(degraded_pages),
                    total_pages,
                    degraded_pages,
                )

            return full_text, total_pages, metadata
        except (PDFExtractionError, VisionModelFailedError, IndexingStopped):
            # Already a well-formed extraction error with actionable guidance,
            # or a stop — re-raise without wrapping or re-logging.
            raise
        except Exception as e:
            self.log.error(f"Error reading PDF {pdf_path}: {e}")
            raise

    def _extract_text_from_pptx(self, pptx_path: str, *, previous=None) -> tuple:
        """
        Extract text from PowerPoint (.pptx) file with VLM for embedded images.

        Mirrors :meth:`_extract_text_from_pdf` — same per-slide loop, VLM
        integration, merge strategy, and metadata structure.

        Returns:
            ``(text, num_slides, metadata)`` tuple where metadata contains:

            - num_slides: int
            - vlm_slides: int (slides enhanced with VLM)
            - total_images: int (total images processed)
            - vlm_checked: bool
            - vlm_available: bool
            - pptx_status: str (``"readable"`` or ``"corrupted"``)
        """
        import time as time_module  # pylint: disable=reimported

        file_name = Path(pptx_path).name

        # Step 0: Open the PPTX. python-pptx raises PackageNotFoundError or
        # similar for corrupt / non-PPTX files.
        try:
            from pptx import Presentation  # pylint: disable=import-outside-toplevel
        except ImportError:
            raise ImportError(
                "python-pptx is required for PowerPoint processing. "
                + _missing_package_hint("python-pptx")
            )

        # Guard against zip bombs: .pptx is a ZIP container. Check that
        # the total uncompressed size is sane before handing it to python-pptx.

        try:
            with zipfile.ZipFile(pptx_path, "r") as zf:
                total_uncompressed = sum(info.file_size for info in zf.infolist())
                max_uncompressed = 500 * 1024 * 1024  # 500 MB
                if total_uncompressed > max_uncompressed:
                    msg = (
                        f"PowerPoint file too large after decompression: {file_name}\n"
                        f"Uncompressed size: {total_uncompressed / (1024*1024):.0f} MB "
                        f"(limit: {max_uncompressed / (1024*1024):.0f} MB)\n"
                        "The file may be a zip bomb or contain very large embedded media.\n"
                        "Suggestions:\n"
                        "  1. Remove unnecessary images/media to reduce file size\n"
                        "  2. Save as PDF and index the PDF instead"
                    )
                    self.log.error(
                        f"PPTX zip bomb guard: {pptx_path} ({total_uncompressed} bytes uncompressed)"
                    )
                    raise ValueError(msg)
        except zipfile.BadZipFile as e:
            msg = (
                f"Could not read PowerPoint file: {file_name}\n"
                f"Reason: {e}\n"
                "The file appears to be corrupted or not a valid .pptx file.\n"
                "Suggestions:\n"
                "  1. Re-download or re-export the presentation\n"
                "  2. Try opening the file in PowerPoint to confirm it is readable\n"
                "  3. Save as PDF and index the PDF instead"
            )
            self._log_read_failure(
                e, pptx_path, f"Corrupted PPTX (bad zip): {pptx_path}: {e}"
            )
            raise PresentationReadError(msg) from e

        try:
            # A stream, not the path: given a path, python-pptx's is_zipfile
            # check swallows a lock and reports the file as not a package.
            with open(pptx_path, "rb") as stream:
                prs = Presentation(stream)
        except Exception as e:
            msg = (
                f"Could not read PowerPoint file: {file_name}\n"
                f"Reason: {e}\n"
                "The file appears to be corrupted or not a valid .pptx file.\n"
                "Suggestions:\n"
                "  1. Re-download or re-export the presentation\n"
                "  2. Try opening the file in PowerPoint to confirm it is readable\n"
                "  3. Save as PDF and index the PDF instead"
            )
            self._log_read_failure(e, pptx_path, f"Corrupted PPTX {pptx_path}: {e}")
            raise PresentationReadError(msg) from e

        try:
            extract_start = time_module.time()
            total_slides = len(prs.slides)
            self.log.info(f"📊 Extracting text from {total_slides} slides...")

            from gaia.rag.pptx_utils import (  # pylint: disable=import-outside-toplevel
                convert_pptx_to_pdf,
                extract_notes_from_slide,
                extract_text_from_slide,
            )

            # ----------------------------------------------------------
            # Fast path: PPTX → PDF via PowerPoint COM, then existing
            # PDF pipeline.  Captures charts, SmartArt, and visual
            # layout that python-pptx cannot access.
            # ----------------------------------------------------------
            pdf_conversion_path = None
            tmp_dir = None
            try:
                import tempfile as _tempfile

                tmp_dir = _tempfile.mkdtemp(prefix="gaia_pptx_")
                pdf_conversion_path = convert_pptx_to_pdf(
                    str(Path(pptx_path).resolve()), tmp_dir
                )
            except Exception as conv_err:
                self.log.debug("PPTX→PDF conversion not available: %s", conv_err)

            if pdf_conversion_path:
                try:
                    if self.config.show_stats:
                        print(
                            "  📊 Using PowerPoint→PDF conversion for full-fidelity extraction"
                        )
                    self.log.info("Using PowerPoint→PDF conversion for %s", file_name)
                    refresh = {}
                    if previous is not None:
                        refresh = {"previous": previous, "expected_pages": total_slides}
                    pdf_text, pdf_pages, pdf_metadata = self._extract_text_from_pdf(
                        pdf_conversion_path, **refresh
                    )

                    # Append speaker notes (not in PDF render)
                    notes_parts = []
                    for i, slide in enumerate(prs.slides, 1):
                        notes = extract_notes_from_slide(slide)
                        if notes:
                            notes_parts.append(
                                f"\n[Page {i}] **Speaker Notes:**\n{notes}"
                            )
                    if notes_parts:
                        pdf_text += "\n\n" + "\n".join(notes_parts)

                    metadata = {
                        "num_slides": pdf_pages,
                        "vlm_slides": pdf_metadata.get("vlm_pages", 0),
                        "total_images": pdf_metadata.get("total_images", 0),
                        "vlm_checked": pdf_metadata.get("vlm_checked", False),
                        "vlm_available": pdf_metadata.get("vlm_available", False),
                        "unread_image_pages": pdf_metadata.get("unread_image_pages", 0),
                        "failed_image_pages": pdf_metadata.get("failed_image_pages", 0),
                        "pptx_status": "readable",
                        "conversion": "powerpoint_com",
                    }
                    if pdf_metadata.get("vision_errors"):
                        metadata["vision_errors"] = pdf_metadata["vision_errors"]

                    extract_duration = time_module.time() - extract_start
                    self.log.info(
                        f"📝 Extracted {len(pdf_text):,} characters via PDF conversion in {extract_duration:.2f}s"
                    )
                    return pdf_text, pdf_pages, metadata
                except (IndexingStopped, LeaseWaitCancelled, VisionModelFailedError):
                    # The fallback would ask the same broken model again.
                    raise
                except Exception as pdf_err:
                    self.log.warning(
                        "PDF extraction from converted PPTX failed, falling back: %s",
                        pdf_err,
                    )
                finally:
                    import shutil

                    if tmp_dir:
                        shutil.rmtree(tmp_dir, ignore_errors=True)

            # ----------------------------------------------------------
            # Fallback: python-pptx native extraction
            # ----------------------------------------------------------

            # Initialize VLM client (auto-enabled if available)
            vlm = None
            vlm_available = False
            from gaia.rag.pptx_utils import (  # pylint: disable=import-outside-toplevel
                count_images_in_slide,
                extract_images_from_slide,
            )

            try:
                from gaia.llm import (  # pylint: disable=import-outside-toplevel
                    VLMClient,
                )

                if self.config.vlm_model is None:
                    self._note_images_skipped()
                else:
                    vlm = VLMClient(
                        vlm_model=resident_vision_model(
                            self.config.vlm_model, self.config.base_url
                        ),
                        base_url=self.config.base_url,
                    )
                    vlm_available = self.config.use_vlm and vlm.check_availability()

                if vlm_available and self.config.show_stats:
                    print("  🔍 VLM enabled: Will extract text from slide images")
                elif (
                    not vlm_available
                    and self.config.use_vlm
                    and self.config.vlm_model is not None
                    and self.config.show_stats
                ):
                    print("  ⚠️  VLM not available - images will not be processed")
                    print("  📥 To enable VLM image extraction:")
                    print(
                        "     1. Open Lemonade Model Manager (http://localhost:13305)"
                    )
                    print(f"     2. Download model: {self.config.vlm_model}")

            except Exception as vlm_error:
                if self.config.show_stats:
                    print(f"  ⚠️  VLM initialization failed: {vlm_error}")
                self.log.warning(f"VLM initialization failed: {vlm_error}")
                vlm_available = False

            if self.config.show_stats:
                print(f"\n{'='*60}")
                print("  📊 COMPUTE INTENSIVE: PowerPoint Text Extraction")
                print(f"  📊 Total slides: {total_slides}")
                print(f"  ⏱️  Estimated time: {total_slides * 0.2:.1f} seconds")
                if vlm_available:
                    print("  🖼️  VLM: Enabled for image text extraction")
                else:
                    print("  🖼️  VLM: Disabled (text-only extraction)")
                print(f"{'='*60}")

            pages_data = []
            vlm_slides_count = 0
            skipped_vectors = set()
            # Slides whose images the vision model would have read, had it been up.
            unread_image_pages = 0
            failed_image_pages = set()
            unavailable = self._vision_unavailable(vlm_available)
            total_images_processed = 0
            attempts = _VisionAttempts(
                file_name, vlm.vlm_model if vlm else self.config.vlm_model
            )

            for i, slide in enumerate(prs.slides, 1):
                _beat()
                page_start = time_module.time()

                # Step 1: Extract native text from shapes / tables
                slide_text = extract_text_from_slide(slide, slide_num=i)

                # Step 2: Extract speaker notes
                notes_text = extract_notes_from_slide(slide)
                if notes_text:
                    slide_text = (
                        slide_text + "\n\n**Speaker Notes:**\n" + notes_text
                        if slide_text
                        else "**Speaker Notes:**\n" + notes_text
                    )

                # Step 3: Check for images
                has_imgs = False
                num_imgs = 0
                if vlm_available:
                    try:
                        has_imgs, num_imgs = count_images_in_slide(slide)
                    except Exception as e:  # pylint: disable=broad-except
                        failed_image_pages.add(i)
                        self.log.debug(
                            "count_images_in_slide failed on slide %d: %s", i, e
                        )
                elif unavailable:
                    try:
                        if count_images_in_slide(slide)[0]:
                            unread_image_pages += 1
                    except Exception as e:  # pylint: disable=broad-except
                        self.log.debug(
                            "count_images_in_slide failed on slide %d: %s", i, e
                        )
                        unread_image_pages += 1  # may hold images: unknown

                # Step 4: Extract from images if present
                image_texts = []
                if has_imgs and vlm_available:
                    try:
                        unsupported = []
                        images = extract_images_from_slide(
                            slide, slide_num=i, skipped_vectors=unsupported
                        )
                        if images:
                            image_texts = vlm.extract_from_page_images(
                                images, page_num=i
                            )
                            cut_off = _cut_off_error(image_texts)
                            if cut_off is None:
                                attempts.record_read()
                            else:
                                attempts.record_failure(cut_off)
                                image_texts = [
                                    r for r in image_texts if "error" not in r
                                ]
                            if image_texts:
                                vlm_slides_count += 1
                                total_images_processed += len(image_texts)
                        if unsupported and not _missing_image_text(
                            image_texts, num_imgs - len(unsupported)
                        ):
                            skipped_vectors.add(i)
                    except (IndexingStopped, LeaseWaitCancelled):
                        raise
                    except VLMExtractionError as img_error:
                        self.log.warning(
                            f"Image extraction failed on slide {i}: {img_error}"
                        )
                        attempts.record_failure(img_error)
                    except Exception as img_error:
                        self.log.warning(
                            f"Image extraction failed on slide {i}: {img_error}"
                        )
                    # The model numbers only the pictures that reached it.
                    # A skipped picture can shift every later number on the slide.
                    if _missing_image_text(image_texts, num_imgs):
                        failed_image_pages.add(i)

                # Step 5: Merge native text + VLM image texts
                merged_text = self._page_with_captions(
                    slide_text, image_texts, i, previous, failed_image_pages
                )

                pages_data.append(
                    {
                        "page": i,
                        "text": merged_text,
                        "has_images": has_imgs,
                        "num_images": num_imgs,
                        "vlm_used": len(image_texts) > 0,
                    }
                )

                page_duration = time_module.time() - page_start

                if self.config.show_stats:
                    progress_pct = (i / total_slides) * 100
                    avg_time = (time_module.time() - extract_start) / i
                    eta = avg_time * (total_slides - i)
                    vlm_indicator = " 🖼️" if len(image_texts) > 0 else ""
                    print(
                        f"  📊 Slide {i}/{total_slides} ({progress_pct:.0f}%){vlm_indicator} | "
                        f"⏱️  {page_duration:.2f}s | ETA: {eta:.1f}s" + " " * 10,
                        end="\r",
                        flush=True,
                    )

            # Cleanup VLM
            if vlm_available and vlm:
                try:
                    vlm.cleanup()
                except Exception as e:  # pylint: disable=broad-except
                    self.log.debug("VLM cleanup failed: %s", e)

            extract_duration = time_module.time() - extract_start

            # Build full text — uses [Page N] markers for downstream compatibility
            # with chunking/retrieval code that parses [Page N] patterns.
            full_text = "\n\n".join(
                [f"[Page {p['page']}]\n{p['text']}" for p in pages_data]
            )

            if self.config.show_stats:
                print(
                    f"\n  ✅ Extracted {len(full_text):,} characters from {total_slides} slides"
                )
                slides_per_sec = (
                    total_slides / extract_duration
                    if extract_duration > 0
                    else float("inf")
                )
                print(
                    f"  ⏱️  Total extraction time: {extract_duration:.2f}s ({slides_per_sec:.1f} slides/sec)"
                )
                print(f"  💾 Text size: {len(full_text) / 1024:.1f} KB")
                if vlm_slides_count > 0:
                    print(
                        f"  🖼️  VLM enhanced: {vlm_slides_count} slides, {total_images_processed} images"
                    )
                print(f"{'='*60}\n")

            self.log.info(
                f"📝 Extracted {len(full_text):,} characters in {extract_duration:.2f}s (VLM: {vlm_slides_count} slides)"
            )

            # Check for empty presentation
            has_any_content = any((p["text"] or "").strip() for p in pages_data)
            if not has_any_content:
                msg = (
                    f"No extractable text in PowerPoint: {file_name}\n"
                    f"The file has {total_slides} slide(s) but none contained text.\n"
                    "Suggestions:\n"
                    "  1. Ensure the presentation has text content (not just images)\n"
                    + self._read_images_remedy("  2. ")
                    + "\n  3. Save as PDF and index the PDF instead"
                )
                self.log.error(f"Empty PPTX (no text): {pptx_path}")
                raise ValueError(msg)

            metadata = {
                "num_slides": total_slides,
                "vlm_slides": vlm_slides_count,
                "total_images": total_images_processed,
                "unread_image_pages": unread_image_pages,
                "failed_image_pages": len(failed_image_pages),
                "vlm_checked": True,
                "vlm_available": vlm_available,
                "pptx_status": "readable",
            }

            if attempts.failures:
                metadata["vision_errors"] = attempts.failures
            if failed_image_pages and failed_image_pages.issubset(skipped_vectors):
                metadata["only_unsupported_vectors"] = True
            return full_text, total_slides, metadata
        except (ValueError, IndexingStopped):
            raise
        except Exception as e:
            self.log.error(f"Error reading PPTX {pptx_path}: {e}")
            raise

    def _page_with_captions(
        self,
        native: str,
        images: list,
        number: int,
        previous: Optional[dict],
        incomplete: set,
    ) -> str:
        """Keep all the saved captions on a slide if a picture was lost.

        The model numbers only the pictures it received. A missing picture
        can shift every later number, even when a caption still has that number.
        """
        if previous is not None:
            images = [image for image in images if image["text"].strip()]
            saved = previous.get(str(number))
            if saved:
                current = {str(image["image_num"]) for image in images}
                if number in incomplete or not _picture_numbers(saved) <= current:
                    incomplete.add(number)
                    return f"{native.strip()}\n\n---\n\n{saved}"
        return self._merge_page_texts(native, images, number)

    def _merge_page_texts(
        self, pypdf_text: str, image_texts: list, page_num: int
    ) -> str:
        """
        Merge pypdf text + VLM image texts.

        Args:
            pypdf_text: Text extracted by pypdf
            image_texts: List of dicts from VLM extraction (each has 'image_num' and 'text')
            page_num: Page number for logging

        Returns:
            Merged text with image content clearly marked
        """
        parts = []

        # Add pypdf text first (if any)
        if pypdf_text.strip():
            parts.append(pypdf_text.strip())

        # Add VLM-extracted image content (if any)
        if image_texts:
            parts.append("\n\n---\n")
            parts.append(f"[Page {page_num}]\n**Content Extracted from Images:**\n")

            for img_data in image_texts:
                parts.append(
                    f"\n[Page {page_num}] ### 🖼️ IMAGE {img_data['image_num']}\n\n"
                )

                # Clean up the VLM text for better structure
                image_text = img_data["text"].strip()

                # Ensure proper line breaks for list items (general pattern)
                # Look for patterns like "- text" or "* text" or "1. text"
                image_text = re.sub(r"(?<!\n)([•\-\*]|\d+\.)\s+", r"\n\1 ", image_text)

                # Add double newline after what looks like a heading
                # (line ending with colon or short line followed by longer text)
                lines = image_text.split("\n")
                formatted_lines = []
                for i, line in enumerate(lines):
                    formatted_lines.append(line)
                    # Add extra newline after lines that look like headers
                    if line.strip().endswith(":") and i < len(lines) - 1:
                        formatted_lines.append("")

                image_text = "\n".join(formatted_lines)

                parts.append(image_text)
                parts.append("\n\n")

        return "\n".join(parts)

    def _llm_based_chunking(
        self, text: str, chunk_size: int, overlap: int
    ) -> List[str]:
        """
        Use LLM to intelligently identify chunk boundaries.

        The LLM analyzes the text structure and suggests optimal split points
        that preserve semantic meaning and context.

        Raises:
            RuntimeError: If the LLM call fails or returns no usable split list.
        """
        self.log.info("🤖 Using LLM for intelligent text chunking...")

        chunks = []

        # Approximate: 1 token ≈ 4 characters
        max_chunk_chars = chunk_size * 4
        segment_size = max_chunk_chars * 3
        overlap_chars = overlap * 4
        text_length = len(text)
        position = 0

        while position < text_length:
            segment_end = min(position + segment_size, text_length)
            if segment_end < text_length:
                boundary = self._last_whitespace(text, position + 1, segment_end)
                if boundary > position:
                    segment_end = boundary
            segment = text[position:segment_end]

            prompt = f"""You are a document chunking expert. Your task is to identify optimal points to split the following text into chunks.

The text should be split into chunks of approximately {chunk_size} tokens (roughly {max_chunk_chars} characters each).

IMPORTANT RULES:
1. Keep semantic units together (complete thoughts, paragraphs, sections)
2. Never split in the middle of sentences
3. Preserve context - each chunk should be understandable on its own
4. Keep related information together (e.g., a heading with its content)
5. For lists, try to keep the list introduction with at least some items

Text to chunk ({len(segment)} characters):
---
{segment}
---

Please identify the CHARACTER POSITIONS where the text should be split.
Return ONLY a JSON array of split positions, like: [245, 502, 847]
These positions indicate where to split the text."""

            try:
                response_data = self.llm_client.completions(
                    model=self.config.model,
                    prompt=prompt,
                    temperature=0.0,  # Low temperature for deterministic chunking
                    max_tokens=500,
                )
                response = response_data["choices"][0]["text"]
                split_positions = self._parse_split_positions(response)
            except Exception as e:
                raise RuntimeError(
                    f"LLM chunking failed for characters {position}-{segment_end} "
                    f"with model {self.config.model}: {type(e).__name__}: {e}. "
                    "Check that Lemonade Server is running and the model is "
                    "available, or disable use_llm_chunking."
                ) from e

            last_pos = 0
            for split_pos in sorted(set(split_positions)) + [len(segment)]:
                if last_pos < split_pos <= len(segment):
                    chunks.extend(
                        self._split_oversized_chunk(
                            segment[last_pos:split_pos], max_chunk_chars
                        )
                    )
                    last_pos = split_pos

            if segment_end == text_length:
                break
            next_start = segment_end - overlap_chars
            boundary = self._last_whitespace(text, next_start, segment_end)
            if boundary >= next_start:
                next_start = boundary + 1
            position = max(next_start, position + 1)

        return chunks

    @staticmethod
    def _last_whitespace(text: str, start: int, end: int) -> int:
        """Index of the last whitespace in text[start:end], or -1."""
        return max(text.rfind(ws, max(start, 0), end) for ws in " \n\t")

    @staticmethod
    def _parse_split_positions(response: str) -> List[int]:
        """Extract the JSON array of split positions from an LLM response."""
        match = re.search(r"\[\s*-?\d+(?:\s*,\s*-?\d+)*\s*\]|\[\s*\]", response)
        if match is None:
            raise ValueError(f"no JSON array in LLM response: {response[:200]!r}")
        positions = json.loads(match.group(0))
        return [p for p in positions if isinstance(p, int) and not isinstance(p, bool)]

    @staticmethod
    def _split_oversized_chunk(text: str, max_chars: int) -> List[str]:
        """Split text at whitespace so no piece exceeds max_chars."""
        pieces = []
        text = text.strip()
        while len(text) > max_chars:
            cut = RAGSDK._last_whitespace(text, 0, max_chars + 1)
            if cut <= 0:
                cut = max_chars
            pieces.append(text[:cut].strip())
            text = text[cut:].strip()
        if text:
            pieces.append(text)
        return pieces

    def _extract_text_from_text_file(self, file_path: str) -> str:
        """Extract text from text-based file (txt, md, etc.)."""
        try:
            with self._safe_open(file_path, "rb") as f:
                data = f.read()

            try:
                text = decode_text(data)[0]
            except UnicodeDecodeError as exc:
                raise ValueError(
                    f"Failed to decode file: {file_path}\n"
                    f"Tried encodings: {TRIED_ENCODINGS}\n"
                    "Suggestions:\n"
                    "  1. Convert the file to UTF-8 encoding\n"
                    "  2. Check if the file is corrupted\n"
                    "  3. Ensure the file is a text file (not binary)"
                ) from exc

            if self.config.show_stats:
                print(f"  ✅ Loaded text file ({len(text):,} characters)")

            self.log.info(f"📝 Extracted {len(text):,} characters from text file")
            return text.strip()
        except Exception as e:
            self._log_read_failure(
                e, file_path, f"Error reading text file {file_path}: {e}"
            )
            raise

    def _extract_text_from_csv(self, csv_path: str, delimiter: str = ",") -> str:
        """Extract text from a CSV or TSV file."""
        fmt = "TSV" if delimiter == "\t" else "CSV"
        try:
            import csv

            text_parts = []

            from io import StringIO

            with self._safe_open(csv_path, "rb") as f:
                data = f.read()

            try:
                decoded = decode_text(data)[0]
            except UnicodeDecodeError as exc:
                raise ValueError(
                    f"Failed to decode {fmt} file: {csv_path}\n"
                    f"Tried encodings: {TRIED_ENCODINGS}\n"
                    "Suggestions:\n"
                    f"  1. Save the {fmt} file with UTF-8 encoding in Excel/LibreOffice\n"
                    f"  2. Check if the file is a valid {fmt} (not corrupted)\n"
                    "  3. Try opening and re-saving in a text editor"
                ) from exc

            # Let csv handle record boundaries, including CR and quoted newlines.
            reader = csv.reader(StringIO(decoded, newline=""), delimiter=delimiter)
            header = next((row for row in reader if any(c.strip() for c in row)), None)
            if header is None:
                raise ValueError(f"{fmt} file is empty")

            text_parts.append(
                one_line(f"{_CSV_HEADER_PREFIX}{', '.join(header)}") + "\n"
            )

            # Convert rows to readable text
            for row in reader:
                # Create a readable row format
                row_text = []
                for i, cell in enumerate(row):
                    if i < len(header):
                        row_text.append(f"{header[i]}: {cell}")
                    else:
                        row_text.append(cell)
                text_parts.append(one_line(" | ".join(row_text)))

            text = "\n".join(text_parts)

            row_count = len(text_parts)  # Header plus one entry per data record.
            if self.config.show_stats:
                print(
                    f"  ✅ Loaded {fmt} file ({row_count} rows, {len(header)} columns)"
                )

            self.log.info(f"📊 Extracted {row_count} rows from {fmt}")
            return text
        except Exception as e:
            self._log_read_failure(e, csv_path, f"Error reading {fmt} {csv_path}: {e}")
            raise

    def _extract_text_from_json(self, json_path: str) -> str:
        """Extract text from JSON file.

        With ``config.json_loader`` set, each record of the configured array
        becomes its own ``=== JSON record N ===`` block (metadata lines, a
        blank line, then content) that :meth:`_chunk_json_records` chunks
        record by record.
        """
        try:
            # Use _safe_open to prevent symlink attacks
            with self._safe_open(json_path, "rb") as f:
                data = json.load(f)

            loader = self.config.json_loader
            if loader is None:
                text = "\n".join(_json_to_text_lines(data))
            else:
                text = self._render_json_records(data, loader, Path(json_path).name)

            if self.config.show_stats:
                print(f"  ✅ Loaded JSON file ({len(text):,} characters)")

            self.log.info(f"📝 Extracted {len(text):,} characters from JSON")
            return text
        except Exception as e:
            self._log_read_failure(e, json_path, f"Error reading JSON {json_path}: {e}")
            raise

    def _render_json_records(self, data, loader: JsonLoaderConfig, source: str) -> str:
        blocks = []
        empty = 0
        for record in _json_records(data, loader, source):
            content = [
                _json_value_text(record.get(name)) for name in loader.content_fields
            ]
            body = "\n\n".join(part for part in content if part)
            # A content line shaped like a record marker would split the record.
            body = _JSON_MARKER_LINE.sub(" ", body)
            if not body:
                empty += 1
                continue
            header = [
                f"{name}: {_json_metadata_value(record[name])}"
                for name in loader.metadata_fields
                if name in record and _json_metadata_value(record[name])
            ]
            blocks.append(
                f"=== JSON record {len(blocks) + 1} ===\n"
                + "\n".join(header)
                + "\n\n"
                + body
            )
        if not blocks:
            raise ValueError(
                f"{source}: none of its records has text in content_fields "
                f"{loader.content_fields}. Check the field names in "
                "JsonLoaderConfig.content_fields."
            )
        if empty:
            self.log.warning(
                f"{source}: skipped {empty} record(s) with no text in "
                f"{loader.content_fields}"
            )
        return "\n\n".join(blocks)

    def _chunk_json_records(self, text: str) -> List[str]:
        """Chunk each record on its own, prefixing every chunk with its metadata."""
        chunks = []
        for block in _JSON_RECORD_MARKER.split(text):
            if not block.strip():
                continue
            header, _, body = block.partition("\n\n")
            room = EMBED_MAX_CHARS - (len(header) + 1 if header else 0)
            if room < EMBED_MAX_CHARS // 2:
                raise ValueError(
                    f"A JSON record's metadata_fields render to {len(header)} "
                    f"chars, over half the embedder's {EMBED_MAX_CHARS}-char "
                    "input. List fewer or shorter JsonLoaderConfig.metadata_fields."
                )
            for chunk in self._split_text_into_chunks(body):
                for piece in split_for_embedding(chunk, room):
                    chunks.append(f"{header}\n{piece}" if header else piece)
        return chunks

    def _chunk_csv_rows(self, text: str, source: str) -> List[str]:
        """Chunk :meth:`_extract_text_from_csv` text by whole rows, header first.

        Each chunk is the ``Columns: ...`` line and then consecutive rows up to
        ``chunk_size`` tokens. A header wider than a quarter of a chunk is left
        off: every row line already names its columns, and repeating it would
        crowd the rows out.
        """
        header, _, body = text.partition("\n")
        header = header.strip()
        if not header.startswith(_CSV_HEADER_PREFIX):
            raise ValueError(
                f"{source}: expected the extracted table to start with a "
                f"'{_CSV_HEADER_PREFIX}' line, got {header[:80]!r}. "
                "This is a bug in GAIA's CSV reader; please report it at "
                "https://github.com/amd/gaia/issues"
            )
        chunk_tokens = self.config.chunk_size
        header_tokens = estimate_tokens(header)
        if header_tokens * 4 > chunk_tokens or len(header) * 4 > EMBED_MAX_CHARS:
            self.log.info(
                f"{source}: its {len(header)}-char column list is too wide to "
                "repeat in every chunk; each row already names its columns"
            )
            prefix = ""
        else:
            prefix = header + "\n"
        row_tokens = chunk_tokens - (header_tokens if prefix else 0)
        row_chars = EMBED_MAX_CHARS - len(prefix)

        chunks: List[str] = []

        def emit(rows: List[str]) -> None:
            for piece in split_for_embedding("\n".join(rows), row_chars):
                chunks.append(prefix + piece)

        rows: List[str] = []
        tokens = chars = 0
        for line in body.split("\n"):
            line = line.strip()
            if not line:
                continue
            line_tokens = estimate_tokens(line)
            if rows and (
                tokens + line_tokens > row_tokens or chars + len(line) + 1 > row_chars
            ):
                emit(rows)
                rows, tokens, chars = [], 0, 0
            if line_tokens > row_tokens or len(line) > row_chars:
                # One row longer than a chunk: cut it, header on every piece.
                max_chars = row_chars
                if line_tokens > row_tokens:
                    max_chars = min(max_chars, row_tokens * len(line) // line_tokens)
                for piece in _cut_long_line(line, max(1, max_chars)):
                    emit([piece])
                continue
            rows.append(line)
            tokens += line_tokens
            chars += len(line) + 1
        if rows:
            emit(rows)
        if not chunks:
            # Header-only file: its column names are all there is to search.
            chunks = split_for_embedding(header)
        self.log.info(f"📦 Created {len(chunks)} row chunks from {source}")
        return chunks

    def _extract_text_from_xlsx(self, xlsx_path: str) -> str:
        """Extract text from an Excel .xlsx workbook using openpyxl.

        Raises:
            SpreadsheetReadError: The file is not a readable .xlsx workbook
                (``corrupted``), is a legacy .xls or password-protected one
                (``unsupported_workbook``), unpacks past the size, row or cell
                caps (``workbook_too_large``), or has no cell values
                (``empty_file``).
            ImportError: openpyxl is not installed.
        """
        try:
            import openpyxl  # pylint: disable=import-outside-toplevel
        except ImportError as e:
            raise ImportError(
                "openpyxl is required to read Excel files. "
                + _missing_package_hint("openpyxl")
            ) from e
        from xml.etree.ElementTree import (  # pylint: disable=import-outside-toplevel
            ParseError,
        )

        from openpyxl.utils.exceptions import (  # pylint: disable=import-outside-toplevel
            InvalidFileException,
        )

        name = Path(xlsx_path).name
        legacy = SpreadsheetReadError(
            f"Could not read {name}: it is not in the .xlsx format (a legacy .xls "
            "workbook, or one protected with a password). Open it in Excel, save "
            "a copy as .xlsx without a password, then index that copy.",
            "unsupported_workbook",
        )
        try:
            with open(xlsx_path, "rb") as f:
                magic = f.read(len(_OLE2_MAGIC))
            if magic == _OLE2_MAGIC or Path(xlsx_path).suffix.lower() == ".xls":
                raise legacy
            try:
                uncalculated = _check_xlsx_size(xlsx_path, name)
                wb = openpyxl.load_workbook(xlsx_path, data_only=True)
                formulas = openpyxl.load_workbook(xlsx_path) if uncalculated else None
            except InvalidFileException as e:
                raise legacy from e
            # KeyError: the zip lacks a part every workbook has (xl/workbook.xml).
            except (zipfile.BadZipFile, KeyError, ParseError) as e:
                self.log.warning(f"openpyxl could not open {xlsx_path}: {e!r}")
                raise SpreadsheetReadError(
                    f"Could not read {name}: it is not a valid .xlsx workbook. "
                    "Open it in Excel and save it again as .xlsx, or re-download "
                    "it, then index the new copy.",
                    "corrupted",
                ) from e
            parts = []
            has_values = False

            def _numeric(cell: str) -> bool:
                if isinstance(cell, UncalculatedFormula):
                    return True
                return cell.strip().replace(".", "").replace("-", "").isdigit()

            for sheet in wb.worksheets:
                # iter_rows walks the whole grid, so two far-apart cells are a bomb too.
                if sheet.max_row * sheet.max_column > XLSX_MAX_CELLS:
                    raise _workbook_too_large(
                        name,
                        f"sheet {sheet.title!r} spans {sheet.max_row:,} rows by "
                        f"{sheet.max_column:,} columns",
                    )
                parts.append(f"Sheet: {sheet.title}")

                # Collect rows, skipping entirely blank rows
                rows = []
                row_numbers = []
                source = formulas[sheet.title] if formulas else None
                for number, row in enumerate(sheet.iter_rows(), 1):
                    cells = [
                        one_line(str(c.value)) if c.value is not None else ""
                        for c in row
                    ]
                    if source:
                        for i, c in enumerate(row):
                            if c.value is not None:
                                continue
                            text = uncalculated_formula(c, source.cell(c.row, c.column))
                            if text is not None:
                                cells[i] = text
                    if any(c.strip() for c in cells):
                        rows.append(cells)
                        row_numbers.append(number)
                merged_starts = {
                    (r.min_row, r.min_col)
                    for r in sheet.merged_cells.ranges
                    if r.max_col > r.min_col
                }

                if not rows:
                    continue
                has_values = True

                # Single-cell rows above the header are titles when merged
                # across the table, or when a row of labels then numbers follows.
                first_wide = next(
                    (
                        i
                        for i, r in enumerate(rows)
                        if sum(1 for c in r if c.strip()) > 1
                    ),
                    0,
                )
                merged_titles = all(
                    (row_numbers[i], next(j for j, c in enumerate(r) if c.strip()) + 1)
                    in merged_starts
                    for i, r in enumerate(rows[:first_wide])
                )
                labels_then_numbers = (
                    first_wide + 1 < len(rows)
                    and not any(_numeric(c) for c in rows[first_wide])
                    and any(_numeric(c) for c in rows[first_wide + 1])
                )
                if first_wide and (merged_titles or labels_then_numbers):
                    for row in rows[:first_wide]:
                        parts.append(" ".join(c for c in row if c.strip()))
                    rows = rows[first_wide:]

                # Use first non-empty row as header if it looks like one
                # (contains at least one non-numeric string cell)
                header = rows[0]
                has_header = any(c.strip() and not _numeric(c) for c in header)

                if has_header and len(rows) > 1:
                    parts.append(
                        f"Columns: {', '.join(c for c in header if c.strip())}"
                    )
                    for row in rows[1:]:
                        row_parts = []
                        for i, cell in enumerate(row):
                            col_name = (
                                header[i].strip() if i < len(header) else ""
                            ) or f"Col{i+1}"
                            if cell.strip():
                                row_parts.append(f"{col_name}: {cell}")
                        if row_parts:
                            parts.append(" | ".join(row_parts))
                else:
                    for row in rows:
                        parts.append(" | ".join(c for c in row if c.strip()))

            if not has_values:
                raise SpreadsheetReadError(
                    f"{name} has no cell values to index. Add data to the "
                    "workbook, save it, then index it again.",
                    "empty_file",
                )
            text = "\n".join(parts)

            if self.config.show_stats:
                print(
                    f"  ✅ Loaded Excel file ({len(wb.worksheets)} sheet(s), {len(text):,} chars)"
                )
            self.log.info(
                f"📊 Extracted {len(text):,} characters from Excel file ({len(wb.worksheets)} sheets)"
            )
            return text
        except Exception as e:
            self._log_read_failure(
                e, xlsx_path, f"Error reading Excel file {xlsx_path}: {e}"
            )
            raise

    def _extract_text_from_docx(self, docx_path: str) -> str:
        """Extract text from a Word (.docx) document using python-docx.

        See :func:`gaia.rag.docx_utils.extract_docx_text` for what is walked
        and what is omitted. Corrupt / non-.docx files and a missing
        ``python-docx`` install raise actionable errors, mirroring
        :meth:`_extract_text_from_pptx` (.docx is a ZIP container like .pptx).

        Returns:
            The extracted text as a single string.
        """
        from gaia.rag.docx_utils import (  # pylint: disable=import-outside-toplevel
            extract_docx_text,
        )

        try:
            text = extract_docx_text(docx_path)
        except (ImportError, ValueError) as e:
            self._log_read_failure(
                e, docx_path, f"Error reading Word file {docx_path}: {e}"
            )
            raise

        if self.config.show_stats:
            print(f"  ✅ Loaded Word file ({len(text):,} chars)")
        self.log.info(f"📄 Extracted {len(text):,} characters from Word file")
        return text

    def _extract_text_from_image(self, image_path: str) -> tuple:
        """Read an image file's text with the vision model.

        Each page is sent as the PDF path sends an embedded image, after EXIF
        rotation and flattening transparency onto white. A multi-page TIFF is
        read page by page; other formats (animated GIF included) by their
        first frame. There is no non-VLM path: an image the VLM cannot read
        fails instead of indexing empty or placeholder text.

        Returns:
            (text, metadata) — metadata has vlm_pages and total_images set to
            the number of pages read, and num_pages for a multi-page TIFF.

        Raises:
            ImageExtractionError: VLM turned off or unavailable, the file is not
                a decodable image, it has more than MAX_IMAGE_PAGES pages, or the
                VLM found no text in it.
        """
        from PIL import Image  # pylint: disable=import-outside-toplevel

        from gaia.llm import VLMClient  # pylint: disable=import-outside-toplevel
        from gaia.llm.lemonade_launcher import (  # pylint: disable=import-outside-toplevel
            describe_client_hint,
            describe_start_hint,
        )

        file_name = Path(image_path).name
        if self.config.vlm_model is None:
            raise ImageExtractionError(
                f"Cannot index image {file_name}: {self._vision_off()}"
            )
        model = (
            resident_vision_model(self.config.vlm_model, self.config.base_url)
            if self.config.use_vlm
            else self.config.vlm_model
        )

        if not self.config.use_vlm:
            raise ImageExtractionError(
                f"Cannot index image {file_name}: image text extraction is off "
                "(RAGConfig.use_vlm=False).\n"
                "Images are read by the vision model; set use_vlm=True to index them."
            )

        # Outside the try: a locked file must reach index_document as PermissionError.
        raw = Path(image_path).read_bytes()
        try:
            with Image.open(io.BytesIO(raw)) as img:
                pages = _image_pages_for_vlm(img, file_name)
        except ImageExtractionError:
            raise
        except (OSError, ValueError, Image.DecompressionBombError) as e:
            self.log.error(f"Unreadable image {image_path}: {e}")
            raise ImageExtractionError(
                f"Could not read image: {file_name}\n"
                f"Reason: {e}\n"
                "The file appears to be corrupted or not a supported image.\n"
                "Re-export it as PNG or JPEG and index it again."
            ) from e

        vlm = VLMClient(vlm_model=model, base_url=self.config.base_url)
        if not vlm.check_availability():
            try:
                vlm.client.health_check()
            except Exception as e:  # pylint: disable=broad-except
                if not _is_connection_failure(e):
                    raise ImageExtractionError(
                        f"Cannot index image {file_name}: Lemonade Server at "
                        f"{vlm.server_url} returned an error: {e}\n"
                        "Check the Lemonade Server log, then index the image again."
                    ) from e
                raise ImageExtractionError(
                    f"Cannot index image {file_name}: Lemonade Server isn't "
                    f"reachable at {vlm.server_url}.\n"
                    f"{describe_start_hint().instruction}\n"
                    "Then index the image again."
                ) from e
            # Reachable, so the model is what's missing.
            pull = describe_client_hint("pull", model).instruction
            raise ImageExtractionError(
                f"Cannot index image {file_name}: vision model {model} is not "
                f"available at {vlm.server_url}.\n"
                "Images are indexed by reading their text with the vision model.\n"
                "To fix:\n"
                f"  1. Download it. {pull}\n"
                f"     Or download {model} in the Lemonade Model Manager "
                f"({vlm.server_url}).\n"
                "  2. Index the image again."
            )
        model = vlm.vlm_model

        if self.config.show_stats:
            print(f"  🖼️  Reading image text with {model} ({len(pages)} page(s))...")
        page_texts = []
        cut_off = {}
        try:
            for page_num, page in enumerate(pages, 1):
                _beat()
                try:
                    results = vlm.extract_from_page_images([page], page_num=page_num)
                except VisionAnswerCutOffError as e:
                    cut_off[page_num] = str(e)
                    results = []
                page_texts.append(
                    "\n\n".join(r["text"].strip() for r in results).strip()
                )
        except VLMExtractionError as e:
            raise ImageExtractionError(
                f"Could not read text from image {file_name}: {e}"
            ) from e
        finally:
            vlm.cleanup()

        if len(pages) == 1:
            text = page_texts[0]
        else:
            text = "\n\n".join(
                f"[Page {i}]\n{t}" for i, t in enumerate(page_texts, 1) if t
            )
        if not text.strip():
            if cut_off:
                raise ImageExtractionError(
                    f"Could not read text from image {file_name}: "
                    f"{next(iter(cut_off.values()))}"
                )
            raise ImageExtractionError(
                f"No text found in image: {file_name}\n"
                f"The vision model ({model}) read the image but returned no text."
            )

        self.log.info(
            f"🖼️  Extracted {len(text):,} characters from {file_name} "
            f"({len(pages)} page(s))"
        )
        metadata = {
            "num_pages": len(pages) if len(pages) > 1 else None,
            "vlm_pages": len(pages),
            "total_images": len(pages),
            "vlm_checked": True,
            "vlm_available": True,
        }
        if cut_off:
            # vision_errors keeps a reread from replacing fuller saved text.
            metadata.update(
                pdf_status="degraded",
                degraded_pages=list(cut_off),
                page_warnings=cut_off,
                vision_errors=len(cut_off),
            )
        return text, metadata

    def _extract_text_from_epub(self, epub_path: str) -> tuple:
        """Extract an EPUB book's text; returns ``(text, num_chapters)``."""
        from gaia.rag.epub_utils import (  # pylint: disable=import-outside-toplevel
            extract_epub_text,
        )

        try:
            text, num_chapters = extract_epub_text(epub_path)
        except ValueError as e:
            self.log.error(f"Error reading EPUB file {epub_path}: {e}")
            raise

        if self.config.show_stats:
            print(f"  ✅ Loaded EPUB ({num_chapters} chapters, {len(text):,} chars)")
        self.log.info(
            f"📖 Extracted {len(text):,} characters from EPUB ({num_chapters} chapters)"
        )
        return text, num_chapters

    def _extract_text_from_html(self, html_path: str) -> str:
        """A web page's readable text, without its markup, scripts or embedded JSON."""
        try:
            with self._safe_open(html_path, "rb") as f:
                markup = f.read()
            text = extract_html_text(html_path, markup)
        except Exception as e:
            self._log_read_failure(
                e, html_path, f"Error reading HTML file {html_path}: {e}"
            )
            raise
        self.log.info(
            f"🌐 Extracted {len(text):,} characters of text from "
            f"{len(markup):,} bytes of HTML"
        )
        return text

    def _extract_and_chunk(self, file_path: str, file_type: str) -> tuple:
        """Read *file_path* and cut it into chunks: ``(text, metadata, chunks)``.

        Runs through ``self.extraction_runner`` when the host set one and the
        format allows it (``runner(config, file_path, heartbeat)``), so a big
        spreadsheet is read in another process; else here. ``chunks`` is
        empty when the text is blank.
        """
        runner = self.extraction_runner
        if runner is not None and file_type in OFFLOADABLE_EXTENSIONS:
            return runner(self.config, file_path, _beat)
        return self._extract_and_chunk_here(file_path, file_type)

    def _extract_and_chunk_here(self, file_path: str, file_type: str) -> tuple:
        """:meth:`_extract_and_chunk` in this process."""
        text, file_metadata = self._extract_text_from_file(file_path)
        if not text.strip():
            return text, file_metadata, []
        if file_type == ".json" and self.config.json_loader is not None:
            new_chunks = self._chunk_json_records(text)
        elif file_type in (".csv", ".tsv"):
            new_chunks = self._chunk_csv_rows(text, Path(file_path).name)
        else:
            new_chunks = self._split_text_into_chunks(text)
        return text, file_metadata, new_chunks

    def _extract_text_from_file(self, file_path: str, *, previous=None) -> tuple:
        """
        Extract text from file based on type.

        Returns:
            (text, metadata_dict) tuple where metadata_dict contains:
            - num_pages: int (for PDFs/PPTX) or None
            - vlm_pages: int (for PDFs/PPTX/images with VLM) or None
            - total_images: int (for PDFs/PPTX/images with VLM) or None
        """
        file_type = self._get_file_type(file_path)
        metadata = {"num_pages": None, "vlm_pages": None, "total_images": None}
        if file_type in _READER_VERSIONS:
            metadata["reader_version"] = _READER_VERSIONS[file_type]

        # PDF files
        if file_type == ".pdf":
            text, num_pages, pdf_metadata = self._extract_text_from_pdf(
                file_path, previous=previous
            )
            metadata["num_pages"] = num_pages
            metadata["vlm_pages"] = pdf_metadata.get("vlm_pages", 0)
            metadata["total_images"] = pdf_metadata.get("total_images", 0)
            metadata.update(_vision_record(pdf_metadata))
            # Carry the degraded-page report up. Dropping it here is what made
            # "which pages are incomplete" a log line nobody could act on.
            metadata["pdf_status"] = pdf_metadata.get("pdf_status", "readable")
            if pdf_metadata.get("degraded_pages"):
                metadata["degraded_pages"] = pdf_metadata["degraded_pages"]
                metadata["page_warnings"] = pdf_metadata.get("page_warnings", {})
            if pdf_metadata.get("damaged_pages"):
                metadata["damaged_pages"] = pdf_metadata["damaged_pages"]
            if pdf_metadata.get("partly_read_pages"):
                metadata["partly_read_pages"] = pdf_metadata["partly_read_pages"]
            return text, metadata

        # PowerPoint files
        elif file_type == ".pptx":
            text, num_slides, pptx_metadata = self._extract_text_from_pptx(
                file_path, previous=previous
            )
            metadata["num_pages"] = num_slides
            metadata["vlm_pages"] = pptx_metadata.get("vlm_slides", 0)
            metadata["total_images"] = pptx_metadata.get("total_images", 0)
            metadata.update(_vision_record(pptx_metadata))
            return text, metadata

        # Image files (read by the vision model)
        elif file_type in IMAGE_EXTENSIONS:
            return self._extract_text_from_image(file_path)

        # Text-based files
        elif file_type in TEXT_DOCUMENT_EXTENSIONS:
            return self._extract_text_from_text_file(file_path), metadata

        # CSV and TSV files
        elif file_type in (".csv", ".tsv"):
            return (
                self._extract_text_from_csv(
                    file_path, delimiter="\t" if file_type == ".tsv" else ","
                ),
                metadata,
            )

        # JSON files
        elif file_type == ".json":
            return self._extract_text_from_json(file_path), metadata

        # Excel files
        elif file_type == ".xlsx":
            return self._extract_text_from_xlsx(file_path), metadata

        # Word files
        elif file_type == ".docx":
            return self._extract_text_from_docx(file_path), metadata

        # E-books
        elif file_type == ".epub":
            text, num_chapters = self._extract_text_from_epub(file_path)
            metadata["num_chapters"] = num_chapters
            return text, metadata

        elif file_type in UNSUPPORTED_DOCUMENTS:
            raise ValueError(unsupported_document_message(file_path, file_type))

        elif file_type in HTML_EXTENSIONS:
            metadata["html_text"] = True
            return self._extract_text_from_html(file_path), metadata

        elif file_type in SETTINGS_EXTENSIONS:
            metadata["secrets_masked"] = _SETTINGS_MASK
            text = self._extract_text_from_text_file(file_path)
            return redact_config_secrets(text), metadata

        # Code files (treat as text for Q&A purposes)
        elif file_type in CODE_EXTENSIONS:
            self.log.info(f"Indexing code/web file: {file_type}")
            return self._extract_text_from_text_file(file_path), metadata

        # Unknown file type - try as text
        else:
            self._refuse_binary(file_path, file_type)
            self.log.warning(
                f"Unknown file type {file_type}, attempting to read as text"
            )
            return self._extract_text_from_text_file(file_path), metadata

    def _refuse_binary(self, file_path: str, file_type: str) -> None:
        """Raise when *file_path* holds binary data; latin-1 would "decode" it as garbage."""
        with self._safe_open(file_path, "rb") as f:
            head = f.read(8192)
        has_nul = b"\x00" in head
        for bom, encoding in _TEXT_BOM_ENCODINGS:
            if head.startswith(bom):
                # UTF-16/32 text is full of NUL bytes; judge its decoded form.
                decoder = codecs.getincrementaldecoder(encoding)()
                try:
                    has_nul = "\x00" in decoder.decode(head, final=False)
                except UnicodeDecodeError:
                    return  # the text decoder reports the bad encoding
                break
        if has_nul:
            raise ValueError(
                f"Cannot index {Path(file_path).name}: it is a binary file, not "
                f"text, and GAIA has no reader for {file_type} files.\n"
                "Supported: PDF, Word (.docx), PowerPoint (.pptx), Excel (.xlsx), "
                "EPUB, images (PNG, JPG, ...), plain text, Markdown, CSV, JSON, HTML "
                "and source code. "
                "Convert the file to one of these (PDF works for most documents) "
                "and index that copy."
            )

    def _split_text_into_chunks(self, text: str) -> List[str]:
        """
        Split text into semantic chunks using LLM intelligence when available.

        Uses intelligent splitting that:
        - Leverages LLM to identify natural semantic boundaries when
          use_llm_chunking is set (LLM failures raise; no heuristic fallback)
        - Otherwise uses structural heuristics
        - Respects natural document boundaries (paragraphs, sections)
        - Keeps semantic units together
        - Maintains context with overlap

        This dramatically improves Q&A quality over naive word splitting.
        """
        self.log.info("📝 Splitting text into semantic chunks...")

        chunks = []
        chunk_size_tokens = self.config.chunk_size
        overlap_tokens = self.config.chunk_overlap

        if self.config.use_llm_chunking:
            if self.llm_client is None:
                from gaia.llm.lemonade_client import LemonadeClient

                self.llm_client = LemonadeClient(base_url=self.config.base_url)
                self.log.info("✅ Initialized LLM client for intelligent chunking")

            return self._fit_chunks_to_embedder(
                self._llm_based_chunking(text, chunk_size_tokens, overlap_tokens)
            )

        # Heuristic-based chunking

        # STEP 1: Identify and protect VLM content blocks as atomic units
        # VLM content starts with "[Page X] ### 🖼️ IMAGE" and continues until next image or end
        # We'll mark these sections to prevent splitting during paragraph processing
        vlm_pattern = r"\[Page \d+\] ### 🖼️ IMAGE \d+.*?(?=\[Page \d+\] ### 🖼️ IMAGE|\[Page \d+\]\n(?!### 🖼️)|\Z)"

        # Find all VLM image blocks and replace them with placeholders temporarily
        vlm_blocks = []
        protected_text = text
        for i, match in enumerate(re.finditer(vlm_pattern, text, re.DOTALL)):
            placeholder = f"<<<VLM_BLOCK_{i}>>>"
            block = match.group(0)
            content = block.rstrip()
            vlm_blocks.append({"placeholder": placeholder, "content": content})
            # Keep the whitespace after the block, or restoring it fuses its last
            # word to the next image or page marker.
            protected_text = protected_text.replace(
                block, placeholder + block[len(content) :], 1
            )

        # STEP 2: Identify natural document boundaries
        # Look for markdown headers, section breaks, or significant whitespace
        # Use protected_text which has VLM blocks replaced with placeholders
        lines = protected_text.split("\n")
        sections = []
        current_section = []

        for i, line in enumerate(lines):
            # Detect section boundaries:
            # 1. Markdown headers (# Header, ## Header, ### Header)
            # 2. Lines that look like titles (short, possibly capitalized)
            # 3. Horizontal rules (---, ===, ___)
            # 4. Significant whitespace gaps

            is_boundary = False

            # Check for markdown headers
            if line.strip().startswith("#"):
                is_boundary = True
            # Check for horizontal rules
            elif re.match(r"^[\-=_]{3,}$", line.strip()):
                is_boundary = True
            # Check for lines that look like section titles (short, might be all caps)
            elif line.strip() and len(line.strip()) < 100 and i > 0:
                # If previous line was empty and next line exists and is not empty
                prev_empty = i > 0 and not lines[i - 1].strip()
                next_exists = i < len(lines) - 1
                next_not_empty = next_exists and lines[i + 1].strip()

                # Heuristic: likely a section header if surrounded by whitespace
                if prev_empty and next_not_empty:
                    # Additional check: does it look like a title?
                    # (starts with capital, no ending punctuation, relatively short)
                    if line.strip()[0].isupper() and line.strip()[-1] not in ".!?,;":
                        is_boundary = True

            if is_boundary and current_section:
                # Save the current section
                sections.append("\n".join(current_section))
                current_section = [line]
            else:
                current_section.append(line)

        # Don't forget the last section
        if current_section:
            sections.append("\n".join(current_section))

        # If we didn't find many sections, try paragraph-based splitting
        if len(sections) <= 3:
            # Split by double newlines (paragraphs)
            paragraphs = re.split(r"\n\s*\n", text)
            # Filter out empty paragraphs
            paragraphs = [p.strip() for p in paragraphs if p.strip()]
        else:
            paragraphs = sections

        # STEP 3: Mark paragraphs that are VLM content (should not be split)
        vlm_paragraphs = set()
        for idx, para in enumerate(paragraphs):
            # Check if this paragraph contains VLM markers
            if (
                "### 🖼️ IMAGE" in para
                or "**Content Extracted from Images:**" in para
                or any(block["placeholder"] in para for block in vlm_blocks)
            ):
                vlm_paragraphs.add(idx)
                self.log.debug(
                    f"Paragraph {idx} marked as VLM content (will keep atomic)"
                )

        current_chunk = []
        current_size = 0

        for idx, para in enumerate(paragraphs):
            para = para.strip()
            if not para:
                continue

            # Estimate tokens (rough: 1 token ≈ 4 characters)
            para_tokens = estimate_tokens(para)

            # Check if this is VLM content - if so, keep it atomic
            is_vlm_content = idx in vlm_paragraphs

            # If single paragraph exceeds chunk size AND it's not VLM content, split by sentences
            if para_tokens > chunk_size_tokens and not is_vlm_content:
                sentences = self._split_long_paragraph(para)

                for sentence in sentences:
                    # Even a one-character cut must use some of the budget.
                    # Otherwise gluing the pieces can rebuild the entire line.
                    sentence_tokens = max(1, estimate_tokens(sentence))

                    # If adding this sentence exceeds chunk size, save current chunk
                    if (
                        current_size + sentence_tokens > chunk_size_tokens
                        and current_chunk
                    ):
                        chunks.append(join_pieces(current_chunk))

                        # Keep overlap (last few sentences)
                        overlap_text = join_pieces(current_chunk)
                        overlap_actual = estimate_tokens(overlap_text)
                        if overlap_actual > overlap_tokens:
                            # Trim to overlap size
                            current_chunk = self._get_last_n_tokens(
                                overlap_text, overlap_tokens
                            ).split()
                            current_size = overlap_tokens
                        else:
                            current_chunk = []
                            current_size = 0

                    if isinstance(sentence, _Glued) and current_chunk:
                        current_chunk[-1] += sentence
                    else:
                        current_chunk.append(str(sentence))
                    current_size += sentence_tokens
            else:
                # Small paragraph - try to keep intact
                # SPECIAL CASE: If this is VLM content, keep it atomic even if it exceeds chunk size
                if is_vlm_content:
                    if current_chunk:
                        # Save current chunk before adding VLM content
                        chunks.append(join_pieces(current_chunk))
                        current_chunk = []
                        current_size = 0

                    # Add VLM content as its own chunk (atomic, not split)
                    chunks.append(para)
                    self.log.debug(
                        f"Added VLM content as atomic chunk ({para_tokens} tokens)"
                    )

                elif current_size + para_tokens > chunk_size_tokens and current_chunk:
                    # Save current chunk
                    chunks.append(join_pieces(current_chunk))

                    # Keep overlap
                    overlap_text = join_pieces(current_chunk)
                    current_chunk = self._get_last_n_tokens(
                        overlap_text, overlap_tokens
                    ).split()
                    current_size = estimate_tokens(join_pieces(current_chunk))

                    current_chunk.append(para)
                    current_size += para_tokens
                else:
                    current_chunk.append(para)
                    current_size += para_tokens

        # Add final chunk
        if current_chunk:
            chunks.append(join_pieces(current_chunk))

        # STEP 4: Restore VLM blocks from placeholders
        if vlm_blocks:
            restored_chunks = []
            for chunk in chunks:
                restored_chunk = chunk
                # Replace placeholders with actual VLM content
                for vlm_block in vlm_blocks:
                    if vlm_block["placeholder"] in restored_chunk:
                        restored_chunk = restored_chunk.replace(
                            vlm_block["placeholder"], vlm_block["content"]
                        )
                restored_chunks.append(restored_chunk)
            chunks = restored_chunks

        chunks = self._fit_chunks_to_embedder(chunks)

        if self.config.show_stats:
            avg_size = sum(len(c) for c in chunks) // len(chunks) if chunks else 0
            print(f"  ✅ Created {len(chunks)} semantic chunks (avg {avg_size} chars)")

        self.log.info(f"📦 Created {len(chunks)} semantic chunks")
        return chunks

    def _fit_chunks_to_embedder(self, chunks: List[str]) -> List[str]:
        """Split any chunk longer than ``EMBED_MAX_CHARS`` into consecutive chunks.

        Each piece is stored and embedded as its own chunk, so every vector
        covers all of its chunk's text and nothing is left unsearchable.
        """
        fitted = []
        split = pieces = 0
        for chunk in chunks:
            if len(search_form(chunk)) <= EMBED_MAX_CHARS:
                fitted.append(chunk)
                continue
            parts = split_for_embedding(chunk)
            split += 1
            pieces += len(parts)
            fitted.extend(parts)
        if split:
            self.log.info(
                f"Split {split} chunk(s) longer than the embedder's "
                f"{EMBED_MAX_CHARS}-char input into {pieces}"
            )
        return fitted

    def _split_long_paragraph(self, para: str) -> List[str]:
        """Pieces of a paragraph longer than a chunk: sentences, or line groups.

        A sentence holding a line longer than a chunk is cut up like the rest.

        A paragraph with no sentence break, or too long to scan whole, is cut
        into groups of lines first, so the sentence splitter only ever sees a
        bounded slice.
        """
        budget = max(1, self.config.chunk_size - self.config.chunk_overlap)
        if len(para) <= _SENTENCE_SCAN_MAX_CHARS and SENTENCE_BREAK.search(para):
            pieces = []
            for sentence in self._split_into_sentences(para):
                if any(
                    estimate_tokens(line) > self.config.chunk_size
                    for line in sentence.split("\n")
                ):
                    pieces.extend(self._group_lines(sentence, budget))
                else:
                    pieces.append(sentence)
            return pieces
        return self._group_lines(para, budget)

    def _group_lines(self, para: str, budget: int) -> List[str]:
        """The lines of ``para`` in groups of ``budget`` tokens, longer lines cut."""
        pieces: List[str] = []
        group: List[str] = []
        group_tokens = 0
        for line in para.split("\n"):
            line = line.strip()
            if not line:
                continue
            line_tokens = estimate_tokens(line)
            if group and group_tokens + line_tokens > budget:
                pieces.append("\n".join(group))
                group, group_tokens = [], 0
            if line_tokens > budget:
                pieces.extend(self._split_long_line(line, budget))
                continue
            group.append(line)
            group_tokens += line_tokens
        if group:
            pieces.append("\n".join(group))
        return pieces

    def _split_long_line(self, line: str, budget: int) -> List[str]:
        """A line longer than ``budget`` tokens cut into sentences or shorter parts."""
        pieces: List[str] = []
        for part in _cut_long_line(line, _SENTENCE_SCAN_MAX_CHARS):
            first = len(pieces)
            units = (
                self._split_into_sentences(part)
                if SENTENCE_BREAK.search(part)
                else [part]
            )
            for unit in units:
                unit_tokens = estimate_tokens(unit)
                if unit_tokens > budget:
                    # Scale by the unit's own chars per token: CJK runs ~1, Latin ~4.
                    # Less the space that joins it to the overlap, so a chunk keeps to its size.
                    max_chars = max(1, budget * len(unit) // unit_tokens - 3)
                    pieces.extend(_cut_long_line(unit, max_chars))
                else:
                    pieces.append(unit)
            if isinstance(part, _Glued):
                pieces[first] = _Glued(pieces[first])
        return pieces

    def _split_into_sentences(self, text: str) -> List[str]:
        """
        Split text into sentences using simple heuristics.

        Better than word splitting, doesn't require NLTK dependency.

        Raises:
            ValueError: ``text`` is longer than ``_SENTENCE_SCAN_MAX_CHARS``;
                callers cut it first (:meth:`_split_long_paragraph`).
        """
        if len(text) > _SENTENCE_SCAN_MAX_CHARS:
            raise ValueError(
                f"_split_into_sentences got {len(text):,} chars, over the "
                f"{_SENTENCE_SCAN_MAX_CHARS:,}-char limit; cut the text with "
                "_split_long_paragraph first"
            )
        # Handle common abbreviations that shouldn't split
        text = text.replace("Dr.", "Dr<DOT>")
        text = text.replace("Mr.", "Mr<DOT>")
        text = text.replace("Mrs.", "Mrs<DOT>")
        text = text.replace("Ms.", "Ms<DOT>")
        text = text.replace("Prof.", "Prof<DOT>")
        text = text.replace("Sr.", "Sr<DOT>")
        text = text.replace("Jr.", "Jr<DOT>")
        text = text.replace("vs.", "vs<DOT>")
        text = text.replace("e.g.", "e<DOT>g<DOT>")
        text = text.replace("i.e.", "i<DOT>e<DOT>")
        text = text.replace("etc.", "etc<DOT>")

        # Split on sentence boundaries
        sentences = SENTENCE_BREAK.split(text)

        # Restore abbreviations
        sentences = [s.replace("<DOT>", ".") for s in sentences]

        return [s.strip() for s in sentences if s.strip()]

    def _get_last_n_tokens(self, text: str, n_tokens: int) -> str:
        """Get approximately the last n tokens from text."""
        return last_tokens(text, n_tokens)

    def _create_flat_index(self, embeddings: "np.ndarray") -> FlatIndex:
        """Build an exact L2 index from precomputed embeddings."""
        index = FlatIndex(embeddings.shape[1], METRIC_L2)
        index.add(embeddings)
        return index

    def _vectors_path(self, chunks: List[str]) -> str:
        """Where the embeddings of *chunks* under the current embedder are kept.

        The name binds the vectors to the embedding model and the chunk text as
        embedded, so different text never reads them and the same text, indexed
        again from a new temp copy, adds no second file.
        """
        return os.path.join(
            self.config.cache_dir,
            _vectors_file_name(self.config.embedding_model, chunks),
        )

    def _load_vectors(self, path: str, count: int) -> Optional["np.ndarray"]:
        """Saved embeddings at *path*, or None when absent or not *count* rows."""
        if not os.path.exists(path):
            return None
        try:
            with file_lock(_cache_lock_target(path)):
                vectors = np.load(path, allow_pickle=False)
        except (OSError, ValueError) as e:
            self.log.warning(f"Re-embedding: saved vectors unreadable ({path}): {e}")
            return None
        if vectors.ndim != 2 or vectors.shape[0] != count:
            self.log.warning(
                f"Re-embedding: saved vectors have shape {vectors.shape}, "
                f"expected {count} rows ({path})"
            )
            return None
        return vectors

    def _save_vectors(self, path: str, vectors: "np.ndarray") -> None:
        buf = io.BytesIO()
        np.save(buf, np.ascontiguousarray(vectors, dtype="float32"))
        with file_lock(_cache_lock_target(path)):
            write_bytes_atomic(path, buf.getvalue())

    def _create_vector_index(
        self,
        chunks: List[str],
        return_embeddings: bool = False,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        wait_callback: Optional[Callable[[int], None]] = None,
        cache_path: Optional[str] = None,
    ) -> tuple:
        """Create the vector index from chunks with progress reporting.

        ``progress_callback(done, total)`` is called before the first chunk is
        embedded and after every ``PROGRESS_SLICE_CHUNKS`` chunks.
        ``wait_callback`` is passed to ``_encode_texts``.

        With ``cache_path`` (the document's chunk cache), embeddings are saved
        beside it and reused, so reopening a document never re-embeds it.
        """
        import time as time_module  # pylint: disable=reimported

        self._load_embedder()

        vectors_path = self._vectors_path(chunks) if cache_path else None
        saved = self._load_vectors(vectors_path, len(chunks)) if vectors_path else None
        if saved is not None:
            if progress_callback is not None and chunks:
                progress_callback(len(chunks), len(chunks))
            index = self._create_flat_index(saved)
            self.log.info(f"📚 Index ready with {index.ntotal} saved vectors")
            if return_embeddings:
                return index, chunks, saved
            return index, chunks

        # Generate embeddings with detailed progress
        self.log.info(f"🔍 Generating embeddings for {len(chunks)} chunks...")

        if self.config.show_stats:
            print(f"\n{'='*60}")
            print("  🧠 COMPUTE INTENSIVE: Generating vector embeddings")
            print(f"  📊 Processing {len(chunks)} chunks")
            print(f"  ⏱️  Estimated time: {len(chunks) * 0.05:.1f} seconds")
            print(f"{'='*60}")

        embed_start = time_module.time()
        _EMBEDDER_RELEASE.cancel()
        if progress_callback is None or not chunks:
            embeddings = self._encode_texts(
                chunks,
                show_progress=self.config.show_stats,
                wait_callback=wait_callback,
            )
        else:
            progress_callback(0, len(chunks))
            parts = []
            for start in range(0, len(chunks), PROGRESS_SLICE_CHUNKS):
                part = chunks[start : start + PROGRESS_SLICE_CHUNKS]
                parts.append(
                    self._encode_texts(
                        part,
                        show_progress=self.config.show_stats,
                        wait_callback=wait_callback,
                    )
                )
                progress_callback(start + len(part), len(chunks))
            embeddings = np.concatenate(parts)
        embed_duration = time_module.time() - embed_start
        # A server the user runs is never unloaded by GAIA.
        if (
            chunks
            and self.use_lemonade_embeddings
            and not self.llm_client.is_users_server()
        ):
            _EMBEDDER_RELEASE.schedule(
                self.llm_client, self.config.embedding_model, self.log
            )
        if vectors_path:
            try:
                self._save_vectors(vectors_path, embeddings)
            except (OSError, FileLockError) as e:
                # Saved vectors only speed up reopening; the index itself is built.
                self.log.warning(f"Could not save vectors to {vectors_path}: {e}")

        if self.config.show_stats:
            print(
                f"\n  ✅ Generated {embeddings.shape[0]} embeddings ({embeddings.shape[1]} dimensions)"
            )
            print(
                f"  ⏱️  Embedding time: {embed_duration:.2f}s ({len(chunks)/embed_duration:.1f} chunks/sec)"
            )

        self.log.info("🏗️  Building search index...")

        if self.config.show_stats:
            print("\n  🏗️  Building search index...")

        index_start = time_module.time()
        index = self._create_flat_index(embeddings)
        index_duration = time_module.time() - index_start

        if self.config.show_stats:
            print(
                f"  ✅ Built search index for {index.ntotal} vectors in {index_duration:.2f}s"
            )
            print(
                f"  💾 Memory: ~{(embeddings.nbytes / (1024**2)):.1f}MB for embeddings"
            )
            print(f"{'='*60}\n")

        self.log.info(
            f"📚 Index ready with {index.ntotal} vectors "
            f"(embed: {embed_duration:.2f}s, index: {index_duration:.2f}s)"
        )
        if return_embeddings:
            return index, chunks, embeddings
        return index, chunks

    def _index_with_rows(self, embeddings: "np.ndarray"):
        """A copy of ``self.index`` with *embeddings* appended.

        Never mutates ``self.index``: a query snapshot may be searching it.
        """
        grown = self.index.copy()
        grown.add(embeddings)
        return grown

    def _index_without_rows(self, removed: set):
        """A new index with every vector of ``self.index`` except rows *removed*.

        Copies the stored vectors instead of re-embedding, and leaves
        ``self.index`` untouched for readers holding a snapshot of it.
        """
        total = self.index.ntotal
        if total != len(self.chunks):
            raise RuntimeError(
                f"Vector index holds {total} vectors for {len(self.chunks)} "
                "chunks; re-index the documents to rebuild it."
            )
        keep = np.ones(total, dtype=bool)
        keep[sorted(removed)] = False
        return self._create_flat_index(self.index.reconstruct_n(0, total)[keep])

    def _snapshot_query_state(self) -> Dict[str, Any]:
        """Capture a consistent read snapshot for query operations."""
        with self._state_lock:
            if self.index is None or not self.chunks:
                raise ValueError("No documents indexed. Call index_document() first.")
            return {
                "index": self.index,
                "chunks": list(self.chunks),
                "chunk_to_file": dict(self.chunk_to_file),
                "indexed_file_count": len(self.indexed_files),
            }

    def remove_document(self, file_path: str) -> bool:
        """
        Remove a document from the index.

        Args:
            file_path: Path to document to remove

        Returns:
            True if removal succeeded, False otherwise
        """
        file_path = str(Path(file_path).absolute())
        with self._state_lock:
            if file_path not in self.indexed_files:
                self.log.warning(f"Document not indexed: {file_path}")
                return False

            try:
                new_chunks = list(self.chunks)
                new_chunk_to_file = dict(self.chunk_to_file)
                new_file_to_chunk_indices = {
                    path: list(indices)
                    for path, indices in self.file_to_chunk_indices.items()
                }
                new_index = self.index

                # Get chunk indices for this file
                if file_path in self.file_to_chunk_indices:
                    chunk_indices_set = set(self.file_to_chunk_indices[file_path])

                    # OPTIMIZED: Rebuild all structures in one O(N) pass
                    # This is much faster than deleting in a loop (which is O(N²))
                    new_chunks = []
                    new_chunk_to_file = {}
                    new_file_to_chunk_indices = {}

                    # Single pass through all chunks - O(N)
                    for old_idx, chunk in enumerate(self.chunks):
                        # Skip chunks from file being removed
                        if old_idx in chunk_indices_set:
                            continue

                        new_idx = len(new_chunks)
                        new_chunks.append(chunk)

                        # Update chunk_to_file mapping
                        if old_idx in self.chunk_to_file:
                            owner = self.chunk_to_file[old_idx]
                            new_chunk_to_file[new_idx] = owner

                            # Update file_to_chunk_indices for this file
                            if owner not in new_file_to_chunk_indices:
                                new_file_to_chunk_indices[owner] = []
                            new_file_to_chunk_indices[owner].append(new_idx)

                    if new_chunks:
                        new_index = self._index_without_rows(chunk_indices_set)
                    else:
                        new_index = None

                # Publish state only after all rebuild work succeeded.
                self.chunks = new_chunks
                self.chunk_to_file = new_chunk_to_file
                self.file_to_chunk_indices = new_file_to_chunk_indices
                self.index = new_index

                # Remove from indexed files
                self.indexed_files.discard(file_path)
                self._evicted_for_size = False

                # Clean up LRU tracking
                if file_path in self.file_access_times:
                    del self.file_access_times[file_path]
                if file_path in self.file_index_times:
                    del self.file_index_times[file_path]
                self.file_content_keys.pop(file_path, None)
                self.file_stat_keys.pop(file_path, None)

                # Clean up cached per-file indices and embeddings
                if file_path in self.file_indices:
                    del self.file_indices[file_path]
                if file_path in self.file_embeddings:
                    del self.file_embeddings[file_path]

                # Clean up cached metadata
                if file_path in self.file_metadata:
                    del self.file_metadata[file_path]

                if self.index is not None:
                    if self.config.show_stats:
                        print(f"✅ Removed {Path(file_path).name} from index")
                        print(
                            f"📊 Remaining: {len(self.indexed_files)} documents, {len(self.chunks)} chunks"
                        )
                else:
                    if self.config.show_stats:
                        print("✅ Removed last document from index")

                self.log.info(f"Successfully removed document: {file_path}")
                return True

            except Exception as e:
                self.log.error(f"Failed to remove document {file_path}: {e}")
                return False

    def reindex_document(
        self,
        file_path: str,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        wait_callback: Optional[Callable[[int], None]] = None,
    ) -> Dict[str, Any]:
        """
        Re-index a document that may have changed on disk.

        Same path as :meth:`index_document` on an edited file: the new
        version is extracted and embedded without the index lock, so searches
        keep answering from the old version until it is swapped in. If the
        re-index fails, the old version stays indexed. Unchanged bytes are not
        re-embedded; the result then has ``already_indexed: True``.

        Args:
            file_path: Path to document to reindex
            progress_callback: Passed to :meth:`index_document`.
            wait_callback: Passed to :meth:`index_document`.

        Returns:
            Dict with indexing results and statistics (same as index_document)
        """
        result = self.index_document(
            file_path,
            progress_callback=progress_callback,
            wait_callback=wait_callback,
        )
        if result.get("success") and not result.get("already_indexed"):
            result["reindexed"] = True
        return result

    def is_current(self, file_path: str) -> bool:
        """Whether *file_path* is indexed from the bytes it holds now.

        Hashes the file outside the index lock, so an edit is caught whatever
        its size or timestamp. An unreadable file is not current.
        """
        file_path = str(Path(file_path).absolute())
        with self._state_lock:
            if file_path not in self.indexed_files:
                return False
            indexed_key = self.file_content_keys.get(file_path)
        if indexed_key is None:
            return False
        return self._content_key(file_path) == indexed_key

    def freshness(self, file_path: str) -> str:
        """How *file_path* compares to the bytes it was indexed from; cheap to call.

        Returns ``"current"``, ``"changed"``, ``"missing"``, ``"locked"`` (another
        program holds it), ``"denied"`` (the user may no longer read it),
        ``"unreadable"`` or ``"not_indexed"``. Hashes only
        when the file's size, mtime, inode or (POSIX) ctime moved since it was
        indexed, or when it was written within 2s of that stat. On Windows, an
        edit that later restores both size and mtime is caught by
        :meth:`is_current`, not here.
        """
        file_path = str(Path(file_path).absolute())
        with self._state_lock:
            if file_path not in self.indexed_files:
                return "not_indexed"
            indexed_key = self.file_content_keys.get(file_path)
            recorded = self.file_stat_keys.get(file_path)
        taken_at = time.time_ns()
        try:
            stat_key = self._stat_key(file_path)
        except FileNotFoundError:
            return "missing"
        except OSError:
            stat_key = None
        if (
            stat_key is not None
            and recorded is not None
            and recorded[0] == stat_key
            and recorded[1] - stat_key[1] >= _RACY_STAT_NS
        ):
            # A permission change moves no stat field on Windows.
            return _open_state(file_path) or "current"
        if indexed_key is None:
            return "changed"
        try:
            key = self._content_key(file_path, raise_locked=True)
        except PermissionError:
            return "locked"
        if key.endswith("_notfound"):
            return "unreadable" if os.path.lexists(file_path) else "missing"
        if key != indexed_key:
            return "changed"
        with self._state_lock:
            if stat_key is not None and self._indexed_from(file_path, key):
                self.file_stat_keys[file_path] = (stat_key, taken_at)
        return "current"

    def _indexed_from(self, file_path: str, content_key: str) -> bool:
        """Whether *file_path* is indexed from the bytes *content_key* names.

        Call with ``_state_lock`` held.
        """
        return (
            file_path in self.indexed_files
            and self.file_content_keys.get(file_path) == content_key
        )

    def _drop_other_generation(self, file_path: str, stats: Dict[str, Any]) -> bool:
        """Remove another writer's index of different bytes before publishing.

        Call with ``_state_lock`` held. Returns False, with ``stats["error"]``
        set, when that index could not be removed.
        """
        if file_path not in self.indexed_files:
            return True
        self.log.info(f"Replacing the index of another version of {file_path}")
        if self.remove_document(file_path):
            return True
        stats["error"] = (
            f"Could not replace the index of another version of "
            f"{Path(file_path).name}. Remove the document and add it again."
        )
        return False

    def _evict_lru_document(self) -> Optional[str]:
        """
        Evict the least recently used document to free memory.

        Returns:
            The path of the evicted document, or None if no document was evicted
        """
        if not self.config.enable_lru_eviction:
            self.log.warning("LRU eviction disabled, cannot free memory")
            return None

        if not self.file_access_times:
            self.log.warning("No tracked files available for LRU eviction")
            return None

        # Find LRU file (oldest access time)
        lru_file = min(self.file_access_times, key=self.file_access_times.get)

        self.log.info(f"Evicting LRU document to free memory: {Path(lru_file).name}")

        if self.config.show_stats:
            print(
                f"📦 Memory limit reached, evicting LRU document: {Path(lru_file).name}"
            )

        # Remove the LRU document
        result = self.remove_document(lru_file)
        if not result:
            self.log.error(f"Failed to evict LRU document: {Path(lru_file).name}")
            return None
        return lru_file

    def _check_memory_limits(self) -> Tuple[bool, List[str]]:
        """
        Check memory limits and evict documents if necessary.

        Returns:
            A tuple containing:
                - True if limits are satisfied, False if still exceeded
                - A list of evicted document paths (if any)
        """
        evicted_files: List[str] = []

        # Check total chunks limit
        while (
            self.config.max_total_chunks > 0
            and len(self.chunks) > self.config.max_total_chunks
            and len(self.indexed_files) > 1
        ):  # Keep at least one file
            path = self._evict_lru_document()
            if path is None:
                self.log.warning(
                    f"Cannot meet chunk limit: {len(self.chunks)} chunks "
                    f"exceeds max {self.config.max_total_chunks}, eviction failed"
                )
                break
            evicted_files.append(path)
        if evicted_files:
            self._evicted_for_size = True

        # Check indexed files limit
        while (
            self.config.max_indexed_files > 0
            and len(self.indexed_files) > self.config.max_indexed_files
            and len(self.indexed_files) > 1
        ):  # Keep at least one file
            path = self._evict_lru_document()
            if path is None:
                self.log.warning(
                    f"Cannot meet file limit: {len(self.indexed_files)} files "
                    f"exceeds max {self.config.max_indexed_files}, eviction failed"
                )
                break
            evicted_files.append(path)

        chunks_ok = (
            self.config.max_total_chunks <= 0
            or len(self.chunks) <= self.config.max_total_chunks
        )
        files_ok = (
            self.config.max_indexed_files <= 0
            or len(self.indexed_files) <= self.config.max_indexed_files
        )
        return chunks_ok and files_ok, evicted_files

    def full_by(self) -> Optional[str]:
        """Which limit stops the index taking one more document without pushing one out.

        ``"size"`` once its passages reach ``max_total_chunks``, or a load had
        to push a document out to fit under it; ``"files"`` at
        ``max_indexed_files`` documents; None while there is room.
        """
        with self._state_lock:
            files = len(self.indexed_files)
            chunks = len(self.chunks)
            evicted_for_size = self._evicted_for_size
        if evicted_for_size or 0 < self.config.max_total_chunks <= chunks:
            return "size"
        if 0 < self.config.max_indexed_files <= files:
            return "files"
        return None

    def is_full(self) -> bool:
        """True when indexing one more document would push out one already held."""
        return self.full_by() is not None

    def _has_indexing_capacity(self, replacing: Optional[str] = None) -> bool:
        """Check if there is capacity to index another document.

        This is a read-only check — it does not evict. When eviction is
        enabled, capacity is available if there is at least one document
        that could be evicted. When disabled, capacity requires being
        under the limits. *replacing* names an indexed file about to be
        swapped out, so its current generation is not counted.
        """
        num_files = len(self.indexed_files)
        num_chunks = len(self.chunks)
        if replacing is not None and replacing in self.indexed_files:
            num_files -= 1
            num_chunks -= len(self.file_to_chunk_indices.get(replacing, []))
        files_at_limit = (
            self.config.max_indexed_files > 0
            and num_files >= self.config.max_indexed_files
        )
        chunks_at_limit = (
            self.config.max_total_chunks > 0
            and num_chunks >= self.config.max_total_chunks
        )

        if not files_at_limit and not chunks_at_limit:
            return True  # Under both limits

        # At limit — can we evict to make room?
        if self.config.enable_lru_eviction and num_files > 0:
            return True  # Eviction can free space (post-index)

        # At limit with no eviction possible
        return False

    def index_document(
        self,
        file_path: str,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        wait_callback: Optional[Callable[[int], None]] = None,
        heartbeat: Optional[Callable[[], None]] = None,
        display_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Index a document for retrieval; see :meth:`_index_document`.

        ``heartbeat`` is called once per extracted PDF page. Raising
        :class:`IndexingStopped` from it, or from ``progress_callback``,
        stops the index and keeps any cache the document had.

        ``display_name`` is the name the user knows the file by, when
        ``file_path`` is a copy. The returned ``file_name`` and ``error`` use
        it in place of the copy's path.
        """
        if display_name:
            self.log.info(f"Indexing {display_name} (copy at {file_path})")
        previous = getattr(_HEARTBEAT, "fn", None)
        _HEARTBEAT.fn = heartbeat
        try:
            stats = self._index_document(file_path, progress_callback, wait_callback)
        finally:
            _HEARTBEAT.fn = previous
        if display_name:
            stats["file_name"] = display_name
            if stats.get("error"):
                stats["error"] = name_file_for_user(
                    str(stats["error"]), file_path, display_name
                )
        return stats

    def _index_document(
        self,
        file_path: str,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        wait_callback: Optional[Callable[[int], None]] = None,
    ) -> Dict[str, Any]:
        """
        Index a document for retrieval.

        Embedding runs outside the index lock, so searches over other
        documents keep working while a large document embeds.

        Supports:
        - Documents: PDF, PPTX, TXT, MD, CSV, JSON
        - Backend Code: Python, Java, C/C++, Go, Rust, Ruby, PHP, Swift, Kotlin, Scala
        - Web Code: JavaScript/TypeScript, HTML, CSS/SCSS/SASS/LESS, Vue, Svelte, Astro
        - Config: YAML, XML, TOML, INI, ENV, Properties
        - Build: Gradle, CMake, Makefiles
        - Database: SQL

        Args:
            file_path: Path to document or code file
            progress_callback: Optional ``(chunks_embedded, total_chunks)``
                callback, called as embedding starts and while it runs.
            wait_callback: Optional ``(seconds_waited)`` callback, called every
                ``EMBED_WAIT_REPORT_S`` while a batch waits on a busy embedder
                and with 0 once it answers.

        Returns:
            Dict with indexing results and statistics:
            {
                "success": bool,
                "file_name": str,
                "file_type": str,
                "file_size_mb": float,
                "num_pages": int (for PDFs),
                "num_chunks": int,
                "total_indexed_files": int,
                "total_chunks": int,
                "error": str (if failed),
                "error_type": str (some failures: "file_locked",
                    "cache_busy", "no_text" or "embedding_unavailable"),
                "xlsx_status": str (an unreadable workbook: "corrupted",
                    "unsupported_workbook", "workbook_too_large" or
                    "empty_file"),
                "pptx_status": str ("readable", or "corrupted" for a damaged file)
            }

        Raises:
            ValueError: If file_path is empty or file doesn't exist
        """
        # Validate input
        if not file_path or not file_path.strip():
            raise ValueError("File path cannot be empty")

        # Initialize stats dict
        stats = {
            "success": False,
            "file_name": Path(file_path).name if file_path else "",
            "file_type": "",
            "file_size_mb": 0.0,
            "num_pages": None,
            "vlm_pages": None,
            "total_images": None,
            "num_chunks": 0,
            "total_indexed_files": len(self.indexed_files),
            "total_chunks": len(self.chunks),
            "max_indexed_files": self.config.max_indexed_files,
            "max_total_chunks": self.config.max_total_chunks,
        }

        # Check if file exists before processing
        if not os.path.exists(file_path):
            self.log.error(f"File not found: {file_path}")
            if self.config.show_stats:
                print(f"❌ File not found: {file_path}")
                print("   Please check the file path and try again")
            stats["error"] = f"File not found: {file_path}"
            return stats

        # A folder's size reads as 0 on Windows, which would say "empty".
        if os.path.isdir(file_path):
            self.log.error(f"Not a file: {file_path}")
            stats["error"] = (
                f"'{file_path}' is a folder, not a file. Index a folder's "
                "documents with index_directory."
            )
            stats["is_folder"] = True
            return stats

        # Check if file is empty (early validation to save time)
        file_size = os.path.getsize(file_path)
        file_size_mb = file_size / (1024 * 1024)
        stats["file_size_mb"] = round(file_size_mb, 2)

        if file_size == 0:
            self.log.error(f"File is empty: {file_path}")
            if self.config.show_stats:
                print(f"❌ File is empty: {file_path}")
                print("   The file has no content to index")
            stats["error"] = "File is empty"
            stats["empty_file"] = True
            return stats

        # Enforce maximum file size limit (prevent OOM)
        if file_size_mb > self.config.max_file_size_mb:
            error_msg = (
                f"File too large: {Path(file_path).name} ({file_size_mb:.1f}MB)\n"
                f"Maximum allowed: {self.config.max_file_size_mb}MB\n"
                "Suggestions:\n"
                "  1. Split the file into smaller documents\n"
                "  2. Increase max_file_size_mb in RAGConfig\n"
                "  3. Use a more powerful system with more RAM"
            )
            self.log.error(error_msg)
            if self.config.show_stats:
                print(f"❌ {error_msg}")
            stats["error"] = (
                f"File too large ({file_size_mb:.1f}MB > {self.config.max_file_size_mb}MB)"
            )
            return stats

        # Warn if file is large
        if file_size_mb > self.config.warn_file_size_mb:
            if self.config.show_stats:
                print(f"⚠️  Large file detected ({file_size_mb:.1f}MB)")
                print("   This may take 30-60 seconds to process...")
            self.log.warning(f"Processing large file: {file_size_mb:.1f}MB")

        # Convert to absolute path only after validation
        file_path = str(Path(file_path).absolute())

        # Get file type for logging
        file_type = self._get_file_type(file_path)
        stats["file_type"] = file_type
        stats["file_name"] = Path(file_path).name

        replacing = False
        with self._state_lock:
            was_indexed = file_path in self.indexed_files
        if was_indexed:
            try:
                current_key = self._content_key(file_path, raise_locked=True)
            except PermissionError as e:
                return self._document_locked(stats, file_path, e)
            with self._state_lock:
                replacing = not self._indexed_from(file_path, current_key)
            if replacing:
                # Built without the lock; the old text serves until the swap.
                self.log.info(f"{file_path} changed since it was indexed; re-indexing")
            elif self.unread_images_readable(file_path):
                replacing = True
                self.log.info(
                    f"{file_path} left images unread and the vision model is up; "
                    "re-indexing to read them"
                )

        with self._state_lock:
            # Check if already indexed
            if file_path in self.indexed_files and not replacing:
                if self.config.show_stats:
                    print(f"📋 Document already indexed: {Path(file_path).name}")
                self.log.info(f"Document already indexed: {file_path}")
                stats["success"] = True
                stats["already_indexed"] = True
                stats["num_chunks"] = len(self.file_to_chunk_indices.get(file_path, []))
                stats["total_indexed_files"] = len(self.indexed_files)
                stats["total_chunks"] = len(self.chunks)
                self._note_unread_pages(stats, self.file_metadata.get(file_path, {}))
                return stats

            # Pre-flight: check capacity before investing in indexing
            if not replacing and not self._has_indexing_capacity():
                msg = (
                    f"Memory limit reached: {len(self.indexed_files)} files "
                    f"(max: {self.config.max_indexed_files}), "
                    f"{len(self.chunks)} chunks "
                    f"(max: {self.config.max_total_chunks}). "
                    "Enable LRU eviction or remove documents manually."
                )
                self.log.warning(f"Cannot index {file_path}: {msg}")
                if self.config.show_stats:
                    print(f"❌ {msg}")
                stats["error"] = msg
                stats["memory_limit_reached"] = True
                return stats

        # Check cache - the cache key is based on file content hash
        taken = self._taken_stat(file_path)
        try:
            content_key = self._content_key(file_path, raise_locked=True)
        except PermissionError as e:
            return self._document_locked(stats, file_path, e)
        if content_key.endswith("_notfound"):
            # PDF, DOCX, XLSX and PPTX are opened by their own libraries, so
            # extraction can succeed on a file we could not hash. Caching that
            # under the path-only key would serve the first version forever.
            return self._document_unhashable(stats, file_path)
        cache_path = self._cache_of_same_bytes(
            self._get_cache_path(file_path, content_key), content_key
        )
        md_cache_path = self._extracted_markdown_path(content_key)

        reread = None
        if os.path.exists(cache_path):
            if self.config.show_stats:
                print(f"💾 Loading from cache: {Path(file_path).name}")
            self.log.info(f"📦 Loading cached index for: {file_path}")
            try:
                pdf_generation = os.stat(cache_path) if file_type == ".pdf" else None
                cached_data = self._verify_and_load_cache(cache_path)
                cached_chunks = cached_data["chunks"]
                cached_full_text = cached_data.get("full_text", "")
                cached_metadata = cached_data.get("metadata", {})

                # Check old PDFs before the general image retry. A model coming
                # back online must not bypass the saved text if the read fails.
                check_pdf = (
                    pdf_generation is not None
                    and _READER_VERSIONS[".pdf"] == 1
                    and cached_metadata.get("reader_version") in (None, 0)
                )
                before_pdf = (
                    cached_metadata.copy() if pdf_generation is not None else None
                )
                if check_pdf:
                    reread = self._refresh_saved_pdf(file_path, cache_path, cached_data)
                    if reread is not None:
                        raise ValueError(
                            "replacing saved PDF text to repair page numbers"
                        )
                if not cached_metadata.get(
                    "pdf_page_repair"
                ) and self._images_readable_now(cached_metadata):
                    if file_type == ".pdf":
                        reread = self._retry_pdf_images(
                            file_path, cache_path, cached_data
                        )
                    if file_type != ".pdf" or reread is not None:
                        raise _ImagesReadableNow()
                if before_pdf is not None and cached_metadata != before_pdf:
                    # Keep the original text, captions and embeddings. A newer
                    # read from another session wins over a metadata-only update.
                    try:
                        self._save_cache(
                            cache_path, cached_data, unchanged_since=pdf_generation
                        )
                    except (OSError, FileLockError) as exc:
                        self.log.warning("Could not record the PDF page check: %s", exc)
                if file_type in HTML_EXTENSIONS and not cached_metadata.get(
                    "html_text"
                ):
                    raise ValueError("cached HTML was indexed as raw markup")
                if (
                    file_type in SETTINGS_EXTENSIONS
                    and cached_metadata.get("secrets_masked") != _SETTINGS_MASK
                ):
                    raise ValueError("cached settings file may hold secret values")
                if not check_pdf and self._read_by_older_reader(
                    file_type, cached_metadata
                ):
                    has_image_text = bool(cached_metadata.get("vlm_pages"))
                    if has_image_text:
                        reread = self._read_images_again(
                            file_path, file_type, cached_data, cache_path
                        )
                    if reread is not None or not has_image_text:
                        raise ValueError(
                            f"cached {file_type} text is from an older reader"
                        )

                # Check if cache might be missing VLM content
                # If metadata doesn't have VLM info, it's an old cache
                if not cached_metadata.get("vlm_checked", False):
                    if self.config.show_stats:
                        print("  ⚠️  Cache might be missing image text (pre-VLM cache)")
                        print(
                            "     💡 Use /clear-cache to force re-extraction with VLM"
                        )

                # Verify Markdown cache exists alongside JSON cache
                if os.path.exists(md_cache_path):
                    self.log.info(
                        f"  ✅ Markdown cache also available: {md_cache_path}"
                    )

                if self.config.show_stats:
                    vlm_info = ""
                    if cached_metadata.get("vlm_pages", 0) > 0:
                        vlm_info = f" (VLM: {cached_metadata['vlm_pages']} pages)"
                    print(f"  ✅ Loaded {len(cached_chunks)} cached chunks{vlm_info}")

                new_index, _, file_embeddings = self._create_vector_index(
                    list(cached_chunks),
                    return_embeddings=True,
                    progress_callback=progress_callback,
                    wait_callback=wait_callback,
                    cache_path=cache_path,
                )

                with self._state_lock:
                    if self._indexed_from(
                        file_path, content_key
                    ) and not self._left_images_unread(file_path):
                        self.log.info(f"Document already indexed: {file_path}")
                        stats["success"] = True
                        stats["already_indexed"] = True
                        stats["num_chunks"] = len(
                            self.file_to_chunk_indices.get(file_path, [])
                        )
                        stats["total_indexed_files"] = len(self.indexed_files)
                        stats["total_chunks"] = len(self.chunks)
                        self._note_unread_pages(stats, cached_metadata)
                        return stats
                    # Re-check capacity under the lock because another writer
                    # may have indexed or evicted documents while we were
                    # loading this cache entry from disk.
                    if not self._has_indexing_capacity(replacing=file_path):
                        msg = (
                            f"Memory limit reached: {len(self.indexed_files)} files "
                            f"(max: {self.config.max_indexed_files}), "
                            f"{len(self.chunks)} chunks "
                            f"(max: {self.config.max_total_chunks}). "
                            "Enable LRU eviction or remove documents manually."
                        )
                        self.log.warning(f"Cannot index {file_path}: {msg}")
                        if self.config.show_stats:
                            print(f"❌ {msg}")
                        stats["error"] = msg
                        stats["memory_limit_reached"] = True
                        return stats

                    # Everything that can fail runs before the old generation
                    # is dropped, so a failed re-index keeps serving it.
                    file_index = self._create_flat_index(file_embeddings)
                    if not self._drop_other_generation(file_path, stats):
                        return stats

                    if self.index is None:
                        rebuilt_chunks = list(cached_chunks)
                        file_chunk_indices = list(range(len(cached_chunks)))
                        rebuilt_chunk_to_file = {
                            idx: file_path for idx in file_chunk_indices
                        }
                    else:
                        old_chunks = list(self.chunks)
                        old_count = len(old_chunks)
                        start_idx = len(old_chunks)
                        file_chunk_indices = list(
                            range(start_idx, start_idx + len(cached_chunks))
                        )
                        rebuilt_chunks = old_chunks + list(cached_chunks)
                        rebuilt_chunk_to_file = dict(self.chunk_to_file)
                        for chunk_idx in file_chunk_indices:
                            rebuilt_chunk_to_file[chunk_idx] = file_path
                        if self.config.show_stats:
                            print(
                                f"  ➕ Appending {len(cached_chunks)} cached chunks to existing index ({old_count} -> {len(rebuilt_chunks)} total)"
                            )

                    if self.index is None:
                        self.index = new_index
                    else:
                        self.index = self._index_with_rows(file_embeddings)
                    self.chunks = rebuilt_chunks
                    self.chunk_to_file = rebuilt_chunk_to_file
                    self.file_to_chunk_indices[file_path] = file_chunk_indices

                    self.file_indices[file_path] = file_index
                    self.file_embeddings[file_path] = file_embeddings

                    # Restore metadata in memory
                    if cached_full_text or cached_metadata:
                        self.file_metadata[file_path] = {
                            "full_text": cached_full_text,
                            **cached_metadata,
                        }

                    self.indexed_files.add(file_path)
                    self.file_content_keys[file_path] = content_key
                    self._record_stat(file_path, taken)

                    # Track access time for LRU (was missing — pre-existing bug)
                    current_time = time.time()
                    self.file_index_times[file_path] = current_time
                    self._access_counter += 1
                    self.file_access_times[file_path] = self._access_counter

                if self.config.show_stats:
                    print("  ✅ Successfully loaded from cache")

                # Check memory limits after cache load
                limits_ok, evicted = self._check_memory_limits()

                # Update stats for cache load
                stats["success"] = True
                stats["num_chunks"] = len(cached_chunks)
                stats["num_pages"] = cached_metadata.get("num_pages")
                stats["vlm_pages"] = cached_metadata.get("vlm_pages")
                stats["total_images"] = cached_metadata.get("total_images")
                self._note_unread_pages(stats, cached_metadata)
                stats["total_indexed_files"] = len(self.indexed_files)
                stats["total_chunks"] = len(self.chunks)
                stats["from_cache"] = True
                if replacing:
                    stats["reindexed"] = True
                if evicted:
                    stats["evicted"] = evicted
                if not limits_ok:
                    stats["memory_limit_warning"] = True
                return stats
            except (IndexingStopped, LeaseWaitCancelled):
                raise
            except _ImagesReadableNow:
                self.log.info(
                    f"Re-extracting {file_path}: its images were not read while the "
                    "vision model was unavailable, and it is available now"
                )
                if self.config.show_stats:
                    print(
                        "  🖼️  Vision model is available now: reading this file's images"
                    )
            except EmbeddingUnavailableError as e:
                # The cache is fine; the embedder is not. Keep the cache.
                return self._embedding_failed(stats, file_path, e)
            except FileLockError as e:
                # Not corrupt: re-extracting would redo another process's work,
                # or fail the same way saving into an unwritable cache.
                return self._cache_lock_failed(stats, file_path, e)
            except Exception as e:
                # A miss, not a delete: re-indexing replaces the entry atomically,
                # and deleting here could destroy a fresh cache another process
                # just wrote, or leave none at all if re-indexing then fails.
                self.log.warning(f"Cache load failed: {e}, reindexing")
                if self.config.show_stats:
                    print(
                        "  ⚠️  Cache outdated or corrupted, will reindex from scratch"
                    )

        # Extract and process document
        if self.config.show_stats:
            print(f"🚀 Starting to index: {Path(file_path).name} ({file_type})")
        self.log.info(f"📄 Indexing document: {file_path} ({file_type})")

        try:
            # Extract text based on file type, and cut it into chunks
            try:
                text, file_metadata, new_chunks = reread or self._extract_and_chunk(
                    file_path, file_type
                )
            except Exception as e:
                stop = _stop_behind(e)
                if stop is not None:
                    raise stop from e
                # Only the document's own read: a cache write can fail with EACCES too.
                locked = _locked_cause(e, file_path)
                if locked is not None:
                    return self._document_locked(stats, file_path, locked)
                raise

            # Store metadata in stats if available (for PDFs)
            if file_metadata.get("num_pages"):
                stats["num_pages"] = file_metadata["num_pages"]
            if file_metadata.get("vlm_pages"):
                stats["vlm_pages"] = file_metadata["vlm_pages"]
            if file_metadata.get("total_images"):
                stats["total_images"] = file_metadata["total_images"]
            self._note_unread_pages(stats, file_metadata)

            if not text.strip():
                error_msg = (
                    f"No text content found in {file_type} file: {Path(file_path).name}\n"
                    "Possible reasons:\n"
                    "  1. The file contains only images or non-text content\n"
                    "  2. The file is password-protected (PDFs)\n"
                    "  3. The file uses an unsupported format\n"
                    "  4. The text extraction failed\n"
                    "Try opening the file manually to verify it contains readable text"
                )
                stats["error_type"] = "no_text"
                raise ValueError(error_msg)

            new_index, _, file_embeddings = self._create_vector_index(
                list(new_chunks),
                return_embeddings=True,
                progress_callback=progress_callback,
                wait_callback=wait_callback,
                cache_path=cache_path,
            )

            with self._state_lock:
                if self._indexed_from(
                    file_path, content_key
                ) and not self._left_images_unread(file_path):
                    if self.config.show_stats:
                        print(f"📋 Document already indexed: {Path(file_path).name}")
                    self.log.info(f"Document already indexed: {file_path}")
                    stats["success"] = True
                    stats["already_indexed"] = True
                    stats["num_chunks"] = len(
                        self.file_to_chunk_indices.get(file_path, [])
                    )
                    stats["total_indexed_files"] = len(self.indexed_files)
                    stats["total_chunks"] = len(self.chunks)
                    return stats
                # This second capacity check is intentional: the optimistic
                # pre-flight above avoids expensive extraction work, while this
                # locked check protects against TOCTOU drift after extraction
                # and chunking finish.
                if not self._has_indexing_capacity(replacing=file_path):
                    msg = (
                        f"Memory limit reached: {len(self.indexed_files)} files "
                        f"(max: {self.config.max_indexed_files}), "
                        f"{len(self.chunks)} chunks "
                        f"(max: {self.config.max_total_chunks}). "
                        "Enable LRU eviction or remove documents manually."
                    )
                    self.log.warning(f"Cannot index {file_path}: {msg}")
                    if self.config.show_stats:
                        print(f"❌ {msg}")
                    stats["error"] = msg
                    stats["memory_limit_reached"] = True
                    return stats

                # Everything that can fail runs before the old generation
                # is dropped, so a failed re-index keeps serving it.
                if self.config.show_stats:
                    print("🔍 Building per-file search index...")

                file_index = self._create_flat_index(file_embeddings)

                # Persist before publishing any searchable state or ownership maps.
                if self.config.show_stats:
                    print("💾 Caching processed chunks...")
                cache_data = {
                    "chunks": new_chunks,
                    "full_text": text,
                    "metadata": file_metadata,
                }
                self._save_cache(cache_path, cache_data)
                self._save_extracted_markdown(
                    file_path, text, file_metadata, content_key
                )

                if not self._drop_other_generation(file_path, stats):
                    return stats

                if self.index is None:
                    rebuilt_chunks = list(new_chunks)
                    file_chunk_indices = list(range(len(new_chunks)))
                    rebuilt_chunk_to_file = {
                        idx: file_path for idx in file_chunk_indices
                    }
                else:
                    old_chunks = list(self.chunks)
                    old_count = len(old_chunks)
                    start_idx = len(old_chunks)
                    file_chunk_indices = list(
                        range(start_idx, start_idx + len(new_chunks))
                    )
                    rebuilt_chunks = old_chunks + list(new_chunks)
                    rebuilt_chunk_to_file = dict(self.chunk_to_file)
                    for chunk_idx in file_chunk_indices:
                        rebuilt_chunk_to_file[chunk_idx] = file_path

                    if self.config.show_stats:
                        print(
                            f"➕ Appending {len(new_chunks)} new chunks to existing index ({old_count} -> {len(rebuilt_chunks)} total)"
                        )

                if self.index is None:
                    self.index = new_index
                else:
                    self.index = self._index_with_rows(file_embeddings)
                self.chunks = rebuilt_chunks
                self.chunk_to_file = rebuilt_chunk_to_file
                self.file_to_chunk_indices[file_path] = file_chunk_indices
                self.file_indices[file_path] = file_index
                self.file_embeddings[file_path] = file_embeddings

                # Store metadata in memory for fast access
                self.file_metadata[file_path] = {
                    "full_text": text,
                    **file_metadata,  # num_pages, vlm_pages, total_images
                }

                self.indexed_files.add(file_path)
                self.file_content_keys[file_path] = content_key
                self._record_stat(file_path, taken)

                # Track index time for LRU
                current_time = time.time()
                self.file_index_times[file_path] = current_time
                self._access_counter += 1
                self.file_access_times[file_path] = self._access_counter

                # Check memory limits and evict if necessary
                limits_ok, evicted = self._check_memory_limits()
            if evicted:
                stats["evicted"] = evicted
            if not limits_ok:
                self.log.warning(
                    f"Memory limits exceeded after indexing {file_path}. "
                    "Consider increasing limits or removing documents."
                )
                stats["memory_limit_warning"] = True

            if self.config.show_stats:
                print(f"✅ Successfully indexed {Path(file_path).name}")
                print(
                    f"📊 Total: {len(self.indexed_files)} documents, {len(self.chunks)} chunks"
                )
                if self.config.enable_lru_eviction:
                    print(
                        f"📈 Memory usage: {len(self.chunks)}/{self.config.max_total_chunks} chunks, "
                        f"{len(self.indexed_files)}/{self.config.max_indexed_files} files"
                    )

            self.log.info(f"✅ Successfully indexed {file_path}")

            # Update final stats
            stats["success"] = True
            if replacing:
                stats["reindexed"] = True
            stats["num_chunks"] = len(new_chunks)
            stats["total_indexed_files"] = len(self.indexed_files)
            stats["total_chunks"] = len(self.chunks)
            if file_type == ".pdf" or file_metadata.get("degraded_pages"):
                # Whatever extraction reported — "readable" or "degraded".
                # Hardcoding "readable" here erased the one signal saying some
                # pages may be incomplete (#3551).
                stats["pdf_status"] = file_metadata.get("pdf_status", "readable")
                if file_metadata.get("degraded_pages"):
                    stats["degraded_pages"] = file_metadata["degraded_pages"]
                    stats["page_warnings"] = file_metadata.get("page_warnings", {})
            elif file_type == ".pptx":
                stats["pptx_status"] = "readable"
            return stats

        except PDFExtractionError as e:
            # Specific, user-actionable PDF failure. Surface the short status
            # code separately so UIs can badge the document (e.g. "encrypted")
            # rather than showing the full multi-line remediation blob.
            if self.config.show_stats:
                print(f"❌ Failed to index {Path(file_path).name}: {e}")
            self.log.error(f"PDF extraction failed for {file_path}: {e.status}")
            stats["error"] = str(e)
            stats["pdf_status"] = e.status
            return stats
        except WordReadError as e:
            if self.config.show_stats:
                print(f"❌ Failed to index {Path(file_path).name}: {e}")
            self.log.error(f"Word extraction failed for {file_path}: {e.status}")
            stats["error"] = str(e)
            stats["docx_status"] = e.status
            return stats
        except SpreadsheetReadError as e:
            if self.config.show_stats:
                print(f"❌ Failed to index {Path(file_path).name}: {e}")
            self.log.error(f"Excel extraction failed for {file_path}: {e.status}")
            stats["error"] = str(e)
            stats["xlsx_status"] = e.status
            return stats
        except PresentationReadError as e:
            if self.config.show_stats:
                print(f"❌ Failed to index {Path(file_path).name}: {e}")
            self.log.error(f"PowerPoint extraction failed for {file_path}: {e.status}")
            stats["error"] = str(e)
            stats["pptx_status"] = e.status
            return stats
        except VisionModelFailedError as e:
            if self.config.show_stats:
                print(f"❌ Failed to index {Path(file_path).name}: {e}")
            self.log.error(f"Vision model failed while indexing {file_path}: {e}")
            stats["error"] = str(e)
            stats["error_type"] = e.error_type
            return stats
        except (IndexingStopped, LeaseWaitCancelled):
            raise
        except EmbeddingUnavailableError as e:
            return self._embedding_failed(stats, file_path, e)
        except FileLockError as e:
            return self._cache_lock_failed(stats, file_path, e)
        except Exception as e:
            return self._index_failed(stats, file_path, e)

    def _document_locked(
        self, stats: Dict[str, Any], file_path: str, error: PermissionError
    ) -> Dict[str, Any]:
        """Index stats for a document Windows would not let us read."""
        message = (
            f"Could not read {Path(file_path).name}: another program may have it "
            "open, or you may not have permission to read it. Close any program "
            "using it and index the document again."
        )
        if self.config.show_stats:
            print(f"❌ {message}")
        # A warning: the caller gets error_type and decides whether to retry.
        self.log.warning(f"{message} ({error})")
        stats["error"] = message
        stats["error_type"] = "file_locked"
        return stats

    def _document_unhashable(
        self, stats: Dict[str, Any], file_path: str
    ) -> Dict[str, Any]:
        """Index stats for a document whose bytes could not be read to hash."""
        message = (
            f"Could not read {Path(file_path).name} to check its contents, so it "
            "was not indexed. It may be missing, unreadable, or outside the "
            "folders GAIA is allowed to read. Fix that and index it again."
        )
        if self.config.show_stats:
            print(f"❌ {message}")
        self.log.warning(message)
        stats["error"] = message
        stats["error_type"] = "file_unreadable"
        return stats

    def _index_failed(
        self, stats: Dict[str, Any], file_path: str, e: Exception
    ) -> Dict[str, Any]:
        """Index stats for a document that failed for any other reason."""
        if self.config.show_stats:
            print(f"❌ Failed to index {Path(file_path).name}: {e}")
        self.log.error(
            f"Failed to index {file_path}: {type(e).__name__}: {e}",
            exc_info=True,
        )
        stats["error"] = str(e)
        return stats

    def _cache_lock_failed(
        self, stats: Dict[str, Any], file_path: str, error: FileLockError
    ) -> Dict[str, Any]:
        """Index stats for a document whose cache lock could not be taken.

        ``error_type`` is ``cache_busy`` when another process held the lock,
        ``cache_unwritable`` when this user cannot create files in the cache
        folder, and ``cache_lock_error`` when the lock file itself is unusable.
        """
        folder = error.lock_path.parent
        name = Path(file_path).name
        if isinstance(error, FileLockTimeout):
            error_type = "cache_busy"
            message = f"Could not use the cached index for {name} in {folder}: {error}"
        elif lock_dir_unwritable(error):
            error_type = "cache_unwritable"
            message = (
                f"Cannot use the RAG cache folder {folder} for {name}: {error} "
                "The document itself is fine."
            )
        else:
            error_type = "cache_lock_error"
            message = f"Cannot open the RAG cache lock in {folder} for {name}: {error}"
        if self.config.show_stats:
            print(f"❌ {message}")
        self.log.error(message)
        stats["error"] = message
        stats["error_type"] = error_type
        stats["cache_dir"] = str(folder)
        return stats

    def _embedding_failed(
        self, stats: Dict[str, Any], file_path: str, error: EmbeddingUnavailableError
    ) -> Dict[str, Any]:
        """Index stats for a document that could not be embedded."""
        if self.config.show_stats:
            print(f"❌ Failed to index {Path(file_path).name}: {error}")
        self.log.error(f"Failed to index {file_path}: {error}")
        stats["error"] = str(error)
        stats["error_type"] = "embedding_unavailable"
        stats["lemonade_unreachable"] = error.unreachable
        stats["embedder_busy"] = error.busy
        stats["embedder_missing"] = error.missing
        return stats

    def _retrieve_chunks_from_file(self, query: str, file_path: str) -> tuple:
        """
        Retrieve relevant chunks from a specific file using cached per-file index.

        This is much faster than the global search because:
        1. Uses pre-computed embeddings (no re-encoding)
        2. Searches smaller, file-specific vector index
        3. No need to rebuild index on each query
        """
        with self._state_lock:
            if self.index is None or not self.chunks:
                raise ValueError("No documents indexed. Call index_document() first.")

            if file_path not in self.file_to_chunk_indices:
                raise ValueError(f"File not indexed: {file_path}")

            # Update access time for LRU tracking
            self._access_counter += 1
            self.file_access_times[file_path] = self._access_counter

            # Snapshot file-scoped state before the expensive embedding/search work.
            file_chunk_indices = list(self.file_to_chunk_indices[file_path])
            chunks_snapshot = list(self.chunks)
            cached_file_index = self.file_indices.get(file_path)

        if not file_chunk_indices:
            return [], []

        # Get chunks for this file from the snapshot
        file_chunks = [chunks_snapshot[i] for i in file_chunk_indices]

        # Use cached per-file index when available; otherwise rebuild locally
        # from the snapshot without mutating shared state mid-query.
        if cached_file_index is None:
            self.log.warning(f"Per-file index not cached for {file_path}, rebuilding")
            self._load_embedder()
            file_embeddings = self._encode_texts(file_chunks, show_progress=False)
            file_index = self._create_flat_index(file_embeddings)
            # Intentionally keep this rebuilt index query-local. Publishing it
            # back into the shared per-file caches here would mutate shared
            # state from a read path after the snapshot was taken.
        else:
            # Use cached index - FAST!
            file_index = cached_file_index

        # Encode query only once
        self._load_embedder()
        query_embedding = self._encode_query(query)

        # Search in cached file-specific index
        k = min(self.config.max_chunks, len(file_chunks))
        distances, indices = file_index.search(query_embedding.astype("float32"), k)

        # Get matching chunks and scores
        retrieved_chunks = []
        scores = []
        for idx, dist in zip(indices[0], distances[0]):
            if idx < len(file_chunks):  # Safety check
                retrieved_chunks.append(file_chunks[idx])
                # Convert distance to similarity score
                score = 1.0 / (1.0 + float(dist))
                scores.append(score)

        if self.config.show_stats:
            print(
                f"  ✅ Found {len(retrieved_chunks)} relevant chunks from {Path(file_path).name} (using cached index)"
            )

        return retrieved_chunks, scores

    def _retrieve_chunks_with_metadata(
        self, query: str, search_snapshot: Optional[Dict[str, Any]] = None
    ) -> tuple:
        """
        Retrieve chunks with metadata about their source files.

        Returns:
            (chunks, scores, metadata) tuple
        """
        snapshot = search_snapshot or self._search_chunks(query)
        chunks = snapshot["retrieved_chunks"]
        scores = snapshot["scores"]

        duplicates = snapshot.get("duplicate_indices") or [[] for _ in chunks]

        # Build metadata for each chunk
        metadata = []
        for i, (chunk_idx, chunk, score, copies) in enumerate(
            zip(snapshot["retrieved_indices"], chunks, scores, duplicates)
        ):
            source_file = snapshot["chunk_to_file"].get(chunk_idx, "unknown")
            # Every file holding this exact text, the best match first.
            source_paths = list(
                dict.fromkeys(
                    path
                    for path in (
                        snapshot["chunk_to_file"].get(idx, "unknown")
                        for idx in [chunk_idx, *copies]
                    )
                    if path != "unknown"
                )
            )

            metadata.append(
                {
                    "chunk_index": i + 1,
                    "source_file": (
                        Path(source_file).name
                        if source_file != "unknown"
                        else "unknown"
                    ),
                    "source_path": source_file,
                    "source_files": [Path(path).name for path in source_paths],
                    "source_paths": source_paths,
                    "relevance_score": float(score),
                    "chunk_length": len(chunk),
                    "estimated_tokens": len(chunk) // 4,  # Rough token estimate
                }
            )

        return chunks, scores, metadata

    def _retrieve_chunks(self, query: str) -> tuple:
        """Retrieve relevant chunks for query."""
        snapshot = self._search_chunks(query)
        return snapshot["retrieved_chunks"], snapshot["scores"]

    def _resolve_reranking_model(self) -> Optional[str]:
        if not self.config.enable_reranking:
            return None
        if self._reranking_checked:
            return self._reranking_model
        try:
            if self.llm_client is None:
                from gaia.llm.lemonade_client import LemonadeClient

                self.llm_client = LemonadeClient(base_url=self.config.base_url)
            models = self.llm_client.list_models(show_all=False).get("data", [])
        except Exception as error:
            raise RuntimeError(
                "Reranking is enabled, but GAIA could not list Lemonade's "
                f"downloaded models: {error}\n"
                "Make sure Lemonade Server is running and reachable, or set "
                "enable_reranking=False."
            ) from error
        requested = self.config.reranking_model
        candidates = [item for item in models if self._is_downloaded_reranker(item)]
        if requested:
            model = next(
                (item.get("id") for item in candidates if item.get("id") == requested),
                None,
            )
            if not model:
                raise RuntimeError(
                    f"Reranking is enabled, but reranker {requested!r} is not "
                    "downloaded in Lemonade.\n"
                    f"{self._reranker_download_hint(requested)}\n"
                    "Or clear reranking_model, or set enable_reranking=False."
                )
        elif candidates:
            model = candidates[0].get("id")
        else:
            raise RuntimeError(
                "Reranking is enabled, but no downloaded Lemonade model has the "
                "reranking label.\n"
                f"{self._reranker_download_hint(_SUGGESTED_RERANKER)}\n"
                "Or set enable_reranking=False."
            )
        self._load_reranker(model)
        self._reranking_model = model
        self._reranking_checked = True
        return model

    @staticmethod
    def _is_downloaded_reranker(item: Any) -> bool:
        if isinstance(item, dict):
            labels = item.get("labels")
            labels = [] if labels is None else labels
            if isinstance(labels, list):
                return item.get("downloaded") is not False and "reranking" in {
                    str(label).lower() for label in labels
                }
        raise RuntimeError(
            "Reranking is enabled, but Lemonade's model list has an entry "
            f"GAIA cannot read: {item!r}\n"
            "Update Lemonade Server, or set enable_reranking=False."
        )

    def _load_reranker(self, model: str) -> None:
        # llama-server rejects an input longer than its ubatch (default 512).
        try:
            self.llm_client.load_model(
                model,
                llamacpp_args=RERANKER_LLAMACPP_ARGS,
                # Saved so Lemonade's own reload after an eviction keeps it too.
                save_options=not self.llm_client.is_users_server(),
            )
        except Exception as error:
            stop = _stop_behind(error)
            if stop is not None:
                raise stop from error
            raise RuntimeError(
                f"Reranking is enabled, but Lemonade could not load reranker "
                f"{model!r} with {RERANKER_LLAMACPP_ARGS}: {error}\n"
                "Check the Lemonade Server log, or set enable_reranking=False."
            ) from error

    def _reranker_download_hint(self, model: str) -> str:
        from gaia.llm.lemonade_launcher import (  # pylint: disable=import-outside-toplevel
            describe_client_hint,
        )

        server = getattr(self.llm_client, "base_url", None) or "your Lemonade Server"
        return (
            f"Download {model}. {describe_client_hint('pull', model).instruction}\n"
            f"Or download it in the Lemonade Model Manager ({server})."
        )

    def _send_rerank(
        self, query: str, candidate_chunks: List[str], model: str
    ) -> Dict[str, Any]:
        try:
            return self.llm_client.rerank(
                query,
                candidate_chunks,
                model=model,
                timeout=self.config.reranking_timeout,
            )
        except Exception as error:
            # A user-run Lemonade keeps no saved options, so its own reload
            # after an eviction brings the reranker back at the default batch.
            batch_too_small = _RERANK_BATCH_TOO_SMALL in str(error).lower()
            if not batch_too_small or not self.llm_client.is_users_server():
                raise
            self.log.warning(
                f"Reranker {model} came back without {RERANKER_LLAMACPP_ARGS}; "
                "reloading it with them and retrying once."
            )
        self._load_reranker(model)
        return self.llm_client.rerank(
            query,
            candidate_chunks,
            model=model,
            timeout=self.config.reranking_timeout,
        )

    def _rerank_candidates(
        self, query: str, candidate_chunks: List[str], model: str
    ) -> Tuple[List[int], List[float]]:
        if len(candidate_chunks) < 2:
            return list(range(len(candidate_chunks))), [1.0] * len(candidate_chunks)
        if len(query) > RERANK_QUERY_MAX_CHARS:
            self.log.warning(
                f"Search query is {len(query)} chars; only the first "
                f"{RERANK_QUERY_MAX_CHARS} are used to rerank results."
            )
            query = query[:RERANK_QUERY_MAX_CHARS]
        try:
            response = self._send_rerank(query, candidate_chunks, model)
            results = response.get("results")
            if not isinstance(results, list):
                raise ValueError("response has no results list")
            ranked: List[Tuple[int, float]] = []
            seen = set()
            for item in results:
                index = item.get("index") if isinstance(item, dict) else None
                score = item.get("relevance_score") if isinstance(item, dict) else None
                if (
                    isinstance(index, bool)
                    or not isinstance(index, int)
                    or index < 0
                    or index >= len(candidate_chunks)
                    or index in seen
                    or isinstance(score, bool)
                    or not isinstance(score, (int, float))
                    or not math.isfinite(float(score))
                ):
                    raise ValueError("response contains an invalid rerank result")
                seen.add(index)
                ranked.append((index, float(score)))
            if len(ranked) != len(candidate_chunks):
                raise ValueError("response does not score every candidate")
            ranked.sort(key=lambda result: result[1], reverse=True)
            order = [index for index, _ in ranked]
            scores = []
            for _, logit in ranked:
                # Stable sigmoid: math.exp overflows on large negative logits.
                if logit >= 0:
                    scores.append(1.0 / (1.0 + math.exp(-logit)))
                else:
                    scores.append(math.exp(logit) / (1.0 + math.exp(logit)))
            return order, scores
        except Exception as error:
            stop = _stop_behind(error)
            if stop is not None:
                raise stop from error
            raise RuntimeError(
                f"Lemonade rerank failed for model {model}: {error}"
            ) from error

    def _search_chunks(self, query: str) -> Dict[str, Any]:
        """Retrieve chunks from a snapshot, optionally reranking vector candidates."""
        snapshot = self._snapshot_query_state()
        chunks_snapshot = snapshot["chunks"]
        index_snapshot = snapshot["index"]

        self._load_embedder()
        reranking_model = self._resolve_reranking_model()

        # Generate query embedding
        if self.config.show_stats:
            print(f"🔍 Searching through {len(chunks_snapshot)} chunks...")
        self.log.debug(f"Encoding query: {query[:50]}...")
        query_embedding = self._encode_query(query)

        # Search for similar chunks; reranking widens the candidate pool.
        result_limit = min(self.config.max_chunks, len(chunks_snapshot))
        multiplier = max(1, int(self.config.reranking_candidate_multiplier))
        candidate_limit = (
            min(len(chunks_snapshot), result_limit * multiplier)
            if reranking_model
            else result_limit
        )
        if self.config.show_stats:
            print(f"  🎯 Finding {candidate_limit} most relevant chunks...")

        # Fetch enough candidates to keep candidate_limit distinct chunks. This
        # prevents identical indexed copies from consuming reranker slots or
        # hiding a different chunk from the model.
        fetch = candidate_limit
        while True:
            distances, indices = index_snapshot.search(
                query_embedding.astype("float32"), fetch
            )
            retrieved_indices = []
            retrieved_chunks = []
            scores = []
            duplicate_indices: List[List[int]] = []
            position: Dict[str, int] = {}
            for idx, dist in zip(indices[0], distances[0]):
                idx = int(idx)
                # The index can surface stale or invalid positions relative to
                # the captured chunk snapshot; skip anything outside it.
                if idx < 0 or idx >= len(chunks_snapshot):
                    continue
                chunk = chunks_snapshot[idx]
                if chunk in position:
                    duplicate_indices[position[chunk]].append(idx)
                    continue
                if len(retrieved_chunks) == candidate_limit:
                    continue
                position[chunk] = len(retrieved_chunks)
                retrieved_indices.append(idx)
                retrieved_chunks.append(chunk)
                scores.append(1.0 / (1.0 + float(dist)))
                duplicate_indices.append([])

            if len(retrieved_chunks) == candidate_limit or fetch >= len(
                chunks_snapshot
            ):
                break
            fetch = min(len(chunks_snapshot), fetch * 2)

        # A lone candidate keeps its vector score; there is nothing to reorder.
        if reranking_model and len(retrieved_chunks) > 1:
            order, rerank_scores = self._rerank_candidates(
                query, retrieved_chunks, reranking_model
            )
            retrieved_indices = [retrieved_indices[i] for i in order]
            retrieved_chunks = [retrieved_chunks[i] for i in order]
            duplicate_indices = [duplicate_indices[i] for i in order]
            scores = rerank_scores
        retrieved_indices = retrieved_indices[:result_limit]
        retrieved_chunks = retrieved_chunks[:result_limit]
        duplicate_indices = duplicate_indices[:result_limit]
        scores = scores[:result_limit]

        if self.config.show_stats:
            avg_relevance = sum(scores) / len(scores) if scores else 0.0
            print(
                f"  ✅ Retrieved {len(retrieved_chunks)} chunks (avg relevance: {avg_relevance:.3f})"
            )

        self.log.debug(
            f"Retrieved {len(retrieved_chunks)} chunks with scores: {[f'{s:.3f}' for s in scores]}"
        )
        snapshot["retrieved_indices"] = retrieved_indices
        snapshot["retrieved_chunks"] = retrieved_chunks
        snapshot["scores"] = scores
        # Other positions holding each retrieved chunk's exact text.
        snapshot["duplicate_indices"] = duplicate_indices
        return snapshot

    def query(self, question: str, include_metadata: bool = True) -> RAGResponse:
        """
        Query the indexed documents with enhanced metadata tracking.

        Each call answers from the chunks retrieved for this question. Earlier
        queries are not included in the prompt.

        Args:
            question: Question to ask about the documents
            include_metadata: Whether to include detailed metadata in response

        Returns:
            RAGResponse with answer, retrieved chunks, and metadata
        """
        search_snapshot = self._search_chunks(question)
        chunks = search_snapshot["retrieved_chunks"]
        scores = search_snapshot["scores"]
        total_indexed_files = search_snapshot["indexed_file_count"]
        total_indexed_chunks = len(search_snapshot["chunks"])

        # Retrieve relevant chunks with metadata
        if include_metadata:
            chunks, scores, chunk_metadata = self._retrieve_chunks_with_metadata(
                question, search_snapshot
            )
        else:
            chunk_metadata = None

        # Build context from retrieved chunks
        context = "\n\n".join(
            [f"Context {i+1}:\n{chunk}" for i, chunk in enumerate(chunks)]
        )

        # Create prompt
        prompt = f"""Based on the following context, please answer the question. If the answer is not in the context, say so.

Context:
{context}

Question: {question}

Answer:"""

        # One question per call — stored history would resend earlier chunks.
        response = self.chat.send(prompt, no_history=True)

        # Build query metadata
        query_metadata = None
        if include_metadata and chunk_metadata:
            # Get unique source files
            source_files = list(
                set(name for m in chunk_metadata for name in m["source_files"])
            )

            query_metadata = {
                "question": question,
                "num_chunks_retrieved": len(chunks),
                "source_files": source_files,
                "total_indexed_files": total_indexed_files,
                "total_indexed_chunks": total_indexed_chunks,
                "average_relevance_score": float(np.mean(scores)) if scores else 0.0,
                "max_relevance_score": float(max(scores)) if scores else 0.0,
                "min_relevance_score": float(min(scores)) if scores else 0.0,
            }

            # Collect source files list
            source_files_list = [m["source_file"] for m in chunk_metadata]
        else:
            source_files_list = None

        return RAGResponse(
            text=response.text,
            chunks=chunks,
            chunk_scores=scores,
            stats=response.stats,
            source_files=source_files_list,
            chunk_metadata=chunk_metadata,
            query_metadata=query_metadata,
        )

    def _save_extracted_markdown(
        self, file_path: str, text: str, metadata: Dict[str, Any], content_key: str
    ):
        """
        Save extracted text as markdown file in cache directory.

        This creates a human-readable markdown version of the extracted text
        that can be used for /dump commands and debugging without re-extraction.
        Uses hash-based naming to match the JSON cache for consistency.

        Args:
            file_path: Path to original document
            text: Extracted text content
            metadata: File metadata (num_pages, vlm_pages, etc.)
            content_key: The document's :meth:`_content_key`
        """
        try:
            from datetime import datetime

            md_path = self._extracted_markdown_path(content_key)

            # Create markdown content with metadata header
            vlm_status = (
                "✅ Enabled"
                if metadata.get("vlm_available", False)
                else "❌ Not Available"
            )
            markdown_content = f"""# Extracted Text from {Path(file_path).name}

## Metadata
**Source File:** {file_path}
**Cache Key:** {content_key}
**Extraction Date:** {datetime.now().isoformat()}
**Pages:** {metadata.get('num_pages', 'N/A')}
**VLM Status:** {vlm_status}
**VLM Pages (with images):** {metadata.get('vlm_pages', 0)}
**Total Images Processed:** {metadata.get('total_images', 0)}

---

## Extracted Content
{text}
"""

            # Write markdown file
            write_text_atomic(md_path, markdown_content, mode=0o644)

            self.log.debug(f"Saved extracted markdown to {md_path}")

        except OSError as e:
            # The markdown is a debugging aid; indexing does not depend on it.
            self.log.warning(
                f"Failed to save markdown cache for {Path(file_path).name}: {e}"
            )

    def clear_cache(self):
        """Delete the files this cache wrote from ``config.cache_dir``.

        Removes chunk caches, signatures, image retry markers, extracted
        Markdown and saved embedding vectors (``vectors_*.npy``). A relative
        path follows the current working directory.

        Raises:
            ValueError: If the path refers to the user home, GAIA home
                or GAIA config directory.
        """
        # An expanded profile variable can introduce a literal tilde.
        configured = Path(self.config.cache_dir)
        cache_dir = configured.resolve()
        profile = Path(gaia_config.GAIA_CONFIG_DIR)
        protected = {
            Path.home().resolve(),
            gaia_config.default_gaia_home().resolve(),
            gaia_config.gaia_home().resolve(),
            profile.resolve(),
            self._config_dir.resolve(),
            self._gaia_home.resolve(),
            Path(os.path.expanduser(profile)).resolve(),
        }
        # Keep refusing home aliases without using them as deletion targets.
        if (
            cache_dir in protected
            or Path(os.path.expanduser(configured)).resolve() in protected
        ):
            raise ValueError(
                f"Refusing to clear RAG cache_dir {cache_dir}: it is your home or "
                "GAIA home directory, not a dedicated cache. Point "
                f"RAGConfig.cache_dir at its own folder (default: "
                f"{default_rag_cache_dir()})."
            )

        with self._state_lock, file_lock(cache_dir / _CACHE_LOCK_NAME):
            removed = 0
            if cache_dir.is_dir():
                for entry in cache_dir.iterdir():
                    if entry.is_file() and _CACHE_OWNED_FILE.search(entry.name):
                        entry.unlink()
                        removed += 1
            self.log.info(
                "Cache cleared: removed %d file(s) from %s", removed, cache_dir
            )

    def get_status(self) -> Dict[str, Any]:
        """Get RAG system status."""
        return {
            "indexed_files": len(self.indexed_files),
            "total_chunks": len(self.chunks) if self.chunks else 0,
            "cache_dir": self.config.cache_dir,
            "embedding_model": self.config.embedding_model,
            "config": {
                "chunk_size": self.config.chunk_size,
                "chunk_overlap": self.config.chunk_overlap,
                "max_chunks": self.config.max_chunks,
            },
        }


def quick_rag(pdf_path: str, question: str, **kwargs) -> str:
    """
    Convenience function for quick RAG query.

    Args:
        pdf_path: Path to PDF file
        question: Question to ask
        **kwargs: Additional config parameters

    Returns:
        Answer text

    Raises:
        ValueError: If pdf_path is empty, question is empty, or file doesn't exist
    """
    # Validate inputs
    if not pdf_path or not pdf_path.strip():
        raise ValueError("PDF path cannot be empty")

    if not question or not question.strip():
        raise ValueError("Question cannot be empty")

    # Check if file exists
    if not os.path.exists(pdf_path):
        raise ValueError(f"PDF file not found: {pdf_path}")

    config = RAGConfig(**kwargs)
    rag = RAGSDK(config)
    # Naming the file is the grant to read it, as in AgentSDK._index_named_document.
    if "allowed_paths" not in kwargs and os.path.isfile(pdf_path):
        rag.path_validator.add_allowed_path(pdf_path)

    result = rag.index_document(pdf_path)
    if not result.get("success"):
        error = result.get("error", "Unknown error")
        raise ValueError(f"Failed to index document: {pdf_path}. Error: {error}")

    response = rag.query(question)
    return response.text
