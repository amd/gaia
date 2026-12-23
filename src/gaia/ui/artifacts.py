# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Documents a chat wrote, shown and edited in the pane beside it.

An artifact is a text document one chat's turns created or edited. Only those
files are served or saved here: the list comes from what the chat recorded
(:mod:`gaia.ui.session_outputs`), never from a path the caller names. One the
chat wrote outside its folders (Full access, or a write allowed for this chat
alone) is still its own and is shown, unless a link in its path could send the
pane somewhere other than where it was written. A save names the version it
started from and is refused when the file has moved on, so the user and the
agent never overwrite each other unseen.

Every other kind of file the chat wrote is named here too, for the cards under
an answer, and its pictures are served; both pass the same checks. A picture is
only ever an image to the page: an SVG is markup, so it is never sent as text.

The user may save while a turn is running: the document is shared. Such a
save is noted beside the chat's undo history, because the turn records the
file as it stands when the turn ends and would otherwise take the user's
edit for its own.
"""

from __future__ import annotations

import codecs
import hashlib
import io
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from gaia.agents.base import file_snapshots
from gaia.agents.tools.text_files import text_encoding
from gaia.logger import get_logger
from gaia.security import protected_directory_of, read_block
from gaia.utils.file_lock import write_bytes_atomic
from gaia.utils.text_decoding import detect_encoding

from . import session_environment, session_outputs
from .database import ChatDatabase
from .turn_summary import is_openable
from .utils import document_roots

logger = get_logger(__name__)

MARKDOWN_SUFFIXES = frozenset({".md", ".markdown", ".mdx"})
TEXT_SUFFIXES = frozenset({".txt"})

#: Past this a document is opened in its own app, not held in the page.
MAX_BYTES = 1_000_000

#: Pictures shown as themselves, by the media type they are served as.
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".avif": "image/avif",
    ".svg": "image/svg+xml",
}
#: A phone's photo is often a multi-picture JPEG, which any browser draws.
_SAME_TYPE = {"image/mpo": "image/jpeg"}
MAX_IMAGE_BYTES = 20_000_000
#: An SVG is drawn from its markup, so a large one costs far more than its bytes.
MAX_SVG_BYTES = 2_000_000
#: A small file can unpack to a huge picture; past this the page never decodes it.
MAX_IMAGE_PIXELS = 50_000_000

#: How much of each file a preview reads, and how many files one request names.
PREVIEW_BYTES = 2_048
MAX_PREVIEWS = 50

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
    """``markdown`` or ``text`` for a document the pane shows, else None."""
    suffix = Path(path).suffix.lower()
    if suffix in MARKDOWN_SUFFIXES:
        return "markdown"
    if suffix in TEXT_SUFFIXES:
        return "text"
    return None


def path_key(path: str) -> str:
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


def written_keys(db: ChatDatabase, session_id: str) -> set:
    """Every file the chat's turns changed, as :func:`path_key` keys.

    A snapshot taken before a change that hasn't happened, or never did, is
    not a write: a script run snapshots files it may leave alone.
    """
    from ._chat_helpers import active_turn_written_files

    keys = set()
    for answer in db.get_turn_summaries(session_id):
        for f in answer["summary"].get("files") or []:
            keys.add(path_key(f["path"]))
    for turn in file_snapshots.list_turns(session_id):
        for f in turn["files"]:
            if f["change"] in ("created", "edited"):
                keys.add(path_key(f["path"]))
    keys.update(path_key(path) for path in active_turn_written_files(session_id))
    return keys


def _recorded_files(db: ChatDatabase, session_id: str) -> List[Dict[str, Any]]:
    """Every file this chat wrote that is still on disk, newest first.

    ``kind`` is None for one the pane doesn't show.
    """
    written = written_keys(db, session_id)
    items = []
    seen = set()
    for out in session_outputs.list_outputs(db, session_id)["items"]:
        path = out.get("path")
        if out["kind"] not in ("file", "export", "image") or not path:
            continue
        key = path_key(path)
        if out.get("change") == "deleted" or key not in written or key in seen:
            continue
        # Undoing a later edit leaves the earlier version on disk: still a file.
        if not os.path.isfile(path):
            continue
        seen.add(key)
        items.append(
            {
                "path": path,
                "name": out["name"],
                "kind": kind_of(path),
                "message_id": out["message_id"],
                "change": out["change"],
                "created_at": out["created_at"],
            }
        )
    return items


def _recorded_documents(db: ChatDatabase, session_id: str) -> List[Dict[str, Any]]:
    """The documents this chat wrote that are still on disk, newest first."""
    return [f for f in _recorded_files(db, session_id) if f["kind"] is not None]


def granted_folders(db: ChatDatabase, session_id: str) -> List[str]:
    """The folders this chat was given, home or not."""
    session = db.get_session(session_id)
    if session is None:
        return []
    scope = session_environment.describe(db, session)
    return [entry["path"] for entry in scope["folders"]]


#: Set in every Windows reparse tag that redirects to another name: symbolic
#: links, junctions, WSL links. Cloud-file placeholders don't carry it.
_NAME_SURROGATE_BIT = 0x20000000


def _is_link(path: str) -> bool:
    try:
        st = os.lstat(path)
    except OSError as e:
        # A folder that can't be inspected might be a link: refuse, don't guess.
        logger.debug("Treating %s as a link: %s", path, e)
        return True
    return stat.S_ISLNK(st.st_mode) or (
        getattr(st, "st_reparse_tag", 0) & _NAME_SURROGATE_BIT
    )


def _linked(raw: Path) -> bool:
    """Whether any folder on *raw*'s path is a link or junction."""
    parent = Path(os.path.abspath(raw)).parent
    return any(_is_link(str(folder)) for folder in (parent, *parent.parents))


def checked(raw: Path, folders: List[str]) -> Path:
    """*raw* resolved, once it is safe to show; raises :class:`ArtifactError`.

    Inside the document roots or a folder the chat was given, the resolved
    file counts. Elsewhere only the very path the chat wrote does, so a folder
    swapped for a link since the write can't point the pane at another file.
    """
    if raw.is_symlink():
        raise ArtifactError(400, "symlink", "Symbolic links are not opened here.")
    resolved = raw.resolve(strict=False)
    shown = any(resolved.is_relative_to(root) for root in document_roots()) or any(
        session_environment.within(str(resolved), folder) for folder in folders
    )
    if not shown and _linked(raw):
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


def list_artifacts(db: ChatDatabase, session_id: str) -> List[Dict[str, Any]]:
    """Every file the chat wrote, newest first; ``kind`` is None for one the
    pane doesn't show.

    A file the pane would refuse is left out, so it is never opened by itself
    only to say it can't be shown.
    """
    folders = granted_folders(db, session_id)
    items = []
    for item in _recorded_files(db, session_id):
        try:
            checked(Path(item["path"]), folders)
        except ArtifactError as e:
            logger.debug("Not offering %s: %s", item["path"], e)
            continue
        items.append(item)
    return items


def _locate(
    db: ChatDatabase, session_id: str, path: str, recorded=_recorded_documents
) -> Path:
    """*path* as one of the files *recorded* lists, checked before it is opened."""
    if not path or "\x00" in path:
        raise ArtifactError(400, "bad_path", "A document path is required.")
    wanted = path_key(path)
    known = next(
        (a for a in recorded(db, session_id) if path_key(a["path"]) == wanted),
        None,
    )
    if known is None:
        raise ArtifactError(
            404,
            "not_in_chat",
            "This chat has not written that document, or it is no longer on disk, "
            "so it can't be opened here.",
        )
    return checked(Path(known["path"]), granted_folders(db, session_id))


def gone(resolved: Path) -> ArtifactError:
    return ArtifactError(404, "gone", f"{resolved.name} is no longer on disk.")


def open_fd(resolved: Path) -> int:
    """The file opened for reading, never through a link swapped in for it."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    # A named pipe would otherwise hold this thread until something writes to it.
    flags |= getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(resolved, flags)
    except (FileNotFoundError, NotADirectoryError) as e:
        raise gone(resolved) from e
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
    return fd


def _read_bytes(
    resolved: Path, limit: Optional[int] = None
) -> Tuple[bytes, os.stat_result]:
    """The file's bytes and the stat of the very file they were read from."""
    limit = MAX_BYTES if limit is None else limit
    fd = open_fd(resolved)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise gone(resolved)
        if st.st_size > limit:
            raise ArtifactError(
                413,
                "too_large",
                f"{resolved.name} is too large to show here ({st.st_size:,} bytes; "
                f"the limit is {limit:,}). Open it in its own app.",
            )
        data = stream.read(limit + 1)
    if len(data) > limit:  # grew while it was read
        raise ArtifactError(
            413, "too_large", f"{resolved.name} is too large to show here."
        )
    return data, st


def _decode(resolved: Path, data: bytes) -> Tuple[str, str]:
    try:
        encoding = text_encoding(resolved)
        text = data.decode(encoding)
    except UnicodeDecodeError as e:
        raise ArtifactError(
            415,
            "not_text",
            f"{resolved.name} is not text GAIA can read ({e.reason}).",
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


def _image_limit(path: str) -> int:
    """The largest file served as a picture; 0 for a type that isn't one."""
    suffix = Path(path).suffix.lower()
    if suffix not in IMAGE_TYPES:
        return 0
    return MAX_SVG_BYTES if suffix == ".svg" else MAX_IMAGE_BYTES


def _check_picture(resolved: Path, data: bytes, media_type: str) -> None:
    """Refuse bytes that aren't the picture their name says, or unpack too large."""
    from PIL import Image

    try:
        # Reads the header only; the pixels are never decoded here.
        with Image.open(io.BytesIO(data)) as image:
            found, (width, height) = Image.MIME.get(image.format), image.size
            found = _SAME_TYPE.get(found, found)
    except Image.DecompressionBombError:
        found, width, height = media_type, MAX_IMAGE_PIXELS, 2
    except (OSError, ValueError, SyntaxError) as e:
        raise ArtifactError(
            415, "not_image", f"{resolved.name} is not a picture GAIA can read."
        ) from e
    if found != media_type:
        raise ArtifactError(
            415, "not_image", f"{resolved.name} is not the picture its name says."
        )
    if width * height > MAX_IMAGE_PIXELS:
        raise ArtifactError(
            413,
            "too_large",
            f"{resolved.name} has too many pixels to show here. Open it in its own app.",
        )


def read_image(resolved: Path) -> Tuple[bytes, str]:
    """A located picture, as its bytes and media type."""
    limit = _image_limit(str(resolved))
    if not limit:
        raise ArtifactError(415, "not_image", f"{resolved.name} is not a picture.")
    media_type = IMAGE_TYPES[resolved.suffix.lower()]
    data, _ = _read_bytes(resolved, limit)
    if media_type != "image/svg+xml":
        _check_picture(resolved, data, media_type)
    return data, media_type


def _read_head(resolved: Path) -> str:
    """The start of the file as text, reading no more than ``PREVIEW_BYTES``."""
    with os.fdopen(open_fd(resolved), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise gone(resolved)
        data = stream.read(PREVIEW_BYTES)
    cut = len(data) == PREVIEW_BYTES
    try:
        encoding = detect_encoding(data, truncated=cut)
        # The cut can fall inside a character, so its last bytes may be incomplete.
        text = codecs.getincrementaldecoder(encoding)().decode(data, final=not cut)
    except UnicodeDecodeError as e:
        raise ArtifactError(
            415, "not_text", f"{resolved.name} is not text GAIA can read ({e.reason})."
        ) from e
    if "\x00" in text:
        raise ArtifactError(415, "not_text", f"{resolved.name} is not a text file.")
    return text.replace("\r\n", "\n")


def preview_artifacts(
    db: ChatDatabase, session_id: str, paths: List[str]
) -> List[Dict[str, Any]]:
    """What a card says of each of *paths*: a document's first lines, any file's size.

    One file that can't be shown never fails the others: its ``status`` is the
    code :func:`read_artifact` would refuse it with.
    """
    if len(paths) > MAX_PREVIEWS:
        raise ArtifactError(
            400, "bad_path", f"Ask for at most {MAX_PREVIEWS} files at a time."
        )
    known = {path_key(a["path"]): a["path"] for a in _recorded_files(db, session_id)}
    written = written_keys(db, session_id)
    folders = granted_folders(db, session_id)
    items = []
    for path in paths:
        item: Dict[str, Any] = {"path": path, "status": "ok", "text": ""}
        try:
            if not path or "\x00" in path:
                raise ArtifactError(400, "bad_path", "A document path is required.")
            recorded = known.get(path_key(path))
            if recorded is not None:
                resolved = checked(Path(recorded), folders)
                stamp = stamp_of(resolved)
                if stamp is None:
                    raise gone(resolved)
                item["modified"], item["size"] = stamp[0] / 1e9, stamp[1]
                item["openable"] = is_openable(str(resolved))
                item["picture"] = stamp[1] <= _image_limit(str(resolved))
                if kind_of(str(resolved)) is not None:
                    item["text"] = _read_head(resolved)
            elif path_key(path) in written and not os.path.lexists(path):
                item["status"] = "gone"
            else:
                item["status"] = "not_in_chat"
        except ArtifactError as e:
            logger.debug("No preview of %s: %s", path, e)
            item["status"] = e.code
        items.append(item)
    return items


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
        # Stat inside the same handling as the write: a file removed in the
        # moment after it was saved is "gone", not an unhandled 500.
        modified = os.stat(resolved).st_mtime
    except FileNotFoundError as e:
        raise gone(resolved) from e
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
        "modified": modified,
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


def locate(db: ChatDatabase, session_id: str, path: str) -> Path:
    """The membership and safety check alone, for the watcher."""
    return _locate(db, session_id, path)
