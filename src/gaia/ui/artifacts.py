# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Documents a chat wrote, shown and edited in the pane beside it.

An artifact is a text document one chat's turns created or edited. Only those
files are served or saved here: the list comes from what the chat recorded
(:mod:`gaia.ui.session_outputs`), never from a path the caller names. A save
names the version it started from and is refused when the file has moved on,
so the user and the agent never overwrite each other unseen.

The user may save while a turn is running: the document is shared. Such a
save is noted beside the chat's undo history, because the turn records the
file as it stands when the turn ends and would otherwise take the user's
edit for its own.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from gaia.agents.base import file_snapshots
from gaia.agents.tools.text_files import text_encoding
from gaia.logger import get_logger
from gaia.security import protected_directory_of, read_block
from gaia.utils.file_lock import write_bytes_atomic

from . import session_outputs
from .database import ChatDatabase
from .utils import document_roots

logger = get_logger(__name__)

MARKDOWN_SUFFIXES = frozenset({".md", ".markdown", ".mdx"})
TEXT_SUFFIXES = frozenset({".txt"})
#: Pages: shown only inside the sandbox :func:`page_html` serves them into.
HTML_SUFFIXES = frozenset({".html", ".htm"})
#: The document types the pane shows and saves. Never a script or a config file.
ARTIFACT_SUFFIXES = MARKDOWN_SUFFIXES | TEXT_SUFFIXES | HTML_SUFFIXES

#: Past this a document is opened in its own app, not held in the page.
MAX_BYTES = 1_000_000

#: Saving re-encodes the whole file, so only encodings that hold any text.
_EDITABLE_ENCODINGS = frozenset({"utf-8", "utf-8-sig", "ascii", "us-ascii"})

#: Edits the user saved while a turn was running, kept beside the chat's snapshots.
USER_EDITS_FILE = "user-edits.json"
MAX_USER_EDITS = 500

Stamp = Tuple[int, int]


class ArtifactError(Exception):
    """A document that cannot be shown or saved.

    *status* is the HTTP status and *code* a stable name the page translates;
    *detail* is the same thing in English for other clients and the log.
    """

    def __init__(self, status: int, code: str, detail: str, **extra: Any):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.extra = extra


def kind_of(path: str) -> Optional[str]:
    """``markdown``, ``text`` or ``html`` for a document the pane shows, else None."""
    suffix = Path(path).suffix.lower()
    if suffix in MARKDOWN_SUFFIXES:
        return "markdown"
    if suffix in TEXT_SUFFIXES:
        return "text"
    if suffix in HTML_SUFFIXES:
        return "html"
    return None


def _key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def version_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stamp_of(path: Path) -> Optional[Stamp]:
    """The file's ``(mtime_ns, size)``, or None when no regular file is there."""
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return st.st_mtime_ns, st.st_size


def list_artifacts(db: ChatDatabase, session_id: str) -> List[Dict[str, Any]]:
    """The documents this chat wrote that are still on disk, newest first."""
    items = []
    for out in session_outputs.list_outputs(db, session_id)["items"]:
        path = out.get("path")
        if out["kind"] != "file" or not path or out.get("change") == "deleted":
            continue
        kind = kind_of(path)
        # Undoing a later edit leaves the earlier version on disk: still a document.
        if kind is None or not os.path.isfile(path):
            continue
        items.append(
            {
                "path": path,
                "name": out["name"],
                "kind": kind,
                "message_id": out["message_id"],
                "change": out["change"],
                "created_at": out["created_at"],
            }
        )
    return items


def _locate(db: ChatDatabase, session_id: str, path: str) -> Path:
    """*path* as one of the chat's documents, checked before it is opened."""
    if not path or "\x00" in path:
        raise ArtifactError(400, "bad_path", "A document path is required.")
    wanted = _key(path)
    known = next(
        (a for a in list_artifacts(db, session_id) if _key(a["path"]) == wanted), None
    )
    if known is None:
        raise ArtifactError(
            404,
            "not_in_chat",
            "This chat has not written that document, or it is no longer on disk, "
            "so it can't be opened here.",
        )
    raw = Path(known["path"])
    if raw.is_symlink():
        raise ArtifactError(400, "symlink", "Symbolic links are not opened here.")
    resolved = raw.resolve(strict=False)
    if not any(resolved.is_relative_to(root) for root in document_roots()):
        raise ArtifactError(
            403, "outside", "That document is outside the folders GAIA shows."
        )
    blocked, _ = read_block(str(resolved))
    if blocked or protected_directory_of(str(resolved)):
        raise ArtifactError(
            403,
            "protected",
            "This file holds credentials or system settings, so GAIA won't open it.",
        )
    return resolved


def _gone(resolved: Path) -> ArtifactError:
    return ArtifactError(404, "gone", f"{resolved.name} is no longer on disk.")


def _read_bytes(resolved: Path) -> Tuple[bytes, os.stat_result]:
    """The file's bytes and the stat of the very file they were read from."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(resolved, flags)
    except (FileNotFoundError, NotADirectoryError) as e:
        raise _gone(resolved) from e
    except PermissionError as e:
        raise ArtifactError(
            403,
            "unreadable",
            f"GAIA is not allowed to read {resolved.name}: {e.strerror}.",
        ) from e
    except OSError as e:  # ELOOP: swapped for a link after the check
        raise ArtifactError(
            400, "symlink", f"{resolved.name} can't be opened here: {e.strerror}."
        ) from e
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise _gone(resolved)
        if st.st_size > MAX_BYTES:
            raise ArtifactError(
                413,
                "too_large",
                f"{resolved.name} is too large to show here ({st.st_size:,} bytes; "
                f"the limit is {MAX_BYTES:,}). Open it in its own app.",
            )
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:  # grew while it was read
        raise ArtifactError(
            413, "too_large", f"{resolved.name} is too large to show here."
        )
    return data, st


def _decode(resolved: Path, data: bytes) -> Tuple[str, str]:
    encoding = text_encoding(resolved)
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as e:
        raise ArtifactError(
            415,
            "not_text",
            f"{resolved.name} is not text GAIA can read ({encoding}: {e.reason}).",
        ) from e
    if "\x00" in text:
        raise ArtifactError(415, "not_text", f"{resolved.name} is not a text file.")
    return text, encoding


def _read_only_reason(encoding: str, st: os.stat_result) -> Optional[str]:
    """Why the pane may show this file but not save it, or None."""
    if encoding.lower().replace("_", "-") not in _EDITABLE_ENCODINGS:
        return "encoding"
    # Replacing a hard-linked file would split it from its other names.
    if st.st_nlink > 1:
        return "hard_link"
    return None


def read_artifact(db: ChatDatabase, session_id: str, path: str) -> Dict[str, Any]:
    """One of the chat's documents in full, with the version a save must name."""
    resolved = _locate(db, session_id, path)
    data, st = _read_bytes(resolved)
    text, encoding = _decode(resolved, data)
    return {
        "path": str(resolved),
        "name": resolved.name,
        "kind": kind_of(str(resolved)),
        # The page edits with LF; a save puts the file's own line endings back.
        "content": text.replace("\r\n", "\n"),
        "version": version_of(data),
        "size": len(data),
        "modified": st.st_mtime,
        "read_only_reason": _read_only_reason(encoding, st),
    }


def write_artifact(
    db: ChatDatabase, session_id: str, path: str, content: str, base_version: str
) -> Dict[str, Any]:
    """Save the user's edit of one of the chat's documents.

    Raises :class:`ArtifactError` 409 ``conflict``, carrying the file's current
    ``version``, when the file is no longer the one the edit started from.
    """
    resolved = _locate(db, session_id, path)
    current, st = _read_bytes(resolved)
    current_version = version_of(current)
    if current_version != base_version:
        raise ArtifactError(
            409,
            "conflict",
            f"{resolved.name} changed on disk since you started editing it.",
            version=current_version,
        )
    old_text, encoding = _decode(resolved, current)
    reason = _read_only_reason(encoding, st)
    if reason is not None:
        raise ArtifactError(
            422,
            f"read_only_{reason}",
            f"{resolved.name} can be read here but not saved "
            f"({'it is saved as ' + encoding if reason == 'encoding' else 'it is hard-linked'}). "
            "Edit it in its own app.",
        )
    text = content.replace("\r\n", "\n")
    if "\r\n" in old_text:
        text = text.replace("\n", "\r\n")
    data = text.encode(encoding)
    if len(data) > MAX_BYTES:
        raise ArtifactError(
            413,
            "too_large",
            f"The document is over the {MAX_BYTES:,}-byte limit for editing here.",
        )
    try:
        # The same file as the one just read, not one swapped in since.
        now = os.lstat(resolved)
        if (now.st_dev, now.st_ino, now.st_mtime_ns, now.st_size) != (
            st.st_dev,
            st.st_ino,
            st.st_mtime_ns,
            st.st_size,
        ):
            raise ArtifactError(
                409,
                "conflict",
                f"{resolved.name} changed on disk while it was being saved.",
                version=state_of(resolved).get("version", current_version),
            )
        write_bytes_atomic(resolved, data, mode=stat.S_IMODE(st.st_mode))
    except FileNotFoundError as e:
        raise _gone(resolved) from e
    except PermissionError as e:
        raise ArtifactError(
            423,
            "locked",
            f"Could not save {resolved.name}: {e.strerror or e}. Close it in "
            "any other app that has it open, then save again.",
        ) from e
    except OSError as e:
        raise ArtifactError(
            500, "save_failed", f"Could not save {resolved.name}: {e.strerror or e}."
        ) from e
    logger.info("Saved the user's edit of %s (%d bytes)", resolved, len(data))
    return {
        "path": str(resolved),
        "version": version_of(data),
        "size": len(data),
        "modified": os.stat(resolved).st_mtime,
    }


def _user_edits_path(session_id: str) -> Path:
    return file_snapshots.snapshots_root() / session_id / USER_EDITS_FILE


def _read_user_edits(session_id: str) -> List[Dict[str, str]]:
    try:
        raw = _user_edits_path(session_id).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    edits = json.loads(raw)
    if not isinstance(edits, list):
        raise ValueError(f"{_user_edits_path(session_id)} is not a list of edits")
    return edits


def note_user_edit(session_id: str, path: str) -> None:
    """Record that the user saved *path* while a turn was running in the chat."""
    edits = _read_user_edits(session_id)
    edits.append(
        {
            "path": path,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    )
    write_bytes_atomic(
        _user_edits_path(session_id),
        json.dumps(edits[-MAX_USER_EDITS:]).encode("utf-8"),
    )


def user_edits_during(
    session_id: str, started_at: Optional[str], finished_at: Optional[str]
) -> List[str]:
    """Files the user saved between a turn's start and its end, oldest first."""
    if not started_at:
        return []
    start = datetime.fromisoformat(started_at)
    end = datetime.fromisoformat(finished_at) if finished_at else None
    paths: List[str] = []
    for edit in _read_user_edits(session_id):
        at = datetime.fromisoformat(edit["at"])
        if at < start or (end is not None and at > end):
            continue
        if edit["path"] not in paths:
            paths.append(edit["path"])
    return paths


def state_of(resolved: Path) -> Dict[str, Any]:
    """What a watcher reports: the file's version now, that it is gone, or why not."""
    try:
        data, _ = _read_bytes(resolved)
    except ArtifactError as e:
        if e.code == "gone":
            return {"type": "deleted"}
        return {"type": "error", "status": e.code}
    return {"type": "changed", "version": version_of(data), "size": len(data)}


#: Policy for a page the pane renders. The page is untrusted: it runs in an
#: opaque origin with no network at all, because the desktop app adds the API
#: token to every request its window makes to the backend.
PAGE_CSP = "; ".join(
    [
        "sandbox allow-scripts",
        "default-src 'none'",
        "script-src 'unsafe-inline'",
        "style-src 'unsafe-inline'",
        "img-src data: blob:",
        "font-src data:",
        "media-src data: blob:",
        "connect-src 'none'",
        "frame-src 'none'",
        "child-src 'none'",
        "worker-src 'none'",
        "manifest-src 'none'",
        "object-src 'none'",
        "form-action 'none'",
        "base-uri 'none'",
        # The app's own page as a browser tab, the desktop app's file:// window, or a dev server.
        "frame-ancestors 'self' file: http://localhost:* http://127.0.0.1:*",
    ]
)

#: Device access a page could ask for; none is ever granted.
PAGE_PERMISSIONS = (
    "camera=(), microphone=(), geolocation=(), display-capture=(), "
    "clipboard-read=(), usb=(), serial=(), hid=(), bluetooth=()"
)

#: Runs first in every rendered page. It removes WebRTC, which no content policy
#: governs and which could otherwise signal out to a STUN or TURN server; then
#: tells the pane what the policy blocked, what failed and where the reader
#: scrolled, and puts the scroll back after a reload.
PAGE_REPORTER = """<script>(function(){
['RTCPeerConnection','webkitRTCPeerConnection','RTCDataChannel','RTCIceTransport','RTCRtpSender','RTCRtpReceiver'].forEach(function(n){try{Object.defineProperty(window,n,{value:undefined,writable:false,configurable:false})}catch(e){}});
var post=function(m){m.gaiaArtifact=1;try{parent.postMessage(m,'*')}catch(e){}};
var cut=function(v,n){return String(v==null?'':v).slice(0,n)};
addEventListener('securitypolicyviolation',function(e){post({type:'blocked',uri:cut(e.blockedURI,200),directive:cut(e.effectiveDirective,40)})});
addEventListener('error',function(e){if(e.message)post({type:'error',message:cut(e.message,300)})});
addEventListener('unhandledrejection',function(e){var r=e.reason;post({type:'error',message:cut(r&&r.message||r,300)})});
var t;addEventListener('scroll',function(){clearTimeout(t);t=setTimeout(function(){post({type:'scroll',y:Math.round(scrollY)})},150)},{passive:true});
var m=/[?&]scroll=(\\d+)/.exec(location.search);
addEventListener('load',function(){if(m)scrollTo(0,+m[1]);post({type:'ready'})});
})();</script>"""

#: A byte-order mark and a doctype stay first, or the page drops into quirks mode.
_PREAMBLE = re.compile(r"\A\ufeff?\s*(?:<!doctype[^>]*>)?", re.IGNORECASE)


def _with_reporter(page: str) -> str:
    """*page* with the reporter as the first thing in it that can run.

    The parser moves a leading script into the head and merges a later
    ``<html>``'s attributes, so no tag is searched for: a ``<head>`` inside a
    comment or a script string can never catch it.
    """
    start = _PREAMBLE.match(page).end()
    return page[:start] + PAGE_REPORTER + page[start:]


def page_html(db: ChatDatabase, session_id: str, path: str) -> str:
    """One of the chat's HTML pages, ready to be served into the pane's sandbox."""
    resolved = _locate(db, session_id, path)
    if kind_of(str(resolved)) != "html":
        raise ArtifactError(
            415,
            "not_a_page",
            f"{resolved.name} is not a web page, so it is not rendered.",
        )
    data, _ = _read_bytes(resolved)
    text, _ = _decode(resolved, data)
    return _with_reporter(text)


def locate(db: ChatDatabase, session_id: str, path: str) -> Path:
    """The membership and safety check alone, for the watcher."""
    return _locate(db, session_id, path)
