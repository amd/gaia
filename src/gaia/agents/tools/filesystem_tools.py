# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
# pylint: disable=protected-access

"""
File System Navigation and Management Tools.

Provides file system browsing, search, tree visualization, file info,
bookmarks, and enhanced file reading for GAIA agents.
"""

import datetime
import json
import mimetypes
import os
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any, Optional, Union

from gaia.agents.install_hints import missing_package_hint
from gaia.agents.tools.file_edit import file_read_record, stamp_of
from gaia.agents.tools.path_access import (
    missing_file_error,
    read_access_error,
    readable_entry,
)
from gaia.agents.tools.protected_folders import ProtectedFolders
from gaia.agents.tools.search_scope import (
    SearchBudget,
    confine_roots,
    hidden_granted_roots,
    in_env_scope,
    is_broad_root,
    is_link,
    root_depth,
    search_roots,
)
from gaia.agents.tools.workspace_paths import _resolve_target, _workspace_default
from gaia.filesystem.name_match import (
    fold_glob_match,
    fold_words_match,
    fts_name_terms,
    glob_matches_mid_word,
)
from gaia.logger import get_logger
from gaia.utils.parsing import password_protected_message
from gaia.utils.sizes import format_size
from gaia.utils.user_folders import documents_dir

logger = get_logger(__name__)

# Hard cap on how many bytes ``read_file`` will pull into memory. The LLM can
# be asked to read arbitrary files; without a cap, a single tool call against
# a multi-GB log or ``/dev/zero`` OOMs the agent process. 50 MB is large
# enough for any reasonable document (PDFs, big CSVs) but small enough that
# we can tolerate loading it into memory at once.
MAX_READ_BYTES = 50 * 1024 * 1024


def _format_date(timestamp: float) -> str:
    """Format timestamp to readable date string."""
    dt = datetime.datetime.fromtimestamp(timestamp)
    return dt.strftime("%Y-%m-%d %H:%M")


#: Scopes that deliberately impose no ceiling: ``smart`` is documented to reach
#: indexed directories outside the home folders, ``everywhere`` is the whole
#: drive. Every other scope names one place the results must sit under.
_UNBOUNDED_SCOPES = frozenset({"smart", "everywhere"})

#: The index applies its LIMIT before the scope filter can run, so a narrowed
#: search asks for more rows than it needs to still fill a page after filtering.
_INDEX_SCOPE_OVERFETCH = 10


def _scope_roots(scope: str, host: Any = None) -> list:
    """Directories an index hit must sit under; empty when the scope is open.

    ``host`` supplies the workspace for ``cwd``. Resolving that scope to
    ``Path.cwd()`` filtered index hits against the directory the sidecar was
    spawned in, which is not where the user's work is — the same mistake the
    walk path makes without it, and the two must agree or a hit the walk found
    gets filtered out again (#3576).
    """
    if scope in _UNBOUNDED_SCOPES:
        return []
    if scope == "cwd":
        return [Path(root).expanduser().resolve() for root in search_roots(host)]
    if scope == "home":
        raw = Path.home()
    else:
        raw = _resolve_target(scope, None, _workspace_default(host))
    return [raw.expanduser().resolve()]


def _found_header(
    found: int,
    max_results: int,
    paths: list,
    scope: str,
    host: Any,
    *,
    truncated: bool,
    source: str = "",
) -> str:
    """The first line of a find_files hit list, saying what the number means.

    A list cut at ``max_results`` is not a count, and a wide scope mixes the
    chat's own folders with the rest of the PC; both read as totals otherwise.
    *truncated* is True only when a hit past ``max_results`` was seen.
    """
    if truncated:
        header = (
            f"Found more than {max_results} result(s){source}; listed are the "
            f"first {max_results}"
        )
    else:
        header = f"Found {found} result(s){source}"
    notes = []
    if truncated:
        notes.append(
            f"{max_results} is where the list stops, not a total; to count "
            "them, search a narrower scope or raise max_results"
        )
    # A named folder is what the caller asked for: never steer away from it.
    if scope in ("smart", "home", "everywhere") and found:
        own = [Path(r).expanduser().resolve() for r in search_roots(host)]
        inside = sum(1 for path in paths if _path_in_roots(path, own))
        if own and inside < found:
            notes.append(
                f"{inside} of them are in this chat's folders "
                f"({', '.join(str(r) for r in own)}) and the rest are elsewhere "
                "on the PC; for this folder alone, search with scope='cwd'"
            )
    if notes:
        return header + ". Note: " + "; ".join(notes) + ".\n"
    return header + ":\n"


def _path_in_roots(path: str, roots: list) -> bool:
    """True when ``path`` is one of ``roots`` or lives beneath one."""
    if not roots:
        return True
    try:
        candidate = Path(path).expanduser().resolve()
    except (OSError, ValueError):
        return False
    return any(candidate == root or root in candidate.parents for root in roots)


_OPEN_LOCK_GUARD = threading.Lock()


def _open_lock_for(agent) -> threading.Lock:
    """The per-agent lock that serializes opening the file index.

    Created on first use, so any object the filesystem tools are bound to
    gets one, whether or not it ran ``register_filesystem_tools`` first.
    """
    lock = getattr(agent, "_fs_index_open_lock", None)
    if lock is None:
        with _OPEN_LOCK_GUARD:
            lock = getattr(agent, "_fs_index_open_lock", None)
            if lock is None:
                lock = threading.Lock()
                agent._fs_index_open_lock = lock
    return lock


def _take_rebuild_notice(agent, index) -> str:
    """A one-time note that the index was rebuilt, for the next tool result."""
    kept = getattr(index, "rebuilt_from", None)
    if not kept or getattr(agent, "_fs_index_rebuild_reported", False):
        return ""
    agent._fs_index_rebuild_reported = True
    return (
        "Note: the file index was damaged and has been rebuilt empty, so "
        f"bookmarks saved before may be gone. The damaged file was kept at "
        f"{kept}.\n\n"
    )


class FileIndexUnavailableError(RuntimeError):
    """The configured file index exists but can't be opened right now."""


# SQLite primary result codes (the low byte of an extended code).
_SQLITE_PERM, _SQLITE_BUSY, _SQLITE_LOCKED, _SQLITE_READONLY = 3, 5, 6, 8
_SQLITE_CORRUPT, _SQLITE_CANTOPEN, _SQLITE_NOTADB = 11, 14, 26


def _sqlite_kind(exc: BaseException) -> str:
    """``busy``, ``corrupt``, ``access`` or ``other`` for an open failure."""
    if isinstance(exc, OSError):
        return "access"
    code = getattr(exc, "sqlite_errorcode", None)  # Python 3.11+
    if code is not None:
        primary = code & 0xFF
        if primary in (_SQLITE_BUSY, _SQLITE_LOCKED):
            return "busy"
        if primary in (_SQLITE_CORRUPT, _SQLITE_NOTADB):
            return "corrupt"
        if primary in (_SQLITE_CANTOPEN, _SQLITE_READONLY, _SQLITE_PERM):
            return "access"
        return "other"
    text = str(exc).lower()
    if "locked" in text or "busy" in text:
        return "busy"
    if "malformed" in text or "not a database" in text:
        return "corrupt"
    if "unable to open" in text or "readonly" in text or "permission" in text:
        return "access"
    return "other"


def _index_unavailable_message(db_path: str, exc: BaseException) -> str:
    """A bookmark-tool error whose advice matches why the index won't open."""
    head = f"Error: the file index at {db_path} can't be opened ({exc}). "
    tail = " Nothing was changed."
    kind = _sqlite_kind(exc)
    if kind == "busy":
        return head + "Another GAIA process is using it: try again in a moment." + tail
    if kind == "corrupt":
        return (
            head + f"The file is damaged. Close GAIA and delete {db_path} (and any "
            "-wal / -shm file beside it) to rebuild it; saved bookmarks in it "
            "will be lost." + tail
        )
    if kind == "access":
        return (
            head + "Check that you can read and write this file and its folder." + tail
        )
    return head + "See the GAIA log for details." + tail


def _index_search_failed_note(exc: BaseException) -> str:
    """The find_files footnote saying the index failed and the disk was walked."""
    head = (
        f"\n\nNote: the file index failed ({exc}), so this searched the disk "
        "instead, which is slower and may stop before covering every folder. "
    )
    kind = _sqlite_kind(exc)
    if kind == "busy":
        return head + (
            "It is locked by another GAIA process; searching again later "
            "should use it."
        )
    if kind == "corrupt":
        return head + "The index file is damaged; tell the user it needs rebuilding."
    if kind == "access":
        return head + (
            "GAIA can't read the index file; tell the user to check its permissions."
        )
    return head + (
        "Tell the user the file index is failing; details are in the GAIA log."
    )


class PathAccessDenied(ValueError):
    """The validator refused a path; ``refusal`` is the tool result to return."""

    def __init__(self, denied: dict):
        reason = str(denied["error"])
        prefix = "Access denied: "
        super().__init__(reason if reason.startswith(prefix) else prefix + reason)
        self.refusal = {**denied, "error": str(self)}


class FileSystemToolsMixin:
    """File system navigation, search, and management tools.

    Provides browse, tree, search, file info, bookmarks, and read capabilities.
    All path parameters are validated through PathValidator before access.

    Available to: ChatAgent, GaiaAgent, or any agent needing file system access.

    Tool registration follows GAIA pattern: register_filesystem_tools() method
    with @tool decorator using docstrings for descriptions.
    """

    _fs_index = None  # Optional FileSystemIndexService instance
    _path_validator = None  # Optional PathValidator instance
    _bookmarks: dict = None  # Per-instance; initialized in register_filesystem_tools()

    def _bookmark_index(self):
        """The file index bookmarks live in, opening it if it failed earlier.

        Returns None only for an agent with no index configured, which keeps
        bookmarks in memory. An index that is configured but can't be opened
        (locked by another process, say) raises, so bookmarks are never
        silently diverted to memory and lost with the session.
        """
        if self._fs_index is not None:
            return self._fs_index
        config = getattr(self, "config", None)
        if not getattr(config, "enable_filesystem", False):
            return None
        db_path = getattr(config, "filesystem_index_path", None)
        if not db_path:
            return None
        from gaia.filesystem.index import FileSystemIndexService

        with _open_lock_for(self):
            if self._fs_index is not None:
                return self._fs_index
            try:
                self._fs_index = FileSystemIndexService(db_path=db_path)
            except (sqlite3.Error, OSError) as exc:
                raise FileIndexUnavailableError(
                    _index_unavailable_message(db_path, exc)
                ) from exc
        return self._fs_index

    def _validate_path(self, path: str) -> Path:
        """Validate and resolve a path. Raises PathAccessDenied if blocked."""
        resolved = _resolve_target(path, None, _workspace_default(self))
        denied = read_access_error(self, resolved)
        if denied:
            raise PathAccessDenied(denied)
        return resolved

    def workspace_roots(self) -> list:
        """The agent's allowed paths — see ``search_scope`` (#3576)."""
        return [str(root) for root in search_roots(self)]

    def _get_default_excludes(self) -> set:
        """Get platform-specific default directory exclusion patterns."""
        excludes = {
            "__pycache__",
            ".git",
            ".svn",
            ".hg",
            "node_modules",
            ".venv",
            "venv",
            ".env",
            ".tox",
            ".mypy_cache",
            ".pytest_cache",
            ".ruff_cache",
            "__MACOSX",
        }
        if sys.platform == "win32":
            excludes.update(
                {
                    "$Recycle.Bin",
                    "$RECYCLE.BIN",
                    "System Volume Information",
                    "Recovery",
                    "PerfLogs",
                }
            )
        else:
            excludes.update(
                {
                    "proc",
                    "sys",
                    "dev",
                    "run",
                    "snap",
                }
            )
        return excludes

    def register_filesystem_tools(self) -> None:
        """Register all file system navigation and management tools."""
        from gaia.agents.base.tools import tool

        # Per-instance bookmark storage — guards against the class-level
        # sentinel being shared across agents in the same process.
        if self._bookmarks is None:
            self._bookmarks = {}

        mixin = self  # Capture self for nested functions

        # Shares its name with FileSearchToolsMixin.browse_directory.
        @tool(atomic=True, override=True)
        def browse_directory(
            path: str = ".",
            show_hidden: bool = False,
            sort_by: str = "name",
            filter_type: str = None,
            max_items: int = 50,
        ) -> Union[str, dict]:
            """Browse a directory and list its contents with metadata.

            Returns files and subdirectories with size, modification date, and type info.
            Use this to explore what's inside a folder. A bare path is relative to the chat workspace; without one, the default opens the home directory.

            Args:
                path: Directory to browse (default: chat workspace, otherwise home directory)
                show_hidden: Include hidden files/directories (default: False)
                sort_by: Sort order - name, size, modified, or type (default: name)
                filter_type: Filter by extension without dot, e.g. 'pdf', 'py' (default: all)
                max_items: Maximum items to return (default: 50)
            """
            try:
                workspace = _workspace_default(mixin)
                if not workspace and path == ".":
                    path = "~"
                path = str(_resolve_target(path, None, workspace))
                resolved = mixin._validate_path(path)

                if not resolved.is_dir():
                    return f"Error: '{resolved}' is not a directory."

                items = []
                total_size = 0

                try:
                    entries = list(os.scandir(str(resolved)))
                except PermissionError:
                    return f"Error: Permission denied accessing '{resolved}'."
                except OSError as e:
                    return f"Error accessing '{resolved}': {e}"

                for entry in entries:
                    try:
                        name = entry.name

                        # Skip hidden files unless requested
                        if not show_hidden and name.startswith("."):
                            continue

                        # Filter by type
                        if filter_type and entry.is_file():
                            ext = Path(name).suffix.lstrip(".").lower()
                            if ext != filter_type.lower():
                                continue

                        st = entry.stat(follow_symlinks=False)
                        is_dir = entry.is_dir(follow_symlinks=False)

                        if is_dir:
                            # For directories, try to get total size (quick estimate)
                            size = 0
                            try:
                                size = sum(
                                    f.stat().st_size
                                    for f in os.scandir(entry.path)
                                    if f.is_file(follow_symlinks=False)
                                )
                            except (PermissionError, OSError):
                                size = 0
                        else:
                            size = st.st_size

                        total_size += size

                        items.append(
                            {
                                "name": name,
                                "is_dir": is_dir,
                                "size": size,
                                "modified": st.st_mtime,
                                "extension": (
                                    Path(name).suffix.lstrip(".").lower()
                                    if not is_dir
                                    else ""
                                ),
                            }
                        )
                    except (PermissionError, OSError):
                        continue

                # Sort
                if sort_by == "size":
                    items.sort(key=lambda x: x["size"], reverse=True)
                elif sort_by == "modified":
                    items.sort(key=lambda x: x["modified"], reverse=True)
                elif sort_by == "type":
                    items.sort(
                        key=lambda x: (not x["is_dir"], x["extension"], x["name"])
                    )
                else:  # name (default)
                    items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))

                # Truncate
                items = items[:max_items]

                # Format output
                lines = [
                    f"{resolved} ({len(entries)} items, {format_size(total_size)} total)\n"
                ]
                lines.append(f"  {'Type':<6} {'Name':<35} {'Size':<12} {'Modified'}")
                lines.append(f"  {'----':<6} {'----':<35} {'----':<12} {'--------'}")

                for item in items:
                    type_str = "[DIR]" if item["is_dir"] else "[FIL]"
                    name_str = item["name"] + ("/" if item["is_dir"] else "")
                    size_str = format_size(item["size"])
                    mod_str = _format_date(item["modified"])
                    lines.append(
                        f"  {type_str:<6} {name_str:<35} {size_str:<12} {mod_str}"
                    )

                if len(entries) > max_items:
                    lines.append(f"\n  ... and {len(entries) - max_items} more items")

                return "\n".join(lines)

            except PathAccessDenied as e:
                return e.refusal
            except ValueError as e:
                return str(e)
            except Exception as e:
                logger.error(f"Error browsing directory: {e}")
                return f"Error browsing directory: {e}"

        @tool(atomic=True)
        def tree(
            path: str = ".",
            max_depth: int = 3,
            show_sizes: bool = False,
            include_pattern: str = None,
            exclude_pattern: str = None,
            dirs_only: bool = False,
        ) -> Union[str, dict]:
            """Show a tree visualization of a directory structure.

            Useful for understanding project layouts and folder hierarchies.
            Shows nested directories and files with optional size info.

            Args:
                path: Root directory for tree (default: current directory)
                max_depth: Maximum depth to display (default: 3)
                show_sizes: Show file sizes next to names (default: False)
                include_pattern: Only show files matching this glob pattern, e.g. '*.py'
                exclude_pattern: Hide files/dirs matching this pattern, e.g. 'node_modules'
                dirs_only: Only show directories, no files (default: False)
            """
            try:
                import fnmatch

                resolved = mixin._validate_path(path)

                if not resolved.is_dir():
                    return f"Error: '{resolved}' is not a directory."

                default_excludes = mixin._get_default_excludes()
                lines = [str(resolved)]
                dir_count = 0
                file_count = 0
                total_size = 0

                def _build_tree(current: Path, prefix: str, depth: int):
                    nonlocal dir_count, file_count, total_size

                    if depth > max_depth:
                        return

                    try:
                        entries = sorted(
                            os.scandir(str(current)),
                            key=lambda e: (not e.is_dir(), e.name.lower()),
                        )
                    except (PermissionError, OSError):
                        return

                    # Filter entries
                    filtered = []
                    for entry in entries:
                        name = entry.name

                        # Skip hidden
                        if name.startswith("."):
                            continue

                        # Default excludes
                        if name in default_excludes:
                            continue

                        # User exclude pattern
                        if exclude_pattern and fnmatch.fnmatch(name, exclude_pattern):
                            continue

                        is_dir = entry.is_dir(follow_symlinks=False)

                        # Include pattern (only applies to files)
                        if include_pattern and not is_dir:
                            if not fnmatch.fnmatch(name, include_pattern):
                                continue

                        # dirs_only filter
                        if dirs_only and not is_dir:
                            continue

                        filtered.append(entry)

                    for i, entry in enumerate(filtered):
                        is_last = i == len(filtered) - 1
                        # ASCII box-drawing: distinct glyphs for last vs. intermediate
                        # entries so the rendered tree actually has a shape.
                        connector = "`-- " if is_last else "|-- "
                        extension = "    " if is_last else "|   "

                        is_dir = entry.is_dir(follow_symlinks=False)

                        if is_dir:
                            dir_count += 1
                            suffix = "/"
                            size_str = ""
                        else:
                            file_count += 1
                            try:
                                size = entry.stat(follow_symlinks=False).st_size
                                total_size += size
                                size_str = (
                                    f" ({format_size(size)})" if show_sizes else ""
                                )
                            except (PermissionError, OSError):
                                size_str = ""
                            suffix = ""

                        lines.append(
                            f"{prefix}{connector}{entry.name}{suffix}{size_str}"
                        )

                        if is_dir:
                            _build_tree(Path(entry.path), prefix + extension, depth + 1)

                _build_tree(resolved, "", 1)

                # Summary
                summary_parts = []
                if dir_count > 0:
                    summary_parts.append(
                        f"{dir_count} director{'ies' if dir_count != 1 else 'y'}"
                    )
                if file_count > 0:
                    summary_parts.append(
                        f"{file_count} file{'s' if file_count != 1 else ''}"
                    )
                if show_sizes and total_size > 0:
                    summary_parts.append(f"{format_size(total_size)} total")

                if summary_parts:
                    lines.append(f"\n{', '.join(summary_parts)}")

                return "\n".join(lines)

            except PathAccessDenied as e:
                return e.refusal
            except ValueError as e:
                return str(e)
            except Exception as e:
                logger.error(f"Error generating tree: {e}")
                return f"Error generating tree: {e}"

        @tool(atomic=True)
        def file_info(path: str) -> Union[str, dict]:
            """Get comprehensive information about a file or directory.

            Returns size, dates, type, MIME type, encoding, and format-specific
            metadata (line count for text, dimensions for images, page count for PDFs).
            For directories: item count, total size, file type breakdown.
            """
            try:
                resolved = mixin._validate_path(path)

                if not resolved.exists():
                    return f"Error: '{resolved}' does not exist."

                st = resolved.stat()
                lines = []

                if resolved.is_dir():
                    # Directory info
                    lines.append(f"Directory: {resolved}")
                    lines.append(f"  Modified:  {_format_date(st.st_mtime)}")

                    # Count items and sizes
                    file_count = 0
                    dir_count = 0
                    total_size = 0
                    ext_counts = {}

                    try:
                        for entry in os.scandir(str(resolved)):
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    dir_count += 1
                                elif entry.is_file(follow_symlinks=False):
                                    file_count += 1
                                    fsize = entry.stat(follow_symlinks=False).st_size
                                    total_size += fsize
                                    ext = Path(entry.name).suffix.lower()
                                    ext_counts[ext] = ext_counts.get(ext, 0) + 1
                            except (PermissionError, OSError):
                                continue
                    except (PermissionError, OSError):
                        lines.append("  Contents: Permission denied")
                        return "\n".join(lines)

                    lines.append(
                        f"  Contents:  {file_count} files, {dir_count} subdirectories"
                    )
                    lines.append(
                        f"  Total Size (direct children): {format_size(total_size)}"
                    )

                    if ext_counts:
                        sorted_exts = sorted(
                            ext_counts.items(),
                            key=lambda x: x[1],
                            reverse=True,
                        )[:10]
                        ext_str = ", ".join(
                            f"{ext or '(none)'}: {cnt}" for ext, cnt in sorted_exts
                        )
                        lines.append(f"  File Types: {ext_str}")

                else:
                    # File info
                    lines.append(f"File: {resolved}")
                    lines.append(f"  Name:      {resolved.name}")
                    lines.append(f"  Size:      {format_size(st.st_size)}")
                    lines.append(f"  Modified:  {_format_date(st.st_mtime)}")
                    lines.append(f"  Created:   {_format_date(st.st_ctime)}")

                    # MIME type
                    mime, encoding = mimetypes.guess_type(str(resolved))
                    lines.append(f"  MIME Type: {mime or 'unknown'}")
                    if encoding:
                        lines.append(f"  Encoding:  {encoding}")

                    # Extension
                    ext = resolved.suffix.lower()
                    lines.append(f"  Extension: {ext or '(none)'}")

                    # Format-specific metadata
                    if (
                        mime
                        and mime.startswith("text/")
                        or ext
                        in {
                            ".py",
                            ".js",
                            ".ts",
                            ".md",
                            ".txt",
                            ".csv",
                            ".json",
                            ".xml",
                            ".yaml",
                            ".yml",
                            ".toml",
                            ".ini",
                            ".cfg",
                            ".html",
                            ".css",
                        }
                    ):
                        try:
                            # Cap read to avoid OOM on huge files
                            read_limit = min(st.st_size, MAX_READ_BYTES)
                            with open(
                                resolved,
                                "r",
                                encoding="utf-8",
                                errors="ignore",
                            ) as f:
                                content = f.read(read_limit)
                            line_count = content.count("\n") + (
                                1 if content and not content.endswith("\n") else 0
                            )
                            if st.st_size > read_limit:
                                lines.append(
                                    f"  Lines:     ~{line_count}+ (sampled first {format_size(read_limit)})"
                                )
                            else:
                                lines.append(f"  Lines:     {line_count}")
                            # Character count
                            lines.append(f"  Chars:     {len(content)}")
                        except (OSError, UnicodeDecodeError) as exc:
                            logger.debug(
                                "Text metadata read failed for %s: %s",
                                resolved,
                                exc,
                            )

                    elif ext == ".pdf":
                        try:
                            import pypdf as _pdf

                            with open(resolved, "rb") as f:
                                reader = _pdf.PdfReader(f)
                                lines.append(f"  Pages:     {len(reader.pages)}")
                                if reader.metadata:
                                    if reader.metadata.title:
                                        lines.append(
                                            f"  Title:     {reader.metadata.title}"
                                        )
                                    if reader.metadata.author:
                                        lines.append(
                                            f"  Author:    {reader.metadata.author}"
                                        )
                        except ImportError:
                            lines.append("  Pages:     (install pypdf for PDF info)")
                        except Exception as exc:
                            # Log at debug; returning partial info is fine.
                            logger.debug(
                                "PDF metadata read failed for %s: %s", resolved, exc
                            )

                    elif ext in {
                        ".jpg",
                        ".jpeg",
                        ".png",
                        ".gif",
                        ".bmp",
                        ".webp",
                        ".tiff",
                    }:
                        try:
                            from PIL import Image

                            with Image.open(resolved) as img:
                                lines.append(f"  Dimensions: {img.width}x{img.height}")
                                lines.append(f"  Mode:      {img.mode}")
                        except ImportError:
                            lines.append(
                                "  Dimensions: (install Pillow for image info)"
                            )
                        except Exception as exc:
                            logger.debug(
                                "Image metadata read failed for %s: %s",
                                resolved,
                                exc,
                            )

                return "\n".join(lines)

            except PathAccessDenied as e:
                return e.refusal
            except ValueError as e:
                return str(e)
            except Exception as e:
                logger.error(f"Error getting file info: {e}")
                return f"Error getting file info: {e}"

        @tool(atomic=True)
        def find_files(
            query: str,
            search_type: str = "auto",
            scope: str = "cwd",
            file_types: str = None,
            size_range: str = None,
            date_range: str = None,
            max_results: int = 25,
            sort_by: str = "relevance",
        ) -> Union[str, dict]:
            """Search for files by name, content, or metadata.

            The primary file search tool: hits the file system index when one
            is available, else falls back to a filesystem glob.

            Args:
                query: File name, pattern (e.g. '*.pdf'), or content text
                search_type: auto (picks a strategy), name (glob), content
                    (grep-like), or metadata (size/date/type only)
                scope: cwd (default, only this chat's working folder), smart
                    (cwd, then common folders, then indexed dirs), home,
                    everywhere (full drive, slow), or a specific path
                file_types: Comma-separated extensions to filter, e.g. 'pdf,docx,txt'
                size_range: Size filter, e.g. '>10MB', '<1KB', '1MB-100MB'
                date_range: Date filter, e.g. 'today', 'this-week', '2026-01', '>2026-01-01'
                max_results: Maximum results to return (default: 25)
                sort_by: Sort order - relevance, name, size, modified (default: relevance)
            """
            try:
                results = []
                # One past the limit, so a full list and a cut one differ.
                probe = max_results + 1
                # The top of a sorted list is only known once every match is in.
                ranked = sort_by in ("size", "modified", "name")
                walk_limit = sys.maxsize if ranked else probe

                # Parse file type filters
                type_filters = None
                if file_types:
                    type_filters = {
                        f".{t.strip().lower().lstrip('.')}"
                        for t in file_types.split(",")
                    }

                # Parse size range
                min_size, max_size = _parse_size_range(size_range)

                # Parse date range
                min_date, max_date = _parse_date_range(date_range)

                # Determine search type
                effective_type = search_type
                if effective_type == "auto":
                    if "*" in query or "?" in query:
                        effective_type = "name"
                    elif size_range or date_range:
                        effective_type = "metadata"
                    elif len(query.split()) > 3 or any(
                        c in query
                        for c in [
                            "=",
                            "(",
                            ")",
                            "def ",
                            "class ",
                            "import ",
                        ]
                    ):
                        effective_type = "content"
                    else:
                        effective_type = "name"

                # Validate a caller supplied scope before any search path can
                # answer; named scopes fan out over folders that need not exist.
                # The named scopes are wider than the allowed folders on purpose:
                # a name search returns paths, and opening one is checked.
                if scope not in ("smart", "home", "cwd", "everywhere"):
                    scope_root = mixin._validate_path(scope)
                    if not scope_root.exists():
                        return (
                            f"Error: '{scope_root}' does not exist. Pass an existing "
                            "folder as scope, or use 'smart', 'home', 'cwd', "
                            "or 'everywhere'."
                        )
                    if not scope_root.is_dir():
                        return (
                            f"Error: '{scope_root}' is not a directory. Pass the "
                            "folder to search as scope, not a file."
                        )

                is_glob = "*" in query or "?" in query

                def name_matches(name: str) -> bool:
                    if is_glob:
                        return fold_glob_match(name, query)
                    return fold_words_match(name, query)

                # Try index first if available. The index matches word starts,
                # so a query with no words (``*.*``) or a glob that can match
                # mid-word (``*port*`` finds ``report``) goes to the walk.
                by_name = effective_type != "metadata"
                index_note = ""
                if (
                    mixin._fs_index
                    and effective_type in ("name", "auto", "metadata")
                    and (
                        not by_name
                        or (
                            fts_name_terms(query)
                            and not (is_glob and glob_matches_mid_word(query))
                        )
                    )
                ):
                    # The index spans every indexed directory, so the caller's
                    # scope has to be applied to its rows too.
                    scope_roots = _scope_roots(scope, self)
                    try:
                        index_results = mixin._fs_index.query_files(
                            name=query if by_name else None,
                            extension=(
                                list(type_filters)[0].lstrip(".")
                                if type_filters and len(type_filters) == 1
                                else None
                            ),
                            min_size=min_size,
                            max_size=max_size,
                            modified_after=min_date,
                            modified_before=max_date,
                            # SQLite reads a negative LIMIT as no limit.
                            limit=(
                                -1
                                if ranked
                                else (
                                    probe * _INDEX_SCOPE_OVERFETCH
                                    if scope_roots or by_name
                                    else probe
                                )
                            ),
                        )
                        # The index matches word prefixes; hold its rows to the
                        # same name rule as the walk, globs included.
                        if by_name:
                            index_results = [
                                r
                                for r in index_results
                                if name_matches(Path(r.get("path", "")).name)
                            ]
                        if scope_roots:
                            index_results = [
                                r
                                for r in index_results
                                if _path_in_roots(r.get("path", ""), scope_roots)
                            ]
                        index_results = [
                            r
                            for r in index_results
                            if in_env_scope(self, r.get("path", ""))
                        ]
                        _sort_found(index_results, sort_by)
                        index_cut = len(index_results) > max_results
                        index_results = index_results[:max_results]
                        if index_results:
                            lines = [
                                _found_header(
                                    len(index_results),
                                    max_results,
                                    [r.get("path", "") for r in index_results],
                                    scope,
                                    self,
                                    truncated=index_cut,
                                    source=" from index",
                                )
                            ]
                            for i, r in enumerate(index_results, 1):
                                size_str = format_size(r.get("size", 0))
                                mod_str = r.get("modified_at", "")
                                lines.append(
                                    f"  {i}. {r['path']} ({size_str}, {mod_str})"
                                )
                            return "\n".join(lines)
                    except sqlite3.Error as e:
                        logger.warning(
                            "find_files: index query for %r failed, searching "
                            "the disk instead: %s",
                            query,
                            e,
                        )
                        index_note = _index_search_failed_note(e)

                # Filesystem search
                # Determine search roots based on scope
                search_roots = [
                    str(r) for r in confine_roots(self, _get_search_roots(scope))
                ]
                search_roots += [
                    str(r)
                    for r in hidden_granted_roots(
                        self, search_roots, mixin._get_default_excludes()
                    )
                ]
                guard = ProtectedFolders(
                    self,
                    named=(
                        []
                        if scope in ("smart", "home", "cwd", "everywhere")
                        else [scope_root]
                    ),
                )
                resolved_roots = [Path(r).expanduser().resolve() for r in search_roots]

                # One allowance for the whole call, well under the tool timeout.
                budget = SearchBudget()
                skipped = [0]
                seen = set()
                searched = []
                # A full file name found in the chat's own folder is the one meant.
                wanted = query.strip().casefold()
                may_stop_here = (
                    scope == "smart"
                    and effective_type != "content"
                    and not is_glob
                    and bool(Path(wanted).suffix)
                )
                stopped_here = False

                for position, root_path in enumerate(search_roots):
                    if len(results) >= walk_limit:
                        break
                    if stopped_here:
                        break

                    root = Path(root_path).expanduser().resolve()
                    if guard.blocks(root) or not root.exists() or not root.is_dir():
                        continue
                    if budget.exhausted():
                        budget.unfinished(root)
                        continue
                    searched.append(str(root))
                    # A workspace scope takes its depth from the shared policy,
                    # so this tool and ``search_file`` cannot disagree on how
                    # deep the project is. An explicit scope was named by the
                    # caller and keeps this tool's own defaults.
                    scoped_depth = (
                        root_depth(root, resolved_roots)
                        if scope in ("cwd", "smart")
                        else None
                    )

                    if effective_type == "content":
                        # Content search (grep-like)
                        _search_content(
                            root,
                            query,
                            results,
                            seen,
                            walk_limit,
                            type_filters,
                            min_size,
                            max_size,
                            min_date,
                            max_date,
                            budget,
                            # Grep cost scales with file bytes, not directory
                            # entries, so the project is not read to
                            # DEEP_ROOT_DEPTH the way a name search walks it.
                            max_depth=(
                                min(8, scoped_depth) if scoped_depth is not None else 8
                            ),
                            skipped=skipped,
                            guard=guard,
                        )
                    else:
                        # Name/metadata search
                        _search_names(
                            root,
                            name_matches,
                            results,
                            seen,
                            walk_limit,
                            type_filters,
                            min_size,
                            max_size,
                            min_date,
                            max_date,
                            budget,
                            max_depth=(
                                scoped_depth if scoped_depth is not None else 10
                            ),
                            guard=guard,
                        )
                    if budget.truncated:
                        budget.unfinished(root)
                    elif (
                        may_stop_here
                        and position == 0
                        and len(search_roots) > 1
                        and not is_broad_root(root)
                        and any(
                            Path(r.get("path", "")).name.casefold() == wanted
                            for r in results
                        )
                    ):
                        stopped_here = True

                _sort_found(results, sort_by)
                # A hit past the limit only says the list was cut.
                walk_cut = len(results) > max_results
                del results[max_results:]

                stopped = ""
                if budget.truncated:
                    logger.info(
                        "find_files stopped (%s budget) after %d entries / %.1f s",
                        budget.reason,
                        budget.entries,
                        budget.elapsed(),
                    )
                    stopped = (
                        f"\n\n{budget.note()} Pass one of those folders as "
                        "scope to search it on its own."
                    )
                skipped_note = (
                    f"{skipped[0]} file(s) GAIA may not read were not searched. "
                    "If the file may be in a folder outside the allowed ones, ask "
                    "the user to add that folder rather than searching again."
                    if skipped[0]
                    else ""
                )
                skip_note = f"\n{guard.note()}" if guard.skipped else ""

                if not results:
                    if stopped:
                        found_none = (
                            f"No files matching '{query}' in the part searched."
                        )
                    else:
                        found_none = f"No files found matching '{query}'."
                    # Only a completed scan may tell the model not to repeat it.
                    finished = [r for r in searched if r not in budget.unfinished_paths]
                    if budget.truncated:
                        if finished:
                            found_none += f" Finished searching: {', '.join(finished)}."
                    elif searched:
                        found_none += (
                            f" Searched: {', '.join(searched)}. Repeating this "
                            "search will not find it; try another scope or ask "
                            "the user where the file is."
                        )
                    else:
                        found_none += (
                            f" No folder in scope '{scope}' could be searched."
                        )
                    return (
                        f"{found_none} {skipped_note}".rstrip()
                        + skip_note
                        + stopped
                        + index_note
                    )

                lines = [
                    _found_header(
                        len(results),
                        max_results,
                        [r.get("path", "") for r in results],
                        scope,
                        self,
                        truncated=walk_cut,
                    )
                ]
                for i, r in enumerate(results, 1):
                    size_str = format_size(r.get("size", 0))
                    mod_str = (
                        _format_date(r.get("modified", 0)) if r.get("modified") else ""
                    )
                    path_str = r.get("path", "")

                    if effective_type == "content" and r.get("match_line"):
                        lines.append(f"  {i}. {path_str} ({size_str})")
                        lines.append(
                            f"     Line {r['match_line_num']}: {r['match_line'][:120]}"
                        )
                    else:
                        lines.append(f"  {i}. {path_str} ({size_str}, {mod_str})")

                if skipped_note:
                    lines.append(f"\n{skipped_note}")
                if stopped_here:
                    lines.append(
                        f"\nFound in {searched[0]}, so no other folder was searched. "
                        "To look for more files with this name, search again with "
                        "scope='home' or name another folder as scope."
                    )
                return "\n".join(lines) + skip_note + stopped + index_note

            except PathAccessDenied as e:
                return e.refusal
            except ValueError as e:
                return str(e)
            except Exception as e:
                logger.error(f"Error searching files: {e}")
                return f"Error searching files: {e}"

        # Shares its name with the FileSearchToolsMixin and FileIOToolsMixin read_file.
        @tool(atomic=True, override=True)
        def read_file(
            file_path: str,
            lines: int = 100,
            encoding: str = "auto",
            mode: str = "full",
            offset: int = 0,
            limit: Optional[int] = None,
        ) -> Union[str, dict]:
            """Read and display a file's contents with intelligent type-based analysis.

            For text/code: shows content with line numbers.
            For CSV/TSV: shows tabular format with column headers.
            For JSON/YAML: pretty-printed with truncation for large objects.
            For images: dimensions, format, EXIF metadata.
            For PDF: page count, title, text preview.
            For DOCX/XLSX: structure overview and text content.
            For binary: hex dump header and file type detection.
            Use mode='preview' for a quick summary, mode='metadata' for info only.

            Args:
                file_path: Path to the file to read
                offset: Zero-based character offset for paging.
                limit: Text page size, 1..8000 characters.
                lines: Number of lines to show, 0 for all (default: 100)
                encoding: File encoding, 'auto' for auto-detect (default: auto)
                mode: Reading mode - full, preview, or metadata (default: full)
            """
            try:
                resolved = mixin._validate_path(file_path)

                if not resolved.exists():
                    return f"Error: {missing_file_error(resolved)['error']}"

                if resolved.is_dir():
                    return f"Error: '{resolved}' is a directory. Use browse_directory or tree instead."

                ext = resolved.suffix.lower()
                file_size = resolved.stat().st_size

                # Metadata-only mode
                if mode == "metadata":
                    return file_info(str(resolved))

                # Views that show the file's text unlock it for the edit tools;
                # PDF, image and binary summaries don't.
                reads = file_read_record(mixin)
                seen = stamp_of(resolved)

                if offset or limit is not None:
                    from gaia.agents.base.artifacts import read_text_page

                    page_encoding = encoding
                    if page_encoding == "auto":
                        page_encoding = "utf-8"
                        try:
                            from charset_normalizer import from_bytes
                        except ImportError:
                            logger.debug(
                                "charset_normalizer unavailable; text paging requires UTF-8 or explicit encoding"
                            )
                        else:
                            with resolved.open("rb") as sample_file:
                                match = from_bytes(sample_file.read(65536)).best()
                            if match is not None:
                                page_encoding = match.encoding
                    page = read_text_page(
                        resolved,
                        offset,
                        8000 if limit is None else limit,
                        page_encoding,
                    )
                    reads.note(resolved, seen)
                    return json.dumps(
                        {**page, "encoding": page_encoding}, ensure_ascii=False
                    )

                # Size guard: refuse to load files bigger than MAX_READ_BYTES
                # (50 MB) entirely. ``mode="preview"`` / ``mode="metadata"`` use
                # streaming / metadata-only paths so they remain available for
                # the LLM to at least inspect the file. PDFs skip this check
                # because ``_read_pdf`` pages through the document rather than
                # reading every byte, and it has its own page cap.
                if file_size > MAX_READ_BYTES and ext != ".pdf" and mode != "preview":
                    return (
                        f"Error: File too large to read in full ({format_size(file_size)}). "
                        f"Maximum is {format_size(MAX_READ_BYTES)}.\n"
                        f"Use mode='preview' for the first 20 lines, "
                        f"or read_file(offset=0, limit=8000) for bounded text pages."
                    )

                # Handle specific file types

                # CSV/TSV
                if ext in (".csv", ".tsv"):
                    shown = _read_tabular(resolved, ext, lines, mode)
                    reads.note(resolved, seen)
                    return shown

                # JSON
                if ext == ".json":
                    shown = _read_json(resolved, lines, mode)
                    reads.note(resolved, seen)
                    return shown

                # PDF
                if ext == ".pdf":
                    return _read_pdf(resolved, mode)

                # Images
                if ext in {
                    ".jpg",
                    ".jpeg",
                    ".png",
                    ".gif",
                    ".bmp",
                    ".webp",
                    ".tiff",
                    ".svg",
                }:
                    info = file_info(str(resolved))
                    return f"[Image file]\n{info}"

                # Binary detection
                if file_size > 0:
                    try:
                        with open(resolved, "rb") as f:
                            sample = f.read(1024)
                        # Check for binary content
                        text_chars = bytearray(
                            {7, 8, 9, 10, 12, 13, 27} | set(range(0x20, 0x100))
                        )
                        nontext = sum(1 for byte in sample if byte not in text_chars)
                        # stat can report a size a read does not deliver — a
                        # pseudo-file, or a truncation between the two calls.
                        if sample and nontext / len(sample) > 0.30:
                            mime, _ = mimetypes.guess_type(str(resolved))
                            hex_preview = sample[:64].hex(" ")
                            return (
                                f"[Binary file: {format_size(file_size)}]\n"
                                f"MIME: {mime or 'unknown'}\n"
                                f"Hex preview: {hex_preview}..."
                            )
                    except OSError as e:
                        logger.warning(
                            "Could not sample %s for binary content (%s); "
                            "reading it as text",
                            resolved,
                            e,
                        )

                # Text file reading
                detected_encoding = encoding
                if detected_encoding == "auto":
                    detected_encoding = "utf-8"
                    # Try charset detection if available
                    try:
                        from charset_normalizer import from_path

                        result = from_path(str(resolved))
                        best = result.best()
                        if best:
                            detected_encoding = best.encoding
                    except ImportError:
                        pass

                # Stream the file one line at a time so preview mode on a
                # huge log never loads the whole thing. We stop as soon as we
                # have enough lines for the requested mode, and cap bytes read
                # at MAX_READ_BYTES so a file with no newlines can't balloon
                # memory either.
                if mode == "preview":
                    target_lines = 20
                elif lines > 0:
                    target_lines = lines
                else:
                    target_lines = None  # "all lines" mode (cap enforced above)

                def _read_lines_capped(encoding_to_use: str):
                    """Read up to ``target_lines`` lines with a total byte cap."""
                    collected = []
                    bytes_read = 0
                    with open(
                        resolved, "r", encoding=encoding_to_use, errors="replace"
                    ) as f:
                        for line in f:
                            collected.append(line)
                            bytes_read += len(line.encode("utf-8", errors="replace"))
                            if (
                                target_lines is not None
                                and len(collected) > target_lines
                            ):
                                return collected, True  # overflow marker
                            if bytes_read >= MAX_READ_BYTES:
                                return collected, True
                    return collected, False

                try:
                    all_lines, hit_limit = _read_lines_capped(detected_encoding)
                except UnicodeDecodeError:
                    all_lines, hit_limit = _read_lines_capped("utf-8")

                # "Total lines" when we stopped early is a lower bound — mark
                # the output so the model knows the file has more.
                total_lines = len(all_lines)

                if target_lines is not None:
                    display_lines = all_lines[:target_lines]
                    truncated = hit_limit or total_lines > target_lines
                else:
                    display_lines = all_lines
                    truncated = hit_limit

                # Format with line numbers
                output_lines = [
                    f"File: {resolved} ({total_lines} lines, {format_size(file_size)})"
                ]
                if detected_encoding != "utf-8":
                    output_lines.append(f"Encoding: {detected_encoding}")
                output_lines.append("")

                for i, line in enumerate(display_lines, 1):
                    output_lines.append(f"  {i:>5} | {line.rstrip()}")

                if truncated:
                    output_lines.append(
                        f"\n  ... (more lines/content available; call read_file with offset="
                        f"{sum(len(line) for line in display_lines)}, limit=8000, "
                        f"encoding='{detected_encoding}' to continue)"
                    )

                reads.note(resolved, seen)
                return "\n".join(output_lines)

            except PathAccessDenied as e:
                return e.refusal
            except ValueError as e:
                return str(e)
            except Exception as e:
                logger.error(f"Error reading file: {e}")
                return f"Error reading file: {e}"

        def _bookmark_impl(action: str, path: str, label: str) -> Union[str, dict]:
            try:
                index = mixin._bookmark_index()
                if action == "list":
                    if index:
                        bookmarks = index.list_bookmarks()
                    else:
                        bookmarks = [
                            {
                                "path": p,
                                "label": info.get("label", ""),
                                "category": info.get("category", ""),
                            }
                            for p, info in mixin._bookmarks.items()
                        ]

                    if not bookmarks:
                        return "No bookmarks saved yet. Use bookmark(action='add', path='...', label='...') to add one."

                    lines = ["Bookmarks:\n"]
                    for i, bm in enumerate(bookmarks, 1):
                        label_str = (
                            f' "{bm.get("label", "")}"' if bm.get("label") else ""
                        )
                        cat_str = (
                            f' [{bm.get("category", "")}]' if bm.get("category") else ""
                        )
                        lines.append(f"  {i}.{label_str} -> {bm['path']}{cat_str}")
                    return "\n".join(lines)

                elif action == "add":
                    if not path:
                        return "Error: 'path' is required when adding a bookmark."

                    resolved = mixin._validate_path(path)
                    if not resolved.exists():
                        return f"Error: Path does not exist: {resolved}"

                    path_str = str(resolved)

                    if index:
                        # Auto-categorize
                        category = "directory" if resolved.is_dir() else "file"
                        index.add_bookmark(path_str, label=label, category=category)
                    else:
                        mixin._bookmarks[path_str] = {
                            "label": label or "",
                            "category": "",
                        }

                    label_msg = f' as "{label}"' if label else ""
                    return f"Bookmarked{label_msg}: {path_str}"

                elif action == "remove":
                    if not path:
                        return "Error: 'path' is required when removing a bookmark."

                    resolved = mixin._validate_path(path)
                    path_str = str(resolved)

                    if index:
                        removed = index.remove_bookmark(path_str)
                    else:
                        removed = path_str in mixin._bookmarks
                        mixin._bookmarks.pop(path_str, None)

                    if removed:
                        return f"Bookmark removed: {path_str}"
                    else:
                        return f"No bookmark found for: {path_str}"

                else:
                    return f"Error: Unknown action '{action}'. Use 'add', 'remove', or 'list'."

            except FileIndexUnavailableError as e:
                return str(e)
            except PathAccessDenied as e:
                return e.refusal
            except ValueError as e:
                return str(e)
            except Exception as e:
                logger.error(f"Error managing bookmarks: {e}")
                return f"Error managing bookmarks: {e}"

        @tool(atomic=True)
        def bookmark(
            action: str = None,
            path: str = None,
            label: str = None,
        ) -> Union[str, dict]:
            """Save, list, or remove bookmarks for frequently accessed files and directories.

            Bookmarks persist across sessions in the file system index.
            Use 'add' with a path and optional label to save a bookmark.
            Use 'remove' with a path to delete a bookmark.
            Use 'list' to see all saved bookmarks.

            Args:
                action: add, remove, or list (default: list when no path is given)
                path: File or directory path to bookmark (required for add/remove)
                label: Human-friendly name for the bookmark (optional, for add)
            """
            if action is None and path:
                # Listing would drop the path the caller plainly meant to act on.
                return {
                    "status": "error",
                    "error": (
                        f"bookmark got a path ({path}) but no action. Call it again "
                        "with action='add' to save it or action='remove' to delete it."
                    ),
                }
            result = _bookmark_impl(action or "list", path, label)
            notice = _take_rebuild_notice(mixin, mixin._fs_index)
            if isinstance(result, dict):
                return {**result, "error": notice + result["error"]}
            return notice + result

        # --- Helper functions (not tools, not decorated) ---

        def _parse_size_range(size_range: str) -> tuple:
            """Parse size range string like '>10MB', '<1KB', '1MB-100MB'."""
            if not size_range:
                return None, None

            def _parse_size_value(s: str) -> int:
                s = s.strip().upper()
                multipliers = {
                    "B": 1,
                    "KB": 1024,
                    "MB": 1024**2,
                    "GB": 1024**3,
                    "TB": 1024**4,
                }
                for suffix, mult in sorted(
                    multipliers.items(), key=lambda x: -len(x[0])
                ):
                    if s.endswith(suffix):
                        num = float(s[: -len(suffix)])
                        return int(num * mult)
                return int(s)

            s = size_range.strip()
            if s.startswith(">"):
                return _parse_size_value(s[1:]), None
            elif s.startswith("<"):
                return None, _parse_size_value(s[1:])
            elif "-" in s:
                parts = s.split("-", 1)
                return _parse_size_value(parts[0]), _parse_size_value(parts[1])
            return None, None

        def _parse_date_range(date_range: str) -> tuple:
            """Parse date range string like 'today', 'this-week', '>2026-01-01'."""
            if not date_range:
                return None, None

            now = datetime.datetime.now()
            s = date_range.strip().lower()

            if s == "today":
                start = now.replace(hour=0, minute=0, second=0, microsecond=0)
                return start.isoformat(), None
            elif s == "this-week":
                start = now - datetime.timedelta(days=now.weekday())
                start = start.replace(hour=0, minute=0, second=0, microsecond=0)
                return start.isoformat(), None
            elif s == "this-month":
                start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
                return start.isoformat(), None
            elif s.startswith(">"):
                return s[1:].strip(), None
            elif s.startswith("<"):
                return None, s[1:].strip()
            elif len(s) == 7:  # YYYY-MM format
                # Compared as text with full timestamps, so the bound needs a time
                # to take in the last day.
                return f"{s}-01", f"{s}-31T23:59:59.999999"
            return None, None

        def _get_search_roots(scope: str) -> list:
            """Get search root directories based on scope."""
            home = str(Path.home())
            workspace = self.workspace_roots()

            if scope == "cwd":
                return workspace
            elif scope == "home":
                return [home]
            elif scope == "everywhere":
                if sys.platform == "win32":
                    import string

                    return [
                        f"{d}:\\"
                        for d in string.ascii_uppercase
                        if Path(f"{d}:\\").exists()
                    ]
                return ["/"]
            elif scope == "smart":
                roots = list(workspace)
                common = [
                    documents_dir(Path(home)),
                    *(
                        Path(home) / folder
                        for folder in (
                            "Downloads",
                            "Desktop",
                            "Projects",
                            "Work",
                            "OneDrive",
                        )
                    ),
                ]
                for p in common:
                    if p.exists() and str(p) not in roots:
                        roots.append(str(p))
                return roots
            else:
                # Treat as a specific path, using the same workspace base as
                # the validation and indexed-result paths above.
                return [str(_resolve_target(scope, None, _workspace_default(self)))]

        def _sort_found(rows, sort_by):
            """Sort hits in place; relevance keeps the order they were found in."""
            if sort_by == "size":
                rows.sort(key=lambda r: r.get("size", 0), reverse=True)
            elif sort_by == "modified":
                # Index rows have no "modified" and already come newest first.
                rows.sort(key=lambda r: r.get("modified", 0), reverse=True)
            elif sort_by == "name":
                rows.sort(key=lambda r: Path(r.get("path", "")).name.lower())

        def _search_names(
            root,
            name_matches,
            results,
            seen,
            max_results,
            type_filters,
            min_size,
            max_size,
            min_date,
            max_date,
            budget,
            max_depth=10,
            guard=None,
        ):
            """Search for files by name, ignoring case and accents."""
            default_excludes = mixin._get_default_excludes()

            def _walk(current, depth):
                if depth > max_depth or len(results) >= max_results:
                    return
                try:
                    for entry in os.scandir(str(current)):
                        if len(results) >= max_results or budget.spend(current):
                            return
                        try:
                            name = entry.name
                            if name.startswith(".") or name in default_excludes:
                                continue

                            is_dir = entry.is_dir(follow_symlinks=False)

                            if name_matches(name):
                                st = entry.stat(follow_symlinks=False)

                                # Type filter
                                if type_filters and not is_dir:
                                    ext = Path(name).suffix.lower()
                                    if ext not in type_filters:
                                        continue

                                # Size filter
                                if not is_dir:
                                    if min_size and st.st_size < min_size:
                                        continue
                                    if max_size and st.st_size > max_size:
                                        continue

                                # Date filter
                                if min_date:
                                    mod_str = datetime.datetime.fromtimestamp(
                                        st.st_mtime
                                    ).isoformat()
                                    if mod_str < min_date:
                                        continue
                                if max_date:
                                    mod_str = datetime.datetime.fromtimestamp(
                                        st.st_mtime
                                    ).isoformat()
                                    if mod_str > max_date:
                                        continue

                                found = str(Path(entry.path).resolve())
                                # Roots overlap (cwd sits under home), so a file
                                # can be met twice.
                                if found not in seen:
                                    seen.add(found)
                                    results.append(
                                        {
                                            "path": found,
                                            "name": name,
                                            "size": st.st_size if not is_dir else 0,
                                            "modified": st.st_mtime,
                                            "is_dir": is_dir,
                                        }
                                    )

                            if (
                                is_dir
                                and name not in default_excludes
                                and not is_link(entry)
                                and not (guard and guard.blocks(entry.path))
                            ):
                                _walk(Path(entry.path), depth + 1)
                                if budget.truncated:
                                    return

                        except (PermissionError, OSError):
                            continue
                except (PermissionError, OSError):
                    return

            _walk(root, 0)

        def _search_content(
            root,
            query,
            results,
            seen,
            max_results,
            type_filters,
            min_size,
            max_size,
            _min_date,
            _max_date,
            budget,
            max_depth=8,
            skipped=None,
            guard=None,
        ):
            """Search inside file contents.

            Files the agent may not read are skipped without asking: one
            approval prompt per scanned file floods the user. *skipped* (a
            one-item list) counts them so the result can say so.
            """
            default_excludes = mixin._get_default_excludes()
            text_exts = {
                ".txt",
                ".md",
                ".py",
                ".js",
                ".ts",
                ".java",
                ".c",
                ".cpp",
                ".h",
                ".json",
                ".xml",
                ".yaml",
                ".yml",
                ".csv",
                ".log",
                ".ini",
                ".html",
                ".css",
                ".sql",
                ".sh",
                ".bat",
                ".toml",
                ".cfg",
                ".conf",
                ".rs",
                ".go",
                ".rb",
            }

            query_lower = query.lower()

            def _walk(current, depth):
                if depth > max_depth or len(results) >= max_results:
                    return
                try:
                    for entry in os.scandir(str(current)):
                        if len(results) >= max_results or budget.spend(current):
                            return
                        try:
                            name = entry.name
                            if name.startswith(".") or name in default_excludes:
                                continue

                            if entry.is_dir(follow_symlinks=False):
                                if not is_link(entry) and not (
                                    guard and guard.blocks(entry.path)
                                ):
                                    _walk(Path(entry.path), depth + 1)
                                    if budget.truncated:
                                        return
                            elif entry.is_file(follow_symlinks=False):
                                ext = Path(name).suffix.lower()

                                # Type filter
                                if type_filters:
                                    if ext not in type_filters:
                                        continue
                                elif ext not in text_exts:
                                    continue

                                st = entry.stat(follow_symlinks=False)

                                # Size filters
                                if min_size and st.st_size < min_size:
                                    continue
                                if max_size and st.st_size > max_size:
                                    continue

                                # Skip large files
                                if st.st_size > 10 * 1024 * 1024:  # 10MB
                                    continue

                                found = str(Path(entry.path).resolve())
                                if found in seen:
                                    continue
                                if not readable_entry(mixin, entry.path):
                                    if skipped is not None:
                                        skipped[0] += 1
                                    continue
                                try:
                                    with open(
                                        entry.path,
                                        "r",
                                        encoding="utf-8",
                                        errors="ignore",
                                    ) as f:
                                        for line_num, line in enumerate(f, 1):
                                            if query_lower in line.lower():
                                                seen.add(found)
                                                results.append(
                                                    {
                                                        "path": found,
                                                        "name": name,
                                                        "size": st.st_size,
                                                        "modified": st.st_mtime,
                                                        "is_dir": False,
                                                        "match_line": line.strip(),
                                                        "match_line_num": line_num,
                                                    }
                                                )
                                                break  # One match per file
                                except (OSError, UnicodeDecodeError) as exc:
                                    logger.debug(
                                        "Cannot search %s: %s", entry.path, exc
                                    )
                        except (PermissionError, OSError):
                            continue
                except (PermissionError, OSError):
                    return

            _walk(root, 0)

        def _read_tabular(path, ext, max_lines, mode):
            """Read CSV/TSV file with tabular formatting."""
            import csv

            delimiter = "\t" if ext == ".tsv" else ","

            try:
                with open(
                    path,
                    "r",
                    encoding="utf-8",
                    errors="replace",
                    newline="",
                ) as f:
                    reader = csv.reader(f, delimiter=delimiter)
                    rows = []
                    for i, row in enumerate(reader):
                        rows.append(row)
                        if mode == "preview" and i >= 10:
                            break
                        if max_lines > 0 and i >= max_lines:
                            break

                if not rows:
                    return f"Empty {ext} file: {path}"

                # Calculate column widths
                max_cols = max(len(r) for r in rows)
                col_widths = [0] * max_cols
                for row in rows[:50]:  # Use first 50 rows for width calc
                    for j, cell in enumerate(row):
                        col_widths[j] = max(col_widths[j], min(len(str(cell)), 30))

                lines = [f"File: {path} ({len(rows)} rows, {max_cols} columns)\n"]

                # Header row
                if rows:
                    header = rows[0]
                    header_str = " | ".join(
                        str(h)[:30].ljust(col_widths[j]) for j, h in enumerate(header)
                    )
                    lines.append(f"  {header_str}")
                    lines.append(
                        f"  {'-+-'.join('-' * w for w in col_widths[:len(header)])}"
                    )

                # Data rows
                for row in rows[1:]:
                    row_str = " | ".join(
                        str(c)[:30].ljust(col_widths[j]) for j, c in enumerate(row)
                    )
                    lines.append(f"  {row_str}")

                return "\n".join(lines)
            except Exception as e:
                return f"Error reading {ext} file: {e}"

        def _read_json(path, max_lines, mode):
            """Read JSON file with pretty printing."""
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)

                formatted = json.dumps(data, indent=2, ensure_ascii=False)
                json_lines = formatted.split("\n")

                total = len(json_lines)
                if mode == "preview":
                    json_lines = json_lines[:30]
                elif max_lines > 0:
                    json_lines = json_lines[:max_lines]

                output = [f"File: {path} (JSON, {total} lines)\n"]
                for i, line in enumerate(json_lines, 1):
                    output.append(f"  {i:>5} | {line}")

                if len(json_lines) < total:
                    output.append(f"\n  ... ({total - len(json_lines)} more lines)")

                return "\n".join(output)
            except json.JSONDecodeError as e:
                return f"Invalid JSON file: {e}"
            except Exception as e:
                return f"Error reading JSON file: {e}"

        def _read_pdf(path, mode):
            """Read PDF file."""
            try:
                import pypdf as _pdf
            except ImportError:
                return f"PDF reading requires pypdf. {missing_package_hint('pypdf')}"

            try:
                with open(path, "rb") as f:
                    reader = _pdf.PdfReader(f)
                    if reader.is_encrypted and not reader.decrypt(""):
                        return password_protected_message(path)
                    num_pages = len(reader.pages)

                    lines = [f"File: {path} (PDF, {num_pages} pages)"]

                    # Metadata
                    if reader.metadata:
                        if reader.metadata.title:
                            lines.append(f"  Title: {reader.metadata.title}")
                        if reader.metadata.author:
                            lines.append(f"  Author: {reader.metadata.author}")

                    lines.append("")

                    if mode == "preview":
                        # First page only
                        text = reader.pages[0].extract_text()
                        if text:
                            preview_lines = text.strip().split("\n")[:30]
                            lines.append("Page 1 preview:")
                            for pl in preview_lines:
                                lines.append(f"  {pl}")
                    else:
                        # All pages (up to reasonable limit)
                        max_pages = min(num_pages, 20)
                        for page_num in range(max_pages):
                            text = reader.pages[page_num].extract_text()
                            if text:
                                lines.append(f"--- Page {page_num + 1} ---")
                                for pl in text.strip().split("\n"):
                                    lines.append(f"  {pl}")
                                lines.append("")

                        if num_pages > max_pages:
                            lines.append(f"\n... ({num_pages - max_pages} more pages)")

                    return "\n".join(lines)
            except Exception as e:
                return f"Error reading PDF: {e}"
