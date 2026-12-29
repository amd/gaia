# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Files added to feedback: what may be sent, checked before anything leaves the PC.

The intake checks the same rules again (``workers/admin/src/feedbackfiles.ts``).
A file's content can't be redacted, so it goes as it is and the dialog says so.
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Dict, List, Optional, Sequence, Tuple

from gaia.feedback import FeedbackError

#: Files in one report, a screenshot included.
MAX_FILES = 4
MAX_FILE_BYTES = 1_500_000
MAX_FILES_BYTES = 3_000_000
MAX_NAME = 200

#: What each kind of content may be called.
EXTENSIONS: Dict[str, Tuple[str, ...]] = {
    "png": ("png",),
    "jpeg": ("jpg", "jpeg"),
    "webp": ("webp",),
    "pdf": ("pdf",),
    "docx": ("docx",),
    "pptx": ("pptx",),
    "xlsx": ("xlsx",),
    "text": ("txt", "md", "log", "csv"),
}
_OFFICE = (
    ("docx", b"word/document.xml"),
    ("pptx", b"ppt/presentation.xml"),
    ("xlsx", b"xl/workbook.xml"),
)
_BINARY = re.compile("[\x00-\x08\x0e-\x1a\x1c-\x1f\x7f]")
# Controls, path separators and direction overrides can disguise what a name says.
_NAME_NOISE = re.compile(
    "[\x00-\x1f\x7f-\x9f\\\\/\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)


def file_kind(data: bytes) -> Optional[str]:
    """What *data* is by its content, or None for anything not accepted."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        # A zip keeps its entries' names in the clear. Macros are refused.
        if b"[Content_Types].xml" not in data or b"vbaProject.bin" in data:
            return None
        return next((kind for kind, part in _OFFICE if part in data), None)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return None if _BINARY.search(text) else "text"


def _clean_name(name: str) -> str:
    """*name* without the characters the intake refuses, cut to fit before its extension."""
    name = _NAME_NOISE.sub("_", name).strip()
    stem, dot, ext = name.rpartition(".")
    if len(name) > MAX_NAME and dot:
        return f"{stem[: MAX_NAME - len(ext) - 1]}.{ext}"
    return name


def check(files: Sequence[Tuple[str, str]]) -> List[Dict[str, str]]:
    """The payload's ``files`` from ``(name, base64)`` pairs; raises FeedbackError on a bad one."""
    if len(files) > MAX_FILES:
        raise FeedbackError(f"A report takes at most {MAX_FILES} files.")
    out: List[Dict[str, str]] = []
    total = 0
    for raw_name, encoded in files:
        name = _clean_name(raw_name)
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as e:
            raise FeedbackError(f"{name!r} arrived damaged; add it again.") from e
        if not data:
            raise FeedbackError(f"{name!r} is empty.")
        if len(data) > MAX_FILE_BYTES:
            raise FeedbackError(
                f"{name!r} is over {MAX_FILE_BYTES / 1e6:g} MB, the most one file can be."
            )
        total += len(data)
        if total > MAX_FILES_BYTES:
            raise FeedbackError(
                f"The files are over {MAX_FILES_BYTES / 1e6:g} MB together."
            )
        kind = file_kind(data)
        if kind is None or name.rpartition(".")[2].lower() not in EXTENSIONS[kind]:
            raise FeedbackError(
                f"{name!r} can't be sent: its content isn't one of the types a report "
                "takes (PNG, JPEG, WebP, PDF, Word, PowerPoint, Excel, or UTF-8 text)."
            )
        out.append({"name": name, "data": base64.b64encode(data).decode("ascii")})
    return out
