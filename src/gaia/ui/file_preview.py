# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Read-only previews of the files an answer names, for the pane beside the chat.

A preview is offered for a file the chat wrote, one its answers drew on, and,
on the PC itself, one inside a folder the chat was given. Every path then passes
the document pane's own checks (:mod:`gaia.ui.artifacts`): no links out, no
credentials, no system folders. Network paths are refused before anything
touches them, because on Windows merely looking one up signs in to that server.

A previewed file is untrusted. It reaches the page as text, as table cells, or as
bytes for an ``<img>``, ``<audio>`` or ``<video>``; a PDF is drawn here, so its
scripts, forms and links never run. Only the start of a large file is read.
"""

from __future__ import annotations

import csv
import io
import os
import stat
from pathlib import Path
from typing import Any, BinaryIO, Dict, Iterator, Optional, Tuple

from gaia.logger import get_logger
from gaia.utils.text_decoding import detect_encoding

from . import artifacts, preview_parsers, session_environment
from .artifacts import ArtifactError
from .database import ChatDatabase
from .turn_summary import is_openable

logger = get_logger(__name__)

#: The most text one preview reads; the page says when there is more.
TEXT_BYTES = 512 * 1024
#: A web page cut in the middle draws wrongly, so it gets more room.
HTML_BYTES = 2_000_000
SNIFF_BYTES = 8_192

CHUNK_BYTES = 256 * 1024

AUDIO_TYPES = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".flac": "audio/flac",
    ".weba": "audio/webm",
}
VIDEO_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".ogv": "video/ogg",
    ".mkv": "video/x-matroska",
}
MEDIA_TYPES = {**AUDIO_TYPES, **VIDEO_TYPES}

_VIEWERS = {
    **dict.fromkeys(artifacts.IMAGE_TYPES, "image"),
    **dict.fromkeys(AUDIO_TYPES, "audio"),
    **dict.fromkeys(VIDEO_TYPES, "video"),
    ".pdf": "pdf",
    ".docx": "document",
    ".pptx": "document",
    ".xlsx": "table",
    ".xlsm": "table",
}
#: Types shown some other way than plain text, once they prove to be text.
_TEXT_VIEWERS = {
    **dict.fromkeys(artifacts.MARKDOWN_SUFFIXES, "markdown"),
    ".csv": "table",
    ".tsv": "table",
    ".json": "json",
    ".html": "html",
    ".htm": "html",
}


def is_network_path(path: str) -> bool:
    """Whether *path* names another computer, or a Windows device namespace."""
    return path.replace("\\", "/").startswith(("//", "/??/"))


def _used_paths(db: ChatDatabase, session_id: str) -> Iterator[str]:
    """Files the chat's answers drew on or generated, besides the ones they wrote."""
    for answer in db.get_turn_summaries(session_id):
        summary = answer["summary"]
        for used in summary.get("documents") or []:
            yield used.get("path")
        for made in summary.get("outputs") or []:
            if made.get("kind") in ("image", "audio", "document"):
                yield made.get("path")


def locate(
    db: ChatDatabase, session_id: str, path: str, *, on_pc: bool = False
) -> Path:
    """*path*, once this chat may show it; raises :class:`ArtifactError`.

    *on_pc* adds the chat's folders to what it wrote and used. A phone or
    another computer never gets that far.
    """
    if not path or "\x00" in path:
        raise ArtifactError(400, "bad_path", "A file path is required.")
    if is_network_path(path):
        raise ArtifactError(
            403, "network", "GAIA doesn't preview files on another computer."
        )
    # Past a link, ".." leads somewhere else than the path reads.
    if not os.path.isabs(path) or ".." in path.replace("\\", "/").split("/"):
        raise ArtifactError(400, "bad_path", "A full file path is required.")
    key = artifacts.path_key(path)
    folders = artifacts.granted_folders(db, session_id)
    if key in artifacts.written_keys(db, session_id) or any(
        artifacts.path_key(used) == key
        for used in _used_paths(db, session_id)
        if used and os.path.isabs(used)
    ):
        if not os.path.lexists(path):
            raise artifacts.gone(Path(path))
        resolved = artifacts.checked(Path(path), folders)
    else:
        # Another drive may be a network one, which ``within`` would reach out to.
        drive = os.path.splitdrive(path)[0].lower()
        near = [f for f in folders if os.path.splitdrive(f)[0].lower() == drive]
        # ``within`` follows links, so one inside a folder can't lead out of it.
        if not on_pc or not any(session_environment.within(path, f) for f in near):
            raise ArtifactError(
                404,
                "not_in_chat",
                "This chat didn't write or use that file, and it isn't in the "
                "chat's folders.",
            )
        resolved = artifacts.checked(Path(path), folders)
    if resolved.is_dir():
        raise ArtifactError(400, "folder", f"{resolved.name} is a folder.")
    if resolved.exists() and not resolved.is_file():
        raise ArtifactError(400, "bad_path", f"{resolved.name} is not a file.")
    return resolved


def _open(resolved: Path) -> Tuple[BinaryIO, os.stat_result]:
    """The file and the stat of the very file opened."""
    stream = os.fdopen(artifacts.open_fd(resolved), "rb")
    st = os.fstat(stream.fileno())
    if not stat.S_ISREG(st.st_mode):
        stream.close()
        raise artifacts.gone(resolved)
    return stream, st


def _not_text(resolved: Path) -> ArtifactError:
    return ArtifactError(415, "not_text", f"{resolved.name} is not a text file.")


def _decode(resolved: Path, data: bytes, cut: bool) -> str:
    """*data* as text. One damaged byte in a long log doesn't hide the rest."""
    try:
        encoding = detect_encoding(data, truncated=cut)
    except UnicodeDecodeError as e:
        raise _not_text(resolved) from e
    text = data.decode(encoding, errors="replace")
    if "\x00" in text:
        raise _not_text(resolved)
    if cut and text.endswith("\ufffd"):  # the cut fell inside a character
        text = text.rstrip("\ufffd")
    return text.replace("\r\n", "\n")


def _viewer(resolved: Path, head: bytes, size: int) -> str:
    """How the page shows this file, or ``none``. Its bytes outrank its name."""
    if size == 0:
        return "empty"
    suffix = resolved.suffix.lower()
    if suffix in _VIEWERS:
        return _VIEWERS[suffix]
    try:
        _decode(resolved, head, len(head) < size)
    except ArtifactError:
        return "none"
    return _TEXT_VIEWERS.get(suffix, "text")


def version_of(st: os.stat_result) -> str:
    return f"{st.st_mtime_ns}-{st.st_size}"


def describe(resolved: Path) -> Dict[str, Any]:
    """The file's facts and how to show it."""
    stream, st = _open(resolved)
    with stream:
        head = stream.read(SNIFF_BYTES)
    return {
        "path": str(resolved),
        "name": resolved.name,
        "size": st.st_size,
        "modified": st.st_mtime,
        "version": version_of(st),
        "viewer": _viewer(resolved, head, st.st_size),
        "openable": is_openable(str(resolved)),
    }


def state_of(resolved: Path) -> Dict[str, Any]:
    """What a watcher reports: the file's version now, or that it is gone."""
    try:
        st = os.stat(resolved)
    except (FileNotFoundError, NotADirectoryError):
        return {"type": "deleted"}
    except OSError:
        return {"type": "error", "status": "unreadable"}
    if not stat.S_ISREG(st.st_mode):
        return {"type": "deleted"}
    return {"type": "changed", "version": version_of(st), "size": st.st_size}


# ── Content ──────────────────────────────────────────────────────────────────


def _delimited(resolved: Path, text: str, cut: bool) -> Dict[str, Any]:
    first = text.split("\n", 1)[0]
    delimiter = "\t" if resolved.suffix.lower() == ".tsv" else ","
    if delimiter == "," and "," not in first:
        # Excel writes ";" where the comma is the decimal mark.
        delimiter = next((d for d in (";", "\t") if d in first), ",")
    if cut and "\n" in text:
        text = text[: text.rindex("\n") + 1]
    table = preview_parsers.table(
        "", csv.reader(io.StringIO(text), delimiter=delimiter)
    )
    table["more_rows"] = table["more_rows"] or cut
    return table


def _parsed(name: str, resolved: Path, *args: Any) -> Any:
    """What the parsers' own process makes of *resolved*."""
    stream, st = _open(resolved)
    stream.close()
    try:
        return preview_parsers.call(name, resolved, version_of(st), *args)
    except preview_parsers.Refused as e:
        raise ArtifactError(e.status, e.code, e.detail) from e


def read_content(resolved: Path) -> Dict[str, Any]:
    """What the page draws: text, tables or a PDF's page sizes."""
    viewer = _VIEWERS.get(resolved.suffix.lower())
    if viewer == "pdf":
        return _parsed("read_pdf", resolved)
    if viewer in ("document", "table"):
        return _parsed("read_office", resolved)
    if viewer is not None:
        raise _not_text(resolved)
    kind = _TEXT_VIEWERS.get(resolved.suffix.lower())
    limit = HTML_BYTES if kind == "html" else TEXT_BYTES
    stream, st = _open(resolved)
    with stream:
        data = stream.read(limit)
    cut = st.st_size > len(data)
    text = _decode(resolved, data, cut)
    if kind == "table":
        try:
            return {
                "format": "tables",
                "tables": [_delimited(resolved, text, cut)],
                "truncated": cut,
            }
        except csv.Error as e:
            logger.info("Showing %s as text: %s", resolved, e)
    return {"format": "text", "text": text, "truncated": cut}


def render_page(resolved: Path, page: int, width: int) -> bytes:
    """Page *page* (from 1) of a PDF as a PNG about *width* pixels wide."""
    if resolved.suffix.lower() != ".pdf":
        raise ArtifactError(415, "not_pdf", f"{resolved.name} is not a PDF.")
    return _parsed("draw_page", resolved, page, width)


# ── Audio and video ──────────────────────────────────────────────────────────


def parse_range(header: Optional[str], size: int) -> Optional[Tuple[int, int]]:
    """The first and last byte a ``Range`` header asks for, or None for all of it.

    Raises :class:`ArtifactError` 416 when none of it exists. Several ranges at
    once are answered with the whole file, which HTTP allows.
    """
    unit, _, spec = (header or "").strip().partition("=")
    first, dash, last = spec.strip().partition("-")
    if unit.lower() != "bytes" or not dash or "," in spec:
        return None
    if not all(p.isascii() and p.isdigit() for p in (first, last) if p):
        return None
    if first:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
        if last and int(last) < start:
            return None
    elif last:
        start, end = max(0, size - int(last)), size - 1
    else:
        return None
    if start >= size or start > end:
        raise ArtifactError(416, "bad_range", "The file has no such part.", size=size)
    return start, end


def open_media(resolved: Path) -> Tuple[BinaryIO, int, str]:
    """A sound or video to stream: the open file, its size and media type."""
    media_type = MEDIA_TYPES.get(resolved.suffix.lower())
    if media_type is None:
        raise ArtifactError(415, "not_media", f"{resolved.name} can't be played.")
    stream, st = _open(resolved)
    return stream, st.st_size, media_type


def read_span(stream: BinaryIO, start: int, end: int) -> Iterator[bytes]:
    with stream:
        stream.seek(start)
        left = end - start + 1
        while left > 0:
            chunk = stream.read(min(CHUNK_BYTES, left))
            if not chunk:
                return
            left -= len(chunk)
            yield chunk
