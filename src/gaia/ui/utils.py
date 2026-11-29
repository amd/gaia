# Copyright(C) 2024-2025 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Shared utility functions and constants for GAIA Agent UI.

Contains helper functions and data shared across multiple router modules:
- File-related constants (allowed extensions, text extensions)
- Path sanitization and validation
- Data-conversion helpers (session, message, document -> response models)
- Filesystem helpers (format_size, quick links, Windows drives)
"""

import hashlib
import json
import logging
import os
import re
import stat
import string
from contextlib import contextmanager
from pathlib import Path
from typing import Generator, List, Optional, Sequence, Tuple
from urllib.parse import unquote

from fastapi import HTTPException
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response

from gaia.audio.media import AUDIO_EXTENSIONS, VIDEO_EXTENSIONS
from gaia.config import (
    GAIA_HOME_IS_FS_ROOT,
    UnsafeGaiaHomeError,
    unsafe_gaia_home_reason,
)
from gaia.home import DOCUMENT_COPIES_SUBDIR
from gaia.llm import lemonade_embedded
from gaia.utils.hashing import sha256_file
from gaia.utils.image_formats import IMAGE_EXTENSIONS
from gaia.utils.user_folders import documents_dir

from .database import ChatDatabase
from .models import (
    DocumentResponse,
    FileEntry,
    MessageResponse,
    QuickLink,
    SessionResponse,
    SourceInfo,
)

logger = logging.getLogger(__name__)


# ── Constants ──────────────────────────────────────────────────────────────────

# Allowed document extensions for upload.
#
# IMPORTANT: Only include extensions that have a real extractor in
# ``src/gaia/rag/sdk.py::_extract_text_from_file``. Adding an extension here
# without a corresponding extractor causes the RAG pipeline to fall through
# to the "unknown file type, read as text" branch, which silently indexes
# binary garbage (Word/PowerPoint are ZIP containers, legacy .xls is BIFF,
# etc.) and poisons retrieval quality.
#
# Notable intentional exclusions (no parser ships with GAIA today):
#   .doc/.ppt — legacy binary formats; python-docx/python-pptx read only the
#               modern XML formats (.docx/.pptx)
#   .xls (legacy BIFF) — openpyxl only handles .xlsx; would raise on open
# NOTE: .pptx and .docx ARE supported — python-pptx and python-docx ship with
# GAIA. See ``_UNSUPPORTED_CATEGORIES`` below for the user-facing rejection hint.
#
# FOLDER_INDEX_EXTENSIONS is what a folder walk indexes. Images are indexable
# only when the user picks the file (see ``gaia.utils.image_formats``).
FOLDER_INDEX_EXTENSIONS = frozenset(
    {
        ".pdf",
        ".pptx",
        ".docx",
        ".txt",
        ".md",
        ".mdx",
        ".markdown",
        ".rst",
        ".csv",
        ".json",
        ".xlsx",
        ".epub",
        ".html",
        ".htm",
        ".xml",
        ".svg",
        ".yaml",
        ".yml",
        ".py",
        ".js",
        ".ts",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".rs",
        ".go",
        ".rb",
        ".sh",
        ".bat",
        ".ps1",
        ".log",
        ".cfg",
        ".ini",
        ".toml",
    }
)

ALLOWED_EXTENSIONS = FOLDER_INDEX_EXTENSIONS | IMAGE_EXTENSIONS

# Text file extensions for preview endpoint
TEXT_EXTENSIONS = frozenset(
    {
        ".txt",
        ".md",
        ".mdx",
        ".markdown",
        ".rst",
        ".csv",
        ".tsv",
        ".json",
        ".xml",
        ".yaml",
        ".yml",
        ".py",
        ".js",
        ".ts",
        ".html",
        ".css",
        ".log",
        ".ini",
        ".cfg",
        ".toml",
        ".sql",
        ".sh",
        ".bat",
        ".ps1",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".rs",
        ".go",
        ".rb",
    }
)


def unsupported_type_message(filename: str) -> str:
    """Why *filename* can't be indexed, in words a user can act on."""
    suffix = Path(filename).suffix.lower()
    if not suffix:
        return (
            f"File type not allowed: '{filename}' has no file extension, so GAIA "
            "can't tell what kind of document it is. Rename it with the right "
            "extension (for example .txt or .pdf) and index it again."
        )
    return (
        f"File type not allowed: GAIA can't index {suffix} files. It indexes "
        "PDF, Word (.docx), PowerPoint (.pptx), Excel (.xlsx), text, Markdown, "
        "CSV, JSON, HTML, XML, YAML and source-code files."
    )


# Threshold for switching to background indexing
LARGE_FILE_THRESHOLD = 5 * 1024 * 1024  # 5 MB


# ── Data Conversion Helpers ────────────────────────────────────────────────────


def session_to_response(
    session: dict, effective_model: Optional[str] = None
) -> SessionResponse:
    """Convert database session dict to response model."""
    return SessionResponse(
        id=session["id"],
        title=session["title"],
        title_is_custom=bool(session.get("title_is_custom", 0)),
        created_at=session["created_at"],
        updated_at=session["updated_at"],
        model=session["model"],
        effective_model=effective_model,
        system_prompt=session.get("system_prompt"),
        message_count=session.get("message_count", 0),
        document_ids=session.get("document_ids", []),
        private=bool(session.get("private", 0)),
        agent_type=session.get("agent_type") or "gaia",
        device=session.get("device") or "gpu",
        # Filter semantics (#1596): null = "every connected mailbox" — must
        # reach the frontend as null so the selector shows no phantom pick.
        mail_provider=session.get("mail_provider"),
        pinned=bool(session.get("pinned", 0)),
        unread=bool(session.get("unread", 0)),
        last_run_status=session.get("last_run_status"),
        kind=session.get("kind") or "chat",
        task_list=_listable_task_list(session),
    )


def _listable_task_list(session: dict) -> Optional[dict]:
    """The row's task list; an unreadable one is logged, not allowed to fail the list.

    The chat turn that next opens this session clears it with a visible warning
    (``TaskListMixin.bind_task_list_store``).
    """
    try:
        return ChatDatabase.decode_task_list(session)
    except ValueError as exc:
        logger.error("Session list: %s", exc)
        return None


def _steps_to_response(msg: dict, step_model) -> Optional[list]:
    """A message's persisted steps; one unreadable step never hides the rest."""
    raw_steps = msg["agent_steps"]
    if isinstance(raw_steps, str):
        try:
            raw_steps = json.loads(raw_steps)
        except json.JSONDecodeError as e:
            logger.error("Message %s has unreadable agent_steps: %s", msg.get("id"), e)
            return None
    steps = []
    for raw in raw_steps:
        try:
            steps.append(step_model(**raw))
        except (TypeError, ValueError) as e:
            logger.error(
                "Message %s: dropped step %r that no longer validates: %s",
                msg.get("id"),
                raw.get("id") if isinstance(raw, dict) else raw,
                e,
            )
    return steps


def message_to_response(msg: dict) -> MessageResponse:
    """Convert database message dict to response model."""
    from .models import AgentStepResponse

    sources = None
    if msg.get("rag_sources"):
        try:
            raw_sources = msg["rag_sources"]
            if isinstance(raw_sources, str):
                raw_sources = json.loads(raw_sources)
            sources = [SourceInfo(**s) for s in raw_sources]
        except (json.JSONDecodeError, TypeError, ValueError) as e:
            logger.error("Message %s has unreadable rag_sources: %s", msg.get("id"), e)
            sources = None

    agent_steps = None
    if msg.get("agent_steps"):
        agent_steps = _steps_to_response(msg, AgentStepResponse)

    # Map inference_stats column to stats response field
    stats = None
    if msg.get("inference_stats"):
        try:
            from .models import InferenceStatsResponse

            raw_stats = msg["inference_stats"]
            if isinstance(raw_stats, str):
                raw_stats = json.loads(raw_stats)
            stats = InferenceStatsResponse(**raw_stats)
        except Exception:
            stats = None

    turn_summary = None
    if msg.get("turn_summary"):
        from pydantic import ValidationError

        from .models import TurnSummaryResponse

        try:
            turn_summary = TurnSummaryResponse(**msg["turn_summary"])
        except (ValidationError, TypeError) as exc:
            logger.warning(
                "Message %s turn summary does not match the schema: %s",
                msg.get("id"),
                exc,
            )

    page_elements = None
    if msg.get("page_elements"):
        from pydantic import ValidationError

        from gaia.browser.picked import PageElement

        try:
            page_elements = [PageElement(**e) for e in msg["page_elements"]]
        except (ValidationError, TypeError) as exc:
            logger.warning(
                "Message %s picked elements do not match the schema: %s",
                msg.get("id"),
                exc,
            )

    return MessageResponse(
        id=msg["id"],
        session_id=msg["session_id"],
        role=msg["role"],
        content=msg["content"],
        created_at=msg["created_at"],
        rag_sources=sources,
        agent_steps=agent_steps,
        stats=stats,
        turn_summary=turn_summary,
        page_elements=page_elements,
        library_notices=msg.get("library_notices"),
        stopped=bool(msg.get("stopped")),
        failed=bool(msg.get("failed")),
        agent_program=msg.get("agent_program"),
        failure=msg.get("failure"),
    )


def doc_to_response(doc: dict) -> DocumentResponse:
    """Convert database document dict to response model."""
    return DocumentResponse(
        id=doc["id"],
        filename=doc["filename"],
        filepath=doc["filepath"],
        file_size=doc.get("file_size", 0),
        chunk_count=doc.get("chunk_count", 0),
        indexed_at=doc["indexed_at"],
        last_accessed_at=doc.get("last_accessed_at"),
        sessions_using=doc.get("sessions_using", 0),
        indexing_status=doc.get("indexing_status", "complete"),
        last_error=doc.get("last_error"),
        error_kind=doc.get("error_kind"),
    )


# ── Path Sanitization / Validation ─────────────────────────────────────────────


def sanitize_document_path(user_path: str) -> Path:
    """Sanitize a user-provided file path for document upload.

    Resolves the path, validates it is absolute, checks for null bytes,
    and enforces an extension allowlist. Returns a safe Path object
    that has been fully validated.

    Args:
        user_path: Raw file path string from user input.

    Returns:
        A resolved, validated Path object safe for filesystem operations.

    Raises:
        HTTPException: If the path is invalid, contains traversal, or
            has a disallowed extension.
    """
    # Reject null bytes early (before any path operations)
    if "\x00" in user_path:
        raise HTTPException(status_code=400, detail="Invalid file path")

    # Check symlink before resolve (resolve follows symlinks silently)
    if Path(user_path).is_symlink():
        raise HTTPException(status_code=400, detail="Symbolic links are not supported")

    # Resolve to absolute canonical path (eliminates .., etc.)
    resolved = Path(user_path).resolve()

    # Verify the path is absolute
    if not resolved.is_absolute():
        raise HTTPException(status_code=400, detail="Invalid file path")

    # Check file extension against allowlist
    ext = resolved.suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        # Provide categorized feedback for common unsupported types
        _UNSUPPORTED_CATEGORIES = {
            "image": (
                {".ico", ".heic", ".heif"},
                "This image format cannot be indexed. "
                "Tip: Convert it to PNG or JPEG — GAIA reads the text in those images.",
            ),
            "video": (
                VIDEO_EXTENSIONS,
                "Video files can't go in the document library. "
                "Tip: Attach the video to a chat to transcribe it.",
            ),
            "audio": (
                AUDIO_EXTENSIONS,
                "Audio files can't go in the document library. "
                "Tip: Attach the recording to a chat to transcribe it.",
            ),
            "archive": (
                {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz"},
                "Archive files must be extracted first. "
                "Extract the archive and then index the individual files inside.",
            ),
            "executable": (
                {".exe", ".msi", ".dll", ".so", ".app", ".dmg", ".bin", ".com"},
                "Executable and binary files cannot be indexed.",
            ),
            "database": (
                {".sqlite", ".db", ".mdb", ".accdb", ".dbf"},
                "Database files are not supported for direct indexing. "
                "Tip: Export your data to CSV or JSON format, then index those files.",
            ),
            "office": (
                {".doc", ".ppt", ".xls"},
                "Legacy Microsoft Office formats (.doc, legacy PowerPoint .ppt, "
                "and legacy Excel .xls) are not supported — GAIA reads only the "
                "modern XML-based Office formats. "
                "Tip: Re-save as .docx, .pptx, or .xlsx — GAIA supports PDFs, "
                "modern Word (.docx), PowerPoint (.pptx), and Excel (.xlsx).",
            ),
        }

        hint = ""
        category = ""
        for cat, (exts, msg) in _UNSUPPORTED_CATEGORIES.items():
            if ext in exts:
                hint = msg
                category = cat
                break

        if not hint:
            hint = f"The file type '{ext}' is not supported for indexing."

        detail = (
            f"{hint} "
            f"Supported formats: PDF, DOCX, PPTX, XLSX, EPUB, TXT, MD, CSV, JSON, "
            f"HTML, XML, YAML, images (PNG, JPG, WEBP, ...), and 30+ code file formats. "
            f"Want support for {category + ' files' if category else 'this file type'}? "
            f"Request it at https://github.com/amd/gaia/issues/new?title=[Feature]%20Support%20{ext}%20file%20indexing"
        )
        raise HTTPException(status_code=400, detail=detail)

    return resolved


def sanitize_static_path(base_dir: Path, user_path: str) -> Optional[Path]:
    """Sanitize a URL path for static file serving.

    Ensures the resolved path stays within the base directory.
    Returns None if the path would escape the base directory.

    Args:
        base_dir: The root directory for static files (must be resolved).
        user_path: The URL path component from the request.

    Returns:
        A safe resolved Path within base_dir, or None if invalid.
    """
    if not user_path:
        return None

    # Reject null bytes and obvious traversal patterns
    if "\x00" in user_path or ".." in user_path:
        return None

    # Build and resolve the candidate path
    resolved_base = base_dir.resolve()
    candidate = (resolved_base / user_path).resolve()

    # Verify the candidate is within the base directory
    try:
        candidate.relative_to(resolved_base)
    except ValueError:
        return None

    return candidate


def validate_file_path(filepath: Path) -> None:
    """Validate that a file path is safe to access.

    Checks:
    - Path is absolute (after resolve)
    - Path does not contain null bytes
    - File extension is in allowed set

    Raises:
        HTTPException: If the path is invalid or unsafe.
    """
    # Check for null bytes (path injection)
    if "\x00" in str(filepath):
        raise HTTPException(status_code=400, detail="Invalid file path")

    # Verify the path is absolute (resolve() makes it absolute)
    if not filepath.is_absolute():
        raise HTTPException(status_code=400, detail="Invalid file path")

    # Check file extension
    ext = filepath.suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type: {ext}",
        )


# Extra directories the operator declares as readable document roots, on top of
# the user's home. os.pathsep-separated absolute paths. Exists because a service
# account's home (e.g. a Windows CI runner's systemprofile) is not where its
# documents live; the containment check still applies, just against roots that
# were declared rather than inferred.
DOCUMENT_ROOTS_ENV = "GAIA_DOCUMENT_ROOTS"


def _ui_gaia_home() -> Path:
    """Return the GAIA home, refusing one GAIA must not own files under.

    The server deletes files under ``<GAIA_HOME>/documents`` as its own, and
    with ``GAIA_HOME=$HOME`` that is the real Documents folder on Windows and
    macOS (case-insensitive filesystems).

    Raises:
        UnsafeGaiaHomeError: ``GAIA_HOME`` is a filesystem root, the user's
            home directory, or an ancestor of it. Not an ``HTTPException``:
            ``uploads_dir()`` is called from ``create_app()``, where one would
            surface as a raw traceback rather than something a user can act on.
    """
    # Looked up on the module each call, so a relocated home is always seen.
    home = lemonade_embedded.gaia_home()
    resolved = home.resolve()
    user_home = Path.home().resolve()

    reason = unsafe_gaia_home_reason(resolved, user_home)
    if reason is None:
        return home

    problem = (
        "is the filesystem root"
        if reason == GAIA_HOME_IS_FS_ROOT
        else "is your home directory or contains it"
    )
    raise UnsafeGaiaHomeError(
        f"The Agent UI cannot start: GAIA_HOME resolves to {resolved}, which "
        f"{problem}, so GAIA would treat {resolved / 'documents'} as its own "
        f"storage and delete from it. Point GAIA_HOME at a dedicated directory "
        f"(the default is {user_home / '.gaia'}) and restart the Agent UI."
    )


def managed_documents_dir() -> Path:
    """Where the Agent UI stores documents it owns (``<GAIA_HOME>/documents``)."""
    return _ui_gaia_home() / "documents"


def document_copies_dir() -> Path:
    """Where the Agent UI keeps its copy of each document dragged into a chat.

    Outside GAIA's documents folder, which every chat may use: a chat is
    granted only the copies attached to it.
    """
    return _ui_gaia_home() / DOCUMENT_COPIES_SUBDIR


def uploads_dir() -> Path:
    """Where chat attachments are stored (``<GAIA_HOME>/chat/uploads``)."""
    return _ui_gaia_home() / "chat" / "uploads"


UPLOAD_URL_PREFIX = "/api/files/uploads/"


def harden_served_file(response: Response, path: str) -> Response:
    """Stop a user file served on the app's origin from ever running as the app.

    ``sandbox`` gives the document an opaque origin with scripts off; PDFs are
    exempt because Chromium refuses to show a sandboxed PDF, and its viewer
    never runs on the page's origin anyway.
    """
    response.headers["X-Content-Type-Options"] = "nosniff"
    if not path.lower().endswith(".pdf"):
        response.headers["Content-Security-Policy"] = "sandbox"
    return response


class UploadStaticFiles(StaticFiles):
    """Serve chat uploads so an uploaded page can never run as the app.

    Uploads include ``.html`` and ``.svg``, and the chat links them on the
    backend's own origin.
    """

    async def get_response(self, path: str, scope) -> Response:
        return harden_served_file(await super().get_response(path, scope), path)


# One upload name as the browser link carries it: the characters
# ``quote(name, safe="")`` leaves alone, or a byte escape. Mirrors
# UPLOAD_NAME in the web UI's markdown.ts.
_UPLOAD_NAME_PATTERN = r"(?:[A-Za-z0-9._~-]|%[0-9A-Fa-f]{2})+"

UPLOAD_LINK_RE = re.compile(
    r"(?P<bang>!?)\[(?P<label>[^\]\n]*)\]\("
    + re.escape(UPLOAD_URL_PREFIX)
    + rf"(?P<name>{_UPLOAD_NAME_PATTERN})\)"
)


def _upload_path(encoded_name: str, root: Path) -> Optional[str]:
    """The file an encoded upload link names, or None if it names no plain file.

    Decoding happens before validation, so an escape cannot smuggle a path
    separator, a traversal step or a control character past the checks.
    """
    try:
        name = unquote(encoded_name, errors="strict")
    except UnicodeDecodeError:
        return None
    if (
        not name
        or name.startswith(".")
        or name != name.strip(" .")
        or any(c in "/\\:" or ord(c) < 32 or ord(c) == 127 for c in name)
    ):
        return None
    path = root / name
    if path.is_symlink() or not path.is_file():
        return None
    if path.resolve().parent != root:
        return None
    return str(path)


def resolve_upload_links(message: str) -> str:
    """Point a message's attachment links at the files on disk, for the agent.

    The composer appends ``[name](/api/files/uploads/<file>)`` links, which only
    the browser can follow. The name is percent-encoded, so spaces and non-Latin
    text survive the Markdown link. The agent reads files by path, so each link
    to a file that exists directly inside ``uploads_dir()`` gets its absolute
    path as the target. Anything else (traversal, a missing file) is left as is.
    """
    if UPLOAD_URL_PREFIX not in message:
        return message
    root = uploads_dir().resolve()

    def _sub(match: "re.Match[str]") -> str:
        path = _upload_path(match.group("name"), root)
        if path is None:
            logger.warning(
                "Upload link %r names no plain file in %s; left as is",
                match.group("name"),
                root,
            )
            return match.group(0)
        return f"{match.group('bang')}[{match.group('label')}]({path})"

    return UPLOAD_LINK_RE.sub(_sub, message)


def attached_upload_paths(message: str) -> List[str]:
    """The upload copies *message* links to, after :func:`resolve_upload_links`.

    These are GAIA's own copies of files the user just picked, so the turn may
    read them without asking. Only a regular file directly inside
    ``uploads_dir()``, linked the way ``resolve_upload_links`` writes it,
    counts, never a symlink, a subfolder, or a path that escapes the folder.
    Stored names can contain spaces and parentheses, so the message is matched
    against the folder's own entries instead of a path-shaped regex.
    """
    root = uploads_dir().resolve()
    if not root.is_dir() or "](" not in message:
        return []
    try:
        children = list(root.iterdir())
    except OSError:
        return []
    found = set()
    for child in children:
        path = str(child)
        if path not in message or f"]({path})" not in message:
            continue
        try:
            if child.is_symlink() or not child.is_file():
                continue
        except OSError:
            continue
        found.add(path)
    return sorted(found)


def document_roots() -> List[Path]:
    """Return the directories documents may be read from.

    Always includes the user's home directory, plus GAIA's own documents
    folder, its document copies and chat uploads when ``GAIA_HOME`` moves
    them outside every other root.
    Each entry of ``GAIA_DOCUMENT_ROOTS`` adds another root; a relative or
    non-existent entry is a server misconfiguration and raises HTTP 500 rather than being
    skipped, so a typo can never silently narrow access back to home.

    A root whose own path runs through a symlink (``/var`` on macOS) is
    returned in both forms, so callers can containment-check a lexical path
    and a realpath against the same list.
    """
    declared = [Path.home()]
    for entry in os.environ.get(DOCUMENT_ROOTS_ENV, "").split(os.pathsep):
        entry = entry.strip()
        if not entry:
            continue
        candidate = Path(entry)
        if not candidate.is_absolute():
            raise HTTPException(
                status_code=500,
                detail=(
                    f"{DOCUMENT_ROOTS_ENV} entry '{entry}' is not an absolute path. "
                    f"Set {DOCUMENT_ROOTS_ENV} to existing absolute directories "
                    f"separated by '{os.pathsep}', or unset it to allow only the "
                    f"home directory."
                ),
            )
        if not candidate.is_dir():
            raise HTTPException(
                status_code=500,
                detail=(
                    f"{DOCUMENT_ROOTS_ENV} entry '{entry}' is not an existing "
                    f"directory. Point it at a directory that exists on this "
                    f"machine, or unset it to allow only the home directory."
                ),
            )
        declared.append(candidate)

    for owned in (managed_documents_dir(), document_copies_dir(), uploads_dir()):
        owned = owned.resolve()
        if not any(owned.is_relative_to(root.resolve()) for root in declared):
            declared.append(owned)

    roots: List[Path] = []
    for candidate in declared:
        for form in (Path(os.path.abspath(str(candidate))), candidate.resolve()):
            if form not in roots:
                roots.append(form)
    return roots


def _describe_roots(roots: Sequence[Path]) -> str:
    """Render allowed roots for an error message, one entry per directory.

    ``document_roots`` carries each root in both lexical and realpath form so
    the two containment steps can share one list; rendering that verbatim
    would show ``/tmp/x, /private/tmp/x`` as two separate grants.
    """
    by_real = {}
    for root in roots:
        by_real.setdefault(os.path.realpath(str(root)), str(root))
    return ", ".join(by_real.values())


def is_within_document_roots(path: Path) -> bool:
    """Return whether *path* is browseable under the configured document roots.

    The lexical check runs first, so a path outside every root (a UNC share,
    say) is rejected without touching the filesystem.
    """
    roots = document_roots()
    try:
        lexical = Path(os.path.abspath(str(path)))
        if not any(lexical.is_relative_to(root) for root in roots):
            return False
        resolved = path.resolve()
    except (OSError, ValueError):
        return False
    return any(resolved.is_relative_to(root) for root in roots)


def ensure_within_home(resolved: Path) -> None:
    """Raise HTTP 403 if *resolved* is not inside an allowed document root.

    This helper is used by file-browsing, preview, and search endpoints to
    prevent access to arbitrary filesystem locations. The allowed roots are
    the user's home plus anything declared in ``GAIA_DOCUMENT_ROOTS``.
    """
    roots = document_roots()
    if not any(resolved.is_relative_to(root) for root in roots):
        raise HTTPException(
            status_code=403,
            detail=f"Access restricted to files under: {_describe_roots(roots)}",
        )


def ensure_document_path_allowed(raw: Path) -> str:
    """Raise HTTP 403 unless *raw* lies inside a document root; return its realpath.

    The one containment check for paths a user types into the Document library,
    shared by the file and folder routes so a path one accepts the other does too.

    1. Lexical: ``os.path.abspath`` (no symlink following) must be under a root.
       This runs before any filesystem access, so a path outside the roots gets
       the same 403 whether or not it exists — a 404 there would let a client
       probe which files exist outside them.
    2. Physical: the realpath must be under a root too, which stops an
       intermediate symlinked directory inside a root from pointing outside.
    """
    roots = document_roots()
    # Worded so it holds whether or not the path exists: see step 1.
    denied = (
        f"GAIA can only read documents under "
        f"{_describe_roots(roots)}, and {raw} is outside them. Check the path "
        f"is right. If it is, move or copy it under one of those folders."
    )
    abs_raw = Path(os.path.abspath(str(raw)))
    if not any(abs_raw.is_relative_to(root) for root in roots):
        raise HTTPException(status_code=403, detail=denied)
    real = os.path.realpath(str(raw))
    if not any(Path(real).is_relative_to(root) for root in roots):
        raise HTTPException(status_code=403, detail=denied)
    return real


# ── Filesystem Helpers ─────────────────────────────────────────────────────────


def format_size(size_bytes: int) -> str:
    """Format bytes as human-readable string."""
    if size_bytes <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    size = float(size_bytes)
    while size >= 1024 and i < len(units) - 1:
        size /= 1024
        i += 1
    return f"{size:.1f} {units[i]}"


def compute_file_hash(filepath: Path) -> str:
    """Compute SHA-256 hash of file contents."""
    return sha256_file(filepath)


def compute_file_hash_from_fd(fd: int) -> str:
    """Compute SHA-256 hash of a file from an open file descriptor.

    The fd is read from its current position; callers should seek(0) first
    if they need the full file hash.
    """
    sha256 = hashlib.sha256()
    os.lseek(fd, 0, os.SEEK_SET)
    while True:
        block = os.read(fd, 8192)
        if not block:
            break
        sha256.update(block)
    return sha256.hexdigest()


@contextmanager
def safe_open_document(
    path: str,
) -> Generator[Tuple[int, os.stat_result, Path], None, None]:
    """TOCTOU-safe context manager for opening document files.

    Validates that the path:
    - Is not a symlink (400 if symlink — checked before resolving)
    - Is within an allowed document root (the user home plus anything declared
      in ``GAIA_DOCUMENT_ROOTS``), both lexically and after resolving every
      symlinked component (403 if not)
    - Has an allowed extension (400 if not)
    - Exists (404 if not, only reachable inside a root) and is not a folder
      (400 with ``detail.status == "is_folder"``) or other non-regular file

    Yields a tuple of (fd, stat_result, resolved_path).
    The fd is a raw OS file descriptor open for reading; callers must NOT
    close it — the context manager owns its lifetime.
    """
    # 0. Reject NUL before any path operation — os.path.realpath/lstat raise
    # ValueError (not OSError) on an embedded NUL, which no caller handles.
    if "\x00" in path:
        raise HTTPException(status_code=400, detail="Invalid file path")

    raw = Path(os.path.expanduser(path))
    # 1-2. Containment before lstat, so nothing outside the roots is probed.
    real = ensure_document_path_allowed(raw)

    # 3. Reject symlinks before resolving — lstat doesn't follow symlinks
    try:
        lst = os.lstat(str(raw))
        if stat.S_ISLNK(lst.st_mode):
            raise HTTPException(
                status_code=400,
                detail="Symbolic link documents are not allowed for security reasons",
            )
    except FileNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=f"File not found: there is no file at {raw}. Check the path "
            "for typos.",
        )
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"Cannot stat file: {exc}")

    # 3b. A folder gets its own answer so the caller can offer folder indexing.
    if stat.S_ISDIR(lst.st_mode):
        raise HTTPException(
            status_code=400,
            detail={
                "status": "is_folder",
                "message": f"{raw} is a folder, not a file. Index it as a folder "
                "to add the documents inside it.",
            },
        )

    # 4. Open exactly the path we containment-checked (fully resolved)
    resolved = Path(real)

    # 5. Extension must be allowed
    if resolved.suffix.lower() not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400, detail=unsupported_type_message(resolved.name)
        )

    # 6. Open safely — use O_NOFOLLOW on POSIX to reject symlinks at kernel level
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW  # POSIX only; raises OSError(ELOOP) on symlinks
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY  # Ensure binary mode on Windows

    try:
        fd = os.open(str(resolved), flags)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"File not found: {resolved}")
    except OSError as exc:
        import errno

        if exc.errno in (getattr(errno, "ELOOP", None), getattr(errno, "EMLINK", None)):
            raise HTTPException(
                status_code=400,
                detail="Symlink documents are not allowed for security reasons",
            )
        raise HTTPException(status_code=400, detail=f"Cannot open file: {exc}")

    try:
        st = os.fstat(fd)
        # 7. Must be a regular file (not dir, device, etc.)
        if not stat.S_ISREG(st.st_mode):
            raise HTTPException(
                status_code=400,
                detail="Path is not a regular file",
            )
        yield fd, st, resolved
    finally:
        os.close(fd)


def build_quick_links() -> list:
    """Build a list of common quick-access filesystem locations.

    Returns platform-appropriate links to Desktop, Documents, Downloads,
    and the user home directory.
    """
    home = Path.home()
    links = [
        QuickLink(name="Home", path=str(home), icon="home"),
    ]

    candidates = [
        ("Desktop", home / "Desktop", "desktop"),
        ("Documents", documents_dir(home), "documents"),
        ("Downloads", home / "Downloads", "download"),
    ]

    for name, candidate_path, icon in candidates:
        # Roots first: is_dir() on a UNC path outside them can hang on SMB.
        if is_within_document_roots(candidate_path) and candidate_path.is_dir():
            links.append(QuickLink(name=name, path=str(candidate_path), icon=icon))

    return links


def list_windows_drives() -> list:
    """List available Windows drive letters as FileEntry items.

    Iterates A-Z and returns an entry for each drive letter whose
    root directory exists on the system.
    """
    entries = []
    for letter in string.ascii_uppercase:
        drive = f"{letter}:\\"
        if Path(drive).exists():
            entries.append(
                FileEntry(
                    name=f"{letter}:",
                    path=drive,
                    type="folder",
                    size=0,
                    extension=None,
                    modified=None,
                )
            )
    return entries
