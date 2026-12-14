# Copyright(C) 2024-2025 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""File browsing, search, preview, and open endpoints for GAIA Agent UI.

Provides filesystem access for the document picker UI:
- Browse directories with allowed-extension filtering
- Search files across user directories
- Preview text file contents
- Open files/folders in the system file explorer
"""

import asyncio
import concurrent.futures
import datetime
import logging
import platform
import shutil
import threading
from pathlib import Path
from typing import List, Literal, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse
from starlette.requests import ClientDisconnect

from gaia.audio.media import MEDIA_EXTENSIONS, prune_older_than
from gaia.env import child_env
from gaia.security import AllowedPathsEnvError, read_block, secret_read_refusal
from gaia.upload_names import (
    place_copy,
    reserve_copy_path,
    upload_copy_stem,
    upload_url_name,
)
from gaia.utils.text_decoding import file_encoding
from gaia.utils.user_folders import documents_dir

from .. import generated_media, session_environment
from ..database import ChatDatabase
from ..dependencies import get_db
from ..models import (
    BrowseResponse,
    FileEntry,
    FilePreviewResponse,
    FileSearchResponse,
    FileSearchResult,
    FileStatusEntry,
    FileStatusRequest,
    FileStatusResponse,
    FileUploadResponse,
    FolderRefusal,
    OpenFileRequest,
    QuickLink,
    WireModel,
)
from ..security import on_device_listener, refuse_on_device_listener
from ..turn_summary import is_openable
from ..utils import (
    ALLOWED_EXTENSIONS,
    TEXT_EXTENSIONS,
    build_quick_links,
    ensure_within_home,
    format_size,
    harden_served_file,
    is_within_document_roots,
    list_windows_drives,
    uploads_dir,
)

logger = logging.getLogger(__name__)

# `detail.status` of a 403 the operating system caused, as opposed to GAIA's home-folder limit.
OS_DENIED = "os_denied"

# Maximum upload file size: 20 MB
MAX_UPLOAD_SIZE = 20 * 1024 * 1024

# A recording is streamed to disk rather than read, so only the disk limits it.
MAX_MEDIA_UPLOAD_SIZE = 64 * 1024 * 1024 * 1024
_MEDIA_NAME_CHARS = 60

# The transcript is what lasts. This copy of the user's recording does not.
MEDIA_RETENTION_DAYS = 14

# Image extensions recognized for the is_image flag
PREVIEWABLE_IMAGE_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".svg",
}

# All extensions allowed for upload (document types + image types)
UPLOAD_ALLOWED_EXTENSIONS = ALLOWED_EXTENSIONS | PREVIEWABLE_IMAGE_EXTENSIONS

# File search bounds: a search must never walk an entire home directory.
SEARCH_MAX_ENTRIES = 20_000
SEARCH_TIME_BUDGET_SEC = 10.0
# Extra wait for a walk stuck inside one blocking read (e.g. a cloud mount).
SEARCH_STALL_GRACE_SEC = 1.0
# Setup allowance on top of the outer cap: resolving the user's document
# folders happens before the scan budget starts, and must not trip the cap
# on a loaded machine (#6974).
SEARCH_SETUP_ALLOWANCE_SEC = 1.0

# Most lines one preview shows a paired device.
DEVICE_PREVIEW_MAX_LINES = 50

_ON_A_DEVICE = (
    "On a paired device, GAIA shows files only from the folders a chat was given."
)

router = APIRouter(tags=["files"])


def _device_read_roots(request: Request, session_id: Optional[str]):
    """What a paired device may read: one chat's folders.

    ``None`` off the device listener, where the home folder rule applies. A
    paired device names the chat, and gets only what that chat may touch.
    """
    if not on_device_listener(request):
        return None
    if not session_id:
        raise HTTPException(
            status_code=403,
            detail=f"{_ON_A_DEVICE} Name the chat with session_id.",
        )
    db = request.app.state.db
    session = db.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    try:
        described = session_environment.describe(db, session)
    except AllowedPathsEnvError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return [entry["path"] for entry in described["folders"]]


def _refuse_device_secret(resolved: Path) -> None:
    """403 when *resolved* holds credentials; only for a paired device."""
    if secret_read_refusal(resolved):
        raise HTTPException(
            status_code=403,
            detail="GAIA doesn't show this on a paired device: it holds "
            "credentials or keys.",
        )


def _within_roots(resolved: Path, roots) -> bool:
    return any(session_environment.within(str(resolved), root) for root in roots)


def _refuse_device_read(resolved: Path, roots) -> None:
    """403 unless a paired device may read *resolved*.

    Runs before anything touches the file, so a refusal says nothing about
    whether it exists.
    """
    if roots is None:
        return
    _refuse_device_secret(resolved)
    if not _within_roots(resolved, roots):
        raise HTTPException(
            status_code=403,
            detail=f"{_ON_A_DEVICE} {resolved.name or resolved} isn't in this "
            "chat's folders.",
        )


class OpenFileResponse(WireModel):
    """The resolved path that was opened."""

    status: Literal["ok"]
    path: str


def _refuse_secret(resolved: Path) -> None:
    """403 when *resolved* holds credentials or keys, before it is opened."""
    blocked, _ = read_block(str(resolved))
    if blocked:
        raise HTTPException(
            status_code=403,
            detail="This file holds credentials, so GAIA won't preview it.",
        )


# ── Upload ───────────────────────────────────────────────────────────────────


@router.post("/api/files/upload-media", response_model=FileUploadResponse)
async def upload_media(request: Request, name: str = Query(..., min_length=1)):
    """Save a recording to the uploads folder, streamed straight to disk.

    The request body is the file itself. A multipart upload would be spooled to
    the system temp folder first, which doubles the disk it needs and holds it
    past every check here.

    Args:
        request: The upload; its body is the raw file.
        name: The file's own name, for its extension and a recognizable copy.
    """
    ext = Path(name).suffix.lower()
    if ext not in MEDIA_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"File type '{ext}' is not an audio or video format GAIA transcribes.",
        )

    upload_root = uploads_dir()
    upload_root.mkdir(parents=True, exist_ok=True)
    prune_older_than(upload_root, MEDIA_RETENTION_DAYS, MEDIA_EXTENSIONS)

    limit_gb = MAX_MEDIA_UPLOAD_SIZE // (1024**3)
    declared = int(request.headers.get("content-length") or 0)
    if declared > MAX_MEDIA_UPLOAD_SIZE:
        raise HTTPException(
            status_code=413, detail=f"This recording is over the {limit_gb} GB limit."
        )
    if declared > shutil.disk_usage(upload_root).free:
        raise HTTPException(
            status_code=507,
            detail=f"There is not enough free space on the drive holding "
            f"{upload_root} for this recording.",
        )

    stem = upload_copy_stem(name)[:_MEDIA_NAME_CHARS].rstrip(" ._-") or "attachment"
    dest_path: Optional[Path] = None
    file_size = 0
    try:
        dest_path = reserve_copy_path(upload_root, stem, ext)
        with dest_path.open("wb") as out:
            async for chunk in request.stream():
                file_size += len(chunk)
                if file_size > MAX_MEDIA_UPLOAD_SIZE:
                    raise HTTPException(
                        status_code=413,
                        detail=f"This recording is over the {limit_gb} GB limit.",
                    )
                await asyncio.to_thread(out.write, chunk)
    except HTTPException:
        dest_path.unlink(missing_ok=True)
        raise
    except ClientDisconnect as e:
        dest_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="The upload was cancelled.") from e
    except OSError as e:
        if dest_path is not None:
            dest_path.unlink(missing_ok=True)
        logger.error("Could not save recording %s: %s", name, e)
        raise HTTPException(
            status_code=507,
            detail=f"Could not save this recording: {e}. Check that the drive "
            f"holding {upload_root} has room for it.",
        ) from e
    unique_name = dest_path.name

    if file_size == 0:
        dest_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=400,
            detail={"status": "empty_file", "message": "Uploaded file is empty"},
        )

    logger.info("Recording uploaded: %s (%d bytes)", unique_name, file_size)
    return FileUploadResponse(
        filename=unique_name,
        original_name=name,
        url=f"/api/files/uploads/{upload_url_name(unique_name)}",
        size=file_size,
        content_type="application/octet-stream",
        is_image=False,
    )


@router.post("/api/files/upload", response_model=FileUploadResponse)
async def upload_file(file: UploadFile = File(...)):
    """Upload a file to the server.

    Accepts multipart form data with a ``file`` field.  The file is saved
    to ``<GAIA_HOME>/chat/uploads/`` under ``<name><ext>``, so answers cite
    the file as the user knows it; ``<id>_<name><ext>`` is used only when that
    name holds other content.

    Constraints:
    - Maximum file size: 20 MB
    - Allowed types: common images (png, jpg, jpeg, gif, webp, bmp, svg)
      and the document types listed in ALLOWED_EXTENSIONS (pdf, pptx, docx,
      txt, md, csv, json, xlsx, html, xml, yaml, and code files). Legacy Office
      formats (.doc/.ppt/.xls) are NOT allowed — GAIA reads only the modern
      XML-based Office formats. Recordings use ``/api/files/upload-media``.

    Returns:
        FileUploadResponse with the saved filename, URL, size, and metadata.
    """
    # Validate that a file was provided
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file provided")

    # Validate extension
    original_name = file.filename
    ext = Path(original_name).suffix.lower()
    if ext not in UPLOAD_ALLOWED_EXTENSIONS:
        if not ext:
            message = (
                "This file has no extension, so GAIA can't tell what it is. "
                "Add one, such as .txt, and try again."
            )
        else:
            message = (
                f"File type '{ext}' is not allowed. "
                f"Supported types: images (png, jpg, jpeg, gif, webp, bmp, svg) "
                f"and documents (pdf, pptx, docx, txt, md, csv, json, xlsx, html, code files, etc.). "
                f"Legacy Office formats (.doc, .ppt, .xls) are not supported — "
                f"re-save as .docx, .pptx, or .xlsx."
            )
        raise HTTPException(
            status_code=400,
            detail={
                "status": "unsupported_type" if ext else "no_extension",
                "message": message,
                "extension": ext,
            },
        )

    # Read file content and validate size
    content = await file.read()
    file_size = len(content)

    if file_size == 0:
        raise HTTPException(
            status_code=400,
            detail={"status": "empty_file", "message": "Uploaded file is empty"},
        )

    if file_size > MAX_UPLOAD_SIZE:
        size_mb = f"{file_size / (1024 * 1024):.1f}"
        max_mb = f"{MAX_UPLOAD_SIZE / (1024 * 1024):.0f}"
        raise HTTPException(
            status_code=413,
            detail={
                "status": "too_large",
                "message": f"File too large ({size_mb} MB). Maximum allowed size is {max_mb} MB.",
                "size_mb": size_mb,
                "max_mb": max_mb,
            },
        )

    # Ensure uploads directory exists
    upload_root = uploads_dir()
    upload_root.mkdir(parents=True, exist_ok=True)

    # The copy keeps the sanitized original name; an id is added only if it is taken.
    try:
        dest_path = place_copy(
            upload_root, upload_copy_stem(original_name), ext, content
        )
    except OSError as e:
        logger.error("Failed to save uploaded file %s: %s", original_name, e)
        raise HTTPException(status_code=500, detail="Failed to save uploaded file")
    unique_name = dest_path.name

    # Determine content type
    content_type = file.content_type or "application/octet-stream"
    is_image = ext in PREVIEWABLE_IMAGE_EXTENSIONS

    logger.info(
        "File uploaded: %s -> %s (%d bytes, type=%s, image=%s)",
        original_name,
        unique_name,
        file_size,
        content_type,
        is_image,
    )

    return FileUploadResponse(
        filename=unique_name,
        original_name=original_name,
        url=f"/api/files/uploads/{upload_url_name(unique_name)}",
        size=file_size,
        content_type=content_type,
        is_image=is_image,
    )


# ── Browse ───────────────────────────────────────────────────────────────────


@router.get("/api/files/browse", response_model=BrowseResponse)
async def browse_files(
    request: Request, path: Optional[str] = None, session_id: Optional[str] = None
):
    """Browse files and folders for the document picker.

    Lists folders (always shown) and files whose extension is in
    ALLOWED_EXTENSIONS.  Results are sorted folders-first, then
    alphabetically by name.

    Args:
        path: Directory to browse. Defaults to user home directory.
              On Windows, pass "/" to list drive letters.
        session_id: The chat whose folders a paired device browses; required
              for one. With no path it starts in the chat's first folder.
    """
    roots = _device_read_roots(request, session_id)
    if roots is not None and not path:
        path = next((root for root in roots if Path(root).is_dir()), None)
        if path is None:
            raise HTTPException(
                status_code=403,
                detail=f"{_ON_A_DEVICE} This chat has no folders yet; add one "
                "in its session panel.",
            )
    quick_links = (
        build_quick_links()
        if roots is None
        else [
            QuickLink(name=Path(root).name or root, path=root)
            for root in roots
            if Path(root).is_dir()
        ]
    )

    # On Windows, "/" lists drive letters; no path opens home like everywhere else.
    if roots is None and platform.system() == "Windows" and path in ("/", "\\"):
        entries = list_windows_drives()
        return BrowseResponse(
            current_path="/",
            parent_path=None,
            entries=entries,
            quick_links=quick_links,
        )

    # Default to home directory when no path is given
    if not path:
        path = str(Path.home())

    # Security: reject null bytes
    if "\x00" in path:
        raise HTTPException(
            status_code=400,
            detail={"status": "invalid_path", "message": "Invalid path"},
        )

    raw_path = Path(path)

    resolved = raw_path.resolve(strict=False)

    # Security: restrict browsing to user's home directory FIRST, before
    # ANY filesystem operations (is_symlink/is_dir can throw PermissionError
    # on protected OS paths).
    ensure_within_home(resolved)
    _refuse_device_read(resolved, roots)

    # Check symlink after home restriction
    try:
        if raw_path.is_symlink():
            raise HTTPException(
                status_code=400,
                detail={
                    "status": "symlink_not_supported",
                    "message": "Symbolic links are not supported",
                },
            )
    except PermissionError:
        raise HTTPException(
            status_code=403,
            detail={"status": OS_DENIED, "message": "Access denied"},
        )

    if not resolved.is_dir():
        raise HTTPException(
            status_code=404,
            detail={"status": "directory_not_found", "message": "Directory not found"},
        )

    # Determine parent path (clamped to home directory)
    home = Path.home()
    parent_path: Optional[str] = None
    if roots is not None:
        parent = resolved.parent
        if parent != resolved and any(
            session_environment.within(str(parent), root) for root in roots
        ):
            parent_path = str(parent)
    elif resolved == home:
        # At home directory -- no parent to navigate to
        parent_path = None
    elif resolved.parent != resolved:
        # Check if parent is still within home; if not, clamp to home
        try:
            resolved.parent.relative_to(home)
            parent_path = str(resolved.parent)
        except ValueError:
            parent_path = str(home)
    elif platform.system() == "Windows":
        # At a drive root (e.g. C:\) -- go back to drive listing
        parent_path = "/"

    entries: List[FileEntry] = []
    try:
        for item in resolved.iterdir():
            # Skip symlinks for security
            if item.is_symlink():
                continue
            if roots is not None and secret_read_refusal(item):
                continue

            try:
                stat = item.stat()
            except (OSError, PermissionError):
                continue

            if item.is_dir():
                entries.append(
                    FileEntry(
                        name=item.name,
                        path=str(item),
                        type="folder",
                        size=0,
                        extension=None,
                        modified=datetime.datetime.fromtimestamp(
                            stat.st_mtime
                        ).isoformat(),
                    )
                )
            elif item.is_file():
                ext = item.suffix.lower()
                if ext in ALLOWED_EXTENSIONS:
                    entries.append(
                        FileEntry(
                            name=item.name,
                            path=str(item),
                            type="file",
                            size=stat.st_size,
                            extension=ext,
                            modified=datetime.datetime.fromtimestamp(
                                stat.st_mtime
                            ).isoformat(),
                        )
                    )
    except PermissionError:
        raise HTTPException(
            status_code=403,
            detail={
                "status": OS_DENIED,
                "message": "Permission denied for this directory",
            },
        )

    # Sort: folders first, then files, alphabetically within each group
    entries.sort(key=lambda e: (e.type != "folder", e.name.lower()))

    try:
        session_environment.check_folder(str(resolved))
        folder_refusal = None
        folder_refusal_detail = None
    except session_environment.EnvironmentChangeError as e:
        folder_refusal = str(e)
        folder_refusal_detail = (
            FolderRefusal(
                code=e.code,
                target=e.target,
                protected_path=e.protected_path,
            )
            if e.code and e.target
            else None
        )

    return BrowseResponse(
        current_path=str(resolved),
        parent_path=parent_path,
        entries=entries,
        quick_links=quick_links,
        folder_refusal=folder_refusal,
        folder_refusal_detail=folder_refusal_detail,
    )


# ── Open File/Folder ─────────────────────────────────────────────────────────


@router.post(
    "/api/files/open",
    dependencies=[Depends(refuse_on_device_listener)],
    response_model=OpenFileResponse,
    response_model_exclude_unset=True,
)
async def open_file_or_folder(
    request: OpenFileRequest, db: ChatDatabase = Depends(get_db)
):
    """Open a file or its containing folder in the system file explorer.

    Args:
        request.path: Absolute path to the file or folder.
        request.reveal: If true, reveal the file in its parent folder
                       (default: true for files, ignored for folders).
        request.launch: If true, open the file itself in its default app.
                       Refused for anything but documents, data and images.
        request.session_id: The chat asking; paths inside the folders it was
                       granted open even when they sit outside the home folder.
    """
    import subprocess

    file_path = request.path
    if not file_path or "\x00" in file_path:
        raise HTTPException(status_code=400, detail="Invalid path")

    raw_path = Path(file_path)
    reveal = request.reveal

    try:
        resolved = raw_path.resolve(strict=False)
    except (ValueError, OSError) as e:  # too long for the OS
        raise HTTPException(
            status_code=400,
            detail=f"Invalid path: {session_environment.path_error_reason(e)}",
        ) from e

    # Security: restrict to user's home directory FIRST, before ANY
    # filesystem operations (is_symlink/exists can throw PermissionError
    # on protected OS paths).
    home = Path.home()
    try:
        resolved.relative_to(home)
    except ValueError:
        if not await _within_chat_scope(db, request.session_id, resolved):
            raise HTTPException(
                status_code=403,
                detail="Access restricted to files under user home directory",
            )

    # Check symlink after home restriction
    try:
        if raw_path.is_symlink():
            raise HTTPException(
                status_code=400, detail="Symbolic links are not supported"
            )
        exists = resolved.exists()
    except PermissionError:
        raise HTTPException(status_code=403, detail="Access denied")
    except OSError as e:  # POSIX resolve() lets a too-long path through
        raise HTTPException(
            status_code=400,
            detail=f"Invalid path: {session_environment.path_error_reason(e)}",
        ) from e

    if not exists:
        raise HTTPException(status_code=404, detail="Path not found")

    if request.launch:
        return _launch_file(resolved)

    try:
        if platform.system() == "Windows":
            if resolved.is_file() and reveal:
                # Reveal file in Explorer (selects it)
                subprocess.Popen(["explorer", "/select,", str(resolved)])
            else:
                # Open folder directly
                target = resolved if resolved.is_dir() else resolved.parent
                subprocess.Popen(["explorer", str(target)])
        elif platform.system() == "Darwin":
            if resolved.is_file() and reveal:
                subprocess.Popen(["open", "-R", str(resolved)])
            else:
                target = resolved if resolved.is_dir() else resolved.parent
                # `open` launches a bundle (an .app is a folder), so show it instead.
                flag = ["-R"] if _may_be_macos_bundle(target) else []
                subprocess.Popen(["open", *flag, str(target)])
        else:
            target = resolved if resolved.is_dir() else resolved.parent
            subprocess.Popen(["xdg-open", str(target)], env=child_env())

        return {"status": "ok", "path": str(resolved)}
    except Exception as e:
        logger.error("Failed to open file/folder %s: %s", resolved, e)
        raise HTTPException(
            status_code=500,
            detail="Failed to open file or folder. Check server logs for details.",
        )


#: Bundle extensions macOS runs or loads code from when one is opened.
_MACOS_CODE_BUNDLES = frozenset(
    {
        ".app",
        ".action",
        ".appex",
        ".bundle",
        ".component",
        ".framework",
        ".kext",
        ".mdimporter",
        ".osax",
        ".plugin",
        ".prefpane",
        ".qlgenerator",
        ".saver",
        ".scptd",
        ".service",
        ".vst",
        ".vst3",
        ".wdgt",
        ".workflow",
        ".xpc",
    }
)


def _may_be_macos_bundle(folder: Path) -> bool:
    """Whether ``open`` could launch *folder* rather than show it in Finder.

    A bundle is known by its extension or by the ``Contents`` / ``Info.plist``
    every app carries; any one of them is enough to only reveal it.
    """
    if folder.suffix.lower() in _MACOS_CODE_BUNDLES:
        return True
    return (folder / "Contents").exists() or (folder / "Info.plist").exists()


async def _within_chat_scope(
    db: ChatDatabase, session_id: Optional[str], resolved: Path
) -> bool:
    """Whether *resolved* sits inside a folder or file this chat was granted.

    ``resolved`` has already followed symlinks, so a link out of a granted
    folder lands outside it and is refused.
    """
    if not session_id:
        return False
    session = db.get_session(session_id)
    if session is None:
        return False
    try:
        scope = await asyncio.to_thread(session_environment.describe, db, session)
    except AllowedPathsEnvError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    try:
        return any(
            session_environment.within(str(resolved), entry["path"])
            for entry in scope["folders"]
        )
    except (OSError, ValueError):
        return False


def _launch_file(resolved: Path) -> dict:
    """Open *resolved* in its default app, if that cannot run code."""
    import os
    import subprocess

    if not resolved.is_file():
        raise HTTPException(status_code=400, detail="Only a file can be opened")
    if not is_openable(str(resolved)):
        raise HTTPException(
            status_code=400,
            detail=(
                f"GAIA does not open {resolved.suffix or 'extensionless'} files "
                "directly, because the default app could run them. Use Show in "
                "folder instead."
            ),
        )
    try:
        if platform.system() == "Windows":
            os.startfile(str(resolved))  # pylint: disable=no-member
        elif platform.system() == "Darwin":
            subprocess.Popen(["open", str(resolved)])
        else:
            subprocess.Popen(["xdg-open", str(resolved)], env=child_env())
    except OSError as e:
        logger.error("Failed to open file %s: %s", resolved, e)
        raise HTTPException(
            status_code=500,
            detail=f"Could not open {resolved.name}: {e}. Try Show in folder.",
        ) from e
    return {"status": "ok", "path": str(resolved)}


@router.post("/api/files/status", response_model=FileStatusResponse)
async def file_status(request: FileStatusRequest):
    """Whether each path still exists, and its modification time.

    The side rail calls this to show files deleted or changed since the turn
    that wrote them. Paths outside the home folder are reported unchecked.
    """
    home = Path.home()
    entries = []
    for raw in request.paths:
        if not raw or "\x00" in raw:
            raise HTTPException(status_code=400, detail="Invalid path")
        resolved = Path(raw).resolve(strict=False)
        try:
            resolved.relative_to(home)
        except ValueError:
            entries.append(FileStatusEntry(path=raw))
            continue
        try:
            stat = resolved.stat()
        except FileNotFoundError:
            entries.append(FileStatusEntry(path=raw, exists=False))
            continue
        except OSError as e:
            raise HTTPException(
                status_code=500, detail=f"Could not check {resolved.name}: {e}"
            ) from e
        entries.append(
            FileStatusEntry(path=raw, exists=resolved.is_file(), mtime=stat.st_mtime)
        )
    return FileStatusResponse(files=entries)


# ── File Search ──────────────────────────────────────────────────────────────


@router.get("/api/files/search", response_model=FileSearchResponse)
async def search_files(
    request: Request,
    query: str,
    file_types: Optional[str] = None,
    max_results: int = 20,
    folder: Optional[str] = None,
    session_id: Optional[str] = None,
):
    """Search for files across the filesystem by name pattern.

    Searches common user directories (Documents, Downloads, Desktop)
    then expands to deeper search if needed. Results sorted by
    modification date (most recent first).

    The walk stops once ``max_results`` matches are found, after
    ``SEARCH_MAX_ENTRIES`` directory entries, or after
    ``SEARCH_TIME_BUDGET_SEC`` seconds. ``truncated`` is true when one of
    the last two bounds cut the walk short, so more matches may exist.

    Args:
        query: File name pattern to search for (partial matches supported).
        file_types: Comma-separated extensions to filter (e.g., 'csv,xlsx').
        max_results: Maximum results to return (1-100, default 20).
        folder: Search this folder only.
        session_id: The chat a paired device searches; only its folders are
            walked, and files holding secrets never come back.
    """
    import time as _time

    if not query or not query.strip():
        raise HTTPException(status_code=400, detail="Search query is required")

    # Security: reject null bytes
    if "\x00" in query or (folder and "\x00" in folder):
        raise HTTPException(status_code=400, detail="Invalid search query")

    roots = _device_read_roots(request, session_id)
    only: Optional[Path] = None
    if folder:
        only = Path(folder).resolve(strict=False)
        ensure_within_home(only)
        _refuse_device_read(only, roots)

    query_lower = query.strip().lower()
    max_results = min(max(max_results, 1), 100)

    # Build extension filter
    extensions = None
    if file_types:
        extensions = {
            f".{ext.strip().lower()}" for ext in file_types.split(",") if ext.strip()
        }

    matching_files: list = []
    searched_locations: list = []

    def _do_search() -> bool:
        """Blocking filesystem scan -- runs in a thread. Returns ``truncated``."""
        seen_paths: set = set()
        start_time = _time.monotonic()
        visited = 0
        truncated = False

        def _out_of_budget() -> bool:
            nonlocal truncated
            if visited >= SEARCH_MAX_ENTRIES or _time.monotonic() >= deadline:
                truncated = True
            return truncated

        def _matches(file_path: Path) -> bool:
            name_match = query_lower in file_path.name.lower()
            if not name_match:
                return False
            if extensions:
                return file_path.suffix.lower() in extensions
            return True

        def _scan(
            directory: Path, max_depth: int = 5, depth: int = 0, skip=frozenset()
        ):
            nonlocal visited
            if depth > max_depth or len(matching_files) >= max_results:
                return
            if not directory.exists() or not directory.is_dir():
                return
            if _out_of_budget():
                return

            searched_locations.append(str(directory))

            try:
                for item in directory.iterdir():
                    if len(matching_files) >= max_results or _out_of_budget():
                        return
                    visited += 1
                    if item in skip:
                        continue
                    if item.name.startswith((".", "$", "__")):
                        continue
                    if item.name in (
                        "node_modules",
                        ".git",
                        "Windows",
                        "Program Files",
                        "Program Files (x86)",
                        "ProgramData",
                        "AppData",
                    ):
                        continue
                    try:
                        if item.is_symlink():
                            continue
                        if item.is_file() and _matches(item):
                            if roots is not None and secret_read_refusal(item):
                                continue
                            resolved_str = str(item.resolve())
                            if resolved_str in seen_paths:
                                continue
                            seen_paths.add(resolved_str)
                            st = item.stat()
                            size = st.st_size
                            matching_files.append(
                                {
                                    "name": item.name,
                                    "path": str(item),
                                    "size": size,
                                    "size_display": format_size(size),
                                    "extension": item.suffix.lower(),
                                    "modified": datetime.datetime.fromtimestamp(
                                        st.st_mtime
                                    ).isoformat(),
                                    "directory": str(item.parent),
                                }
                            )
                        elif item.is_dir() and depth < max_depth:
                            _scan(item, max_depth, depth + 1, skip)
                    except (PermissionError, OSError):
                        continue
            except OSError as exc:
                logger.debug("File search skipped unreadable %s: %s", directory, exc)

        home = Path.home()
        if only is not None:
            priority_dirs = [only]
        elif roots is not None:
            priority_dirs = [Path(root) for root in roots]
        else:
            priority_dirs = [
                directory
                for directory in (
                    documents_dir(home),
                    home / "Downloads",
                    home / "Desktop",
                    home / "OneDrive",
                )
                if is_within_document_roots(directory)
            ]
        # Start the clock after location setup so it can't eat the scan budget.
        deadline = _time.monotonic() + SEARCH_TIME_BUDGET_SEC
        for loc in priority_dirs:
            if len(matching_files) >= max_results:
                break
            _scan(loc, max_depth=4)

        if only is None and roots is None and len(matching_files) < max_results:
            # Already walked deeper above; don't spend the budget twice.
            _scan(home, max_depth=3, skip=frozenset(priority_dirs))

        elapsed_sec = _time.monotonic() - start_time
        logger.info(
            "File search for '%s': %d results in %.2fs (%d locations, "
            "%d entries, truncated=%s)",
            query,
            len(matching_files),
            elapsed_sec,
            len(searched_locations),
            visited,
            truncated,
        )
        return truncated

    walk: concurrent.futures.Future = concurrent.futures.Future()

    def _run_walk() -> None:
        if not walk.set_running_or_notify_cancel():
            return
        try:
            walk.set_result(_do_search())
        except BaseException as exc:
            walk.set_exception(exc)

    # Own daemon thread, not the shared executor: a stalled walk must not
    # occupy an executor slot or block loop shutdown.
    threading.Thread(target=_run_walk, name="gaia-file-search", daemon=True).start()
    try:
        truncated = await asyncio.wait_for(
            asyncio.wrap_future(walk),
            timeout=SEARCH_SETUP_ALLOWANCE_SEC
            + SEARCH_TIME_BUDGET_SEC
            + SEARCH_STALL_GRACE_SEC,
        )
    except asyncio.TimeoutError:
        truncated = True
        logger.warning(
            "File search for '%s' stalled reading %s; returning %d partial results",
            query,
            searched_locations[-1] if searched_locations else "(no location yet)",
            len(matching_files),
        )

    results = sorted(list(matching_files), key=lambda f: f["modified"], reverse=True)
    results = results[:max_results]

    return FileSearchResponse(
        results=[FileSearchResult(**f) for f in results],
        total=len(results),
        query=query,
        searched_locations=searched_locations[:10],
        truncated=truncated,
    )


# ── File Preview ─────────────────────────────────────────────────────────────


def _looks_like_text(path: Path) -> bool:
    """True when the file starts as valid UTF-8 text, not NULs or a PDF header."""
    try:
        with open(path, "rb") as f:
            head = f.read(8192)
    except OSError:
        return False
    if b"\x00" in head or head.startswith(b"%PDF-"):
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as exc:
        # A multi-byte character cut off by the 8 KB read is not binary.
        if exc.start < len(head) - 3:
            return False
    return True


@router.get("/api/files/preview", response_model=FilePreviewResponse)
async def preview_file(
    request: Request, path: str, lines: int = 50, session_id: Optional[str] = None
):
    """Get a preview of a file's contents.

    For text files, returns the first N lines.
    For CSV/TSV, also returns column names and row count.
    For binary files, returns metadata only.

    Args:
        path: Absolute path to the file.
        lines: Number of lines to preview (default 50, max 200; at most
            ``DEVICE_PREVIEW_MAX_LINES`` on a paired device).
        session_id: The chat whose folders a paired device reads.
    """
    roots = _device_read_roots(request, session_id)
    if not path:
        raise HTTPException(status_code=400, detail="File path is required")

    if "\x00" in path:
        raise HTTPException(status_code=400, detail="Invalid file path")

    raw_path = Path(path)

    # Resolve without strict mode (doesn't require the path to exist)
    resolved = raw_path.resolve(strict=False)

    # Security: restrict previews to user's home directory FIRST, before
    # ANY filesystem operations (is_symlink/exists/is_file can all throw
    # PermissionError on protected OS paths like C:\Windows\System32\...).
    ensure_within_home(resolved)
    _refuse_device_read(resolved, roots)

    # Check symlink before other filesystem operations
    try:
        if raw_path.is_symlink():
            raise HTTPException(status_code=400, detail="Symbolic links not supported")
    except PermissionError:
        raise HTTPException(status_code=403, detail="Access denied")

    if not resolved.exists():
        raise HTTPException(status_code=404, detail="File not found")

    if not resolved.is_file():
        raise HTTPException(status_code=400, detail="Path is not a file")
    _refuse_secret(resolved)

    lines = min(max(lines, 1), 200 if roots is None else DEVICE_PREVIEW_MAX_LINES)
    stat = resolved.stat()
    ext = resolved.suffix.lower()

    result = {
        "path": str(resolved),
        "name": resolved.name,
        "size": stat.st_size,
        "size_display": format_size(stat.st_size),
        "extension": ext,
        "modified": datetime.datetime.fromtimestamp(stat.st_mtime).isoformat(),
        "is_text": False,
        "preview_lines": [],
        "total_lines": None,
        "columns": None,
        "row_count": None,
        "encoding": None,
    }

    # Try to read as text; other types must look like text (PDF, DOCX, PNG... decode as latin-1)
    if ext in TEXT_EXTENSIONS or (
        stat.st_size < 1_000_000 and _looks_like_text(resolved)
    ):
        try:
            import itertools

            encoding = file_encoding(resolved)
            preview = []
            total_lines = 0
            with open(resolved, "r", encoding=encoding) as f:
                # Read only the first N lines for preview
                for line in itertools.islice(f, lines):
                    preview.append(line.rstrip("\n\r")[:500])
                # Count remaining lines without loading into memory
                total_lines = len(preview)
                for _ in f:
                    total_lines += 1
            result["is_text"] = True
            result["encoding"] = encoding
            result["total_lines"] = total_lines
            result["preview_lines"] = preview

            # CSV/TSV specific info
            if ext in (".csv", ".tsv"):
                import csv as csv_mod

                delimiter = "\t" if ext == ".tsv" else ","
                try:
                    with open(resolved, "r", encoding=encoding) as cf:
                        reader = csv_mod.reader(cf, delimiter=delimiter)
                        header = next(reader, None)
                        if header:
                            result["columns"] = header
                            row_count = sum(1 for _ in reader)
                            result["row_count"] = row_count
                except (OSError, csv_mod.Error, UnicodeError) as exc:
                    logger.warning(
                        "CSV preview of %s has no column info: %s", resolved, exc
                    )
        except UnicodeDecodeError as exc:
            # The browser shows a file it cannot decode as binary.
            logger.warning("No text preview of %s: %s", resolved, exc.reason)

    return FilePreviewResponse(**result)


# ── Serve Local Image ─────────────────────────────────────────────────────────


@router.get(
    "/api/files/image",
    response_class=FileResponse,
    responses={
        200: {
            "content": {"application/octet-stream": {}},
            "description": "The image file.",
        }
    },
)
async def serve_local_image(
    request: Request, path: str, session_id: Optional[str] = None
):
    """Serve a local image file from the user's home directory.

    Used by the Agent UI to display inline images generated by the agent
    (e.g., Stable Diffusion output, screenshots).

    Security: only files within the user's home directory are accessible,
    and on a paired device only those in the named chat's folders.

    Args:
        path: Absolute path to the image file.
        session_id: The chat whose folders a paired device reads.
    """
    roots = _device_read_roots(request, session_id)
    if not path:
        raise HTTPException(status_code=400, detail="File path is required")
    if "\x00" in path:
        raise HTTPException(status_code=400, detail="Invalid file path")

    raw_path = Path(path)
    resolved = raw_path.resolve(strict=False)

    # Security: restrict to user's home directory
    ensure_within_home(resolved)
    _refuse_device_read(resolved, roots)

    try:
        if raw_path.is_symlink():
            raise HTTPException(
                status_code=400, detail="Symbolic links are not supported"
            )
    except PermissionError:
        raise HTTPException(status_code=403, detail="Access denied")

    if not resolved.exists() or not resolved.is_file():
        raise HTTPException(status_code=404, detail="Image file not found")
    _refuse_secret(resolved)

    ext = resolved.suffix.lower()
    if ext not in PREVIEWABLE_IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Not an image file (supported: {', '.join(sorted(PREVIEWABLE_IMAGE_EXTENSIONS))})",
        )

    media_types = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
        ".svg": "image/svg+xml",
    }
    media_type = media_types.get(ext, "application/octet-stream")
    return harden_served_file(
        FileResponse(path=str(resolved), media_type=media_type), resolved.name
    )


# ── Serve Generated Media ────────────────────────────────────────────────────


@router.get(
    "/api/media/{kind}/{name}",
    response_class=FileResponse,
    responses={
        200: {
            "content": {"application/octet-stream": {}},
            "description": "The generated image or audio file.",
        }
    },
)
async def serve_generated_media(kind: str, name: str):
    """Serve an image or audio file GAIA generated, for the chat's inline cards.

    Only a plain file name directly inside the generation tools' own output
    folder is served; anything else is a 404 that says why.
    """
    try:
        path = generated_media.resolve_generated_media(kind, name)
    except generated_media.MediaNotServable as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return harden_served_file(
        FileResponse(path=str(path), media_type=generated_media.media_type(kind, path)),
        path.name,
    )
