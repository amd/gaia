# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""PDF and Office files read for a preview, in a process that can be ended.

These formats let a file of a few kilobytes ask for minutes of work or gigabytes
of memory, and nothing can stop a parser that is halfway through one. So they are
read in a child (:func:`call`), which is ended when it takes too long or too
much. This module is also that child: it imports only what the parsers need.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, Iterator, List, Optional, Tuple

from gaia.logger import get_logger

logger = get_logger(__name__)

#: How long one file, or one PDF page, may take, starting the child included.
TIME_LIMIT_S = 20.0
MEMORY_LIMIT = 1_000_000_000
#: The child ends after this long with nothing to read.
IDLE_S = 60.0
_POLL_S = 0.1

TEXT_CHARS = 512 * 1024
#: Everything the sheets of one workbook may show together.
MAX_TABLE_CHARS = 2_000_000
MAX_ROWS = 500
MAX_COLUMNS = 50
MAX_CELL_CHARS = 500
MAX_SHEETS = 20
MAX_SLIDES = 200

MAX_OFFICE_BYTES = 50_000_000
#: What an Office file, which is a zip, may unpack to.
MAX_OFFICE_UNPACKED = 200_000_000

MAX_PDF_PAGES = 500
MIN_PAGE_WIDTH, MAX_PAGE_WIDTH = 200, 2_000
#: A page can be any shape; past this one is drawn smaller.
MAX_PAGE_PIXELS = 12_000_000


class Refused(Exception):
    """Why there is no preview: an HTTP status, a code the page translates, words."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


def _cell(value: Any) -> str:
    return "" if value is None else str(value)[:MAX_CELL_CHARS]


def table(
    name: str, rows: Iterator[Any], room: int = MAX_TABLE_CHARS
) -> Dict[str, Any]:
    """The first rows and columns of *rows*, up to *room* characters."""
    kept: List[List[str]] = []
    more_columns = more_rows = False
    for row in rows:
        if len(kept) == MAX_ROWS or room <= 0:
            more_rows = True
            break
        row = list(row)
        while row and row[-1] in (None, ""):
            row.pop()
        more_columns = more_columns or len(row) > MAX_COLUMNS
        kept.append([_cell(v) for v in row[:MAX_COLUMNS]])
        room -= sum(map(len, kept[-1]))
    while kept and not kept[-1]:
        kept.pop()
    return {
        "name": name,
        "rows": kept,
        "more_rows": more_rows,
        "more_columns": more_columns,
    }


def _damaged(resolved: Path) -> Refused:
    return Refused(
        415, "damaged", f"{resolved.name} is damaged or isn't what its name says."
    )


def _check_office(resolved: Path) -> None:
    """Refuse an Office file too large to unpack, or one that isn't a zip."""
    try:
        size = os.stat(resolved).st_size
        with zipfile.ZipFile(resolved) as archive:
            unpacked = sum(part.file_size for part in archive.infolist())
    except zipfile.BadZipFile as e:
        raise _damaged(resolved) from e
    if size > MAX_OFFICE_BYTES or unpacked > MAX_OFFICE_UNPACKED:
        raise Refused(
            413,
            "too_large",
            f"{resolved.name} is too large to show here. Open it in its own app.",
        )


def _workbook(resolved: Path) -> List[Dict[str, Any]]:
    import openpyxl

    # Read-only: rows stream, so only the ones shown are ever held.
    book = openpyxl.load_workbook(resolved, read_only=True, data_only=True)
    try:
        sheets: List[Dict[str, Any]] = []
        room = MAX_TABLE_CHARS
        for sheet in book.worksheets[:MAX_SHEETS]:
            # A file may claim any size; without this its claim pads every row.
            sheet.reset_dimensions()
            rows = sheet.iter_rows(max_col=MAX_COLUMNS + 1, values_only=True)
            sheets.append(table(sheet.title, rows, room))
            room -= sum(len(c) for row in sheets[-1]["rows"] for c in row)
        return sheets
    finally:
        book.close()


def _slides(resolved: Path) -> Tuple[str, bool]:
    from pptx import Presentation

    from gaia.rag.pptx_utils import extract_text_from_slide

    with open(resolved, "rb") as stream:
        slides = Presentation(stream).slides
    parts: List[str] = []
    room = TEXT_CHARS
    for n, slide in enumerate(slides, 1):
        if n > MAX_SLIDES or room <= 0:
            return "\f".join(parts), True
        text = extract_text_from_slide(slide, n)
        parts.append(text[:room])
        room -= len(text)
    return "\f".join(parts), room < 0


def _office(resolved: Path) -> Dict[str, Any]:
    from gaia.rag.docx_utils import extract_docx_text

    _check_office(resolved)
    suffix = resolved.suffix.lower()
    try:
        if suffix in (".xlsx", ".xlsm"):
            return {"format": "tables", "tables": _workbook(resolved)}
        if suffix == ".pptx":
            text, more = _slides(resolved)
            return {"format": "slides", "text": text, "truncated": more}
        text = extract_docx_text(str(resolved))
        return {
            "format": "text",
            "text": text[:TEXT_CHARS],
            "truncated": len(text) > TEXT_CHARS,
        }
    except ImportError:
        raise
    except Exception as e:  # the readers raise whatever a broken part trips over
        logger.warning("No preview of %s: %r", resolved, e)
        raise _damaged(resolved) from e


@contextmanager
def _pdf(resolved: Path) -> Iterator[Any]:
    """The PDF, held open under PDFium's lock; its complaints as refusals."""
    import pypdfium2 as pdfium

    from gaia.utils.parsing import PDFIUM_LOCK

    with PDFIUM_LOCK:
        pdf = None
        try:
            pdf = pdfium.PdfDocument(str(resolved))
            yield pdf
        except pdfium.PdfiumError as e:
            if "password" in str(e).lower():
                raise Refused(
                    415, "password", f"{resolved.name} needs a password."
                ) from e
            raise _damaged(resolved) from e
        finally:
            if pdf is not None:
                pdf.close()


def _pdf_pages(resolved: Path) -> Dict[str, Any]:
    with _pdf(resolved) as pdf:
        count = len(pdf)
        sizes = [list(pdf.get_page_size(i)) for i in range(min(count, MAX_PDF_PAGES))]
    return {
        "format": "pages",
        "pages": sizes,
        "page_count": count,
        "truncated": count > len(sizes),
    }


def render_page(resolved: Path, page: int, width: int) -> bytes:
    """Page *page* (from 1) of a PDF as a PNG about *width* pixels wide."""
    from gaia.utils.parsing import PdfRenderError, pdf_page_to_image

    if resolved.suffix.lower() != ".pdf":
        raise Refused(415, "not_pdf", f"{resolved.name} is not a PDF.")
    with _pdf(resolved) as pdf:
        if not 1 <= page <= len(pdf):
            raise Refused(404, "no_page", f"{resolved.name} has no page {page}.")
        page_width, page_height = (max(1.0, s) for s in pdf.get_page_size(page - 1))
    scale = min(MAX_PAGE_WIDTH, max(MIN_PAGE_WIDTH, width)) / page_width
    scale = min(scale, (MAX_PAGE_PIXELS / (page_width * page_height)) ** 0.5)
    try:
        return pdf_page_to_image(resolved, page - 1, scale)
    except PdfRenderError as e:
        raise _damaged(resolved) from e


def read_office(path: str) -> Dict[str, Any]:
    return _office(Path(path))


def read_pdf(path: str) -> Dict[str, Any]:
    return _pdf_pages(Path(path))


def draw_page(path: str, page: int, width: int) -> bytes:
    return render_page(Path(path), page, width)


_CALLS: Dict[str, Callable[..., Any]] = {
    f.__name__: f for f in (read_office, read_pdf, draw_page)
}


# ── The child ────────────────────────────────────────────────────────────────


def _answer(request: Dict[str, Any]) -> Tuple[Dict[str, Any], bytes]:
    try:
        result = _CALLS[request["call"]](*request["args"])
    except Refused as e:
        return {"refused": [e.status, e.code, e.detail]}, b""
    except (MemoryError, RecursionError):
        return {"over": "memory"}, b""
    except Exception as e:  # reported to the parent, which raises it
        return {"error": f"{type(e).__name__}: {e}"}, b""
    if isinstance(result, bytes):
        return {"bytes": True}, result
    return {}, json.dumps(result).encode("utf-8")


def serve(requests: BinaryIO, answers: BinaryIO) -> None:
    """Answer one JSON line at a time until the parent closes the pipe."""
    for line in requests:
        head, body = _answer(json.loads(line))
        answers.write(json.dumps({**head, "size": len(body)}).encode("utf-8") + b"\n")
        answers.write(body)
        answers.flush()


# ── The parent ───────────────────────────────────────────────────────────────


def _memory_of(pid: int) -> int:
    """What the child and its own children hold; a venv's python is a launcher."""
    import psutil

    try:
        process = psutil.Process(pid)
        family = [process, *process.children(recursive=True)]
    except psutil.Error:
        return 0
    total = 0
    for member in family:
        try:
            total += member.memory_info().rss
        except psutil.Error:
            continue  # it ended while being counted
    return total


def _child_env() -> Dict[str, str]:
    """The child must import this copy of GAIA, not another install."""
    from gaia.env import child_env
    from gaia.frozen import is_frozen

    if is_frozen():
        return child_env(relaunch_self=True, extra={"PYTHONPATH": ""})
    here = str(Path(__file__).resolve().parents[2])
    inherited = os.environ.get("PYTHONPATH")
    paths = [here, inherited] if inherited else [here]
    return child_env(extra={"PYTHONPATH": os.pathsep.join(paths)})


class _Reader:
    """The one child, started when first needed and ended when idle."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._child: Optional[subprocess.Popen] = None
        self._idle: Optional[threading.Timer] = None

    def _started(self) -> subprocess.Popen:
        if self._child is None or self._child.poll() is not None:
            self._child = subprocess.Popen(  # pylint: disable=consider-using-with
                [sys.executable, "-m", __name__],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=_child_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        return self._child

    def _end(self) -> None:
        child, self._child = self._child, None
        if child is None:
            return
        child.kill()
        child.wait()
        for pipe in (child.stdin, child.stdout):
            try:
                pipe.close()
            except OSError:
                pass  # the unsent request went with the child

    def close(self) -> None:
        with self._lock:
            self._end()

    def ask(self, call_name: str, args: Tuple[Any, ...]) -> Tuple[Dict, bytes]:
        """The child's answer, or ``{"over": "time" | "memory"}`` when it was ended."""
        with self._lock:
            if self._idle is not None:
                self._idle.cancel()
            started = time.monotonic()
            child = self._started()
            done = threading.Event()
            over: List[str] = []

            def watch() -> None:
                while not done.wait(_POLL_S):
                    if time.monotonic() - started > TIME_LIMIT_S:
                        over.append("time")
                    elif _memory_of(child.pid) > MEMORY_LIMIT:
                        over.append("memory")
                    else:
                        continue
                    child.kill()
                    return

            watcher = threading.Thread(target=watch, daemon=True)
            watcher.start()
            line, body = b"", b""
            try:
                request = json.dumps({"call": call_name, "args": args})
                child.stdin.write(request.encode("utf-8") + b"\n")
                child.stdin.flush()
                line = child.stdout.readline()
                body = child.stdout.read(json.loads(line)["size"]) if line else b""
            except OSError as e:
                logger.info("The preview reader stopped: %s", e)
            finally:
                done.set()
                watcher.join()
            if over or not line or len(body) != json.loads(line)["size"]:
                code = child.poll()
                self._end()
                return {"over": over[0] if over else f"exit {code}"}, b""
            self._idle = threading.Timer(IDLE_S, self.close)
            self._idle.daemon = True
            self._idle.start()
            return json.loads(line), body


_reader = _Reader()
#: Files that ran over, by path and version, so each is only tried once.
_ran_over: Dict[Tuple[str, str], None] = {}


def call(name: str, resolved: Path, version: str, *args: Any) -> Any:
    """Run one of the readers on *resolved* in the child; raises :class:`Refused`."""
    key = (str(resolved), version)
    if key not in _ran_over:
        head, body = _reader.ask(name, (str(resolved), *args))
        if "over" not in head:
            if "refused" in head:
                raise Refused(*head["refused"])
            if "error" in head:
                raise OSError(head["error"])
            return body if head.get("bytes") else json.loads(body)
        logger.warning("No preview of %s: over its %s limit", resolved, head["over"])
        _ran_over[key] = None
        while len(_ran_over) > 200:
            del _ran_over[next(iter(_ran_over))]
    raise Refused(
        413,
        "too_large",
        f"{resolved.name} takes too much to show here. Open it in its own app.",
    )


if __name__ == "__main__":
    # A parser that prints must not write into the answers.
    _answers = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    serve(sys.stdin.buffer, _answers)
