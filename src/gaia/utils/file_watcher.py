# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
Generic file watching utilities for GAIA agents.

Provides FileChangeHandler and FileWatcher for monitoring directories
and responding to file system events with callbacks.

Also provides file hashing utilities for duplicate detection.

Example:
    from gaia.utils import FileChangeHandler, FileWatcher, compute_file_hash

    def on_new_file(path: str):
        print(f"New file: {path}")
        file_hash = compute_file_hash(path, allowed_dir="./data")
        print(f"Hash: {file_hash}")

    watcher = FileWatcher(
        directory="./data",
        on_created=on_new_file,
        extensions=[".pdf", ".txt"],
    )
    watcher.start()
"""

import hashlib
import logging
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Union

try:
    from watchdog.events import (
        DirModifiedEvent,
        FileSystemEvent,
        FileSystemEventHandler,
    )
    from watchdog.observers import Observer

    WATCHDOG_AVAILABLE = True
except ImportError:
    # Create dummy base class when watchdog is not available
    class FileSystemEventHandler:  # type: ignore[no-redef]
        """Dummy base class when watchdog is not installed."""

    class FileSystemEvent:  # type: ignore[no-redef]
        """Dummy event class when watchdog is not installed."""

        src_path: str = ""
        dest_path: str = ""
        is_directory: bool = False

    Observer = None
    DirModifiedEvent = None
    WATCHDOG_AVAILABLE = False

try:
    from watchdog.observers.api import BaseObserver
    from watchdog.observers.fsevents import FSEventsEmitter, FSEventsObserver
except ImportError:  # not macOS, or no watchdog
    FSEventsEmitter = None

logger = logging.getLogger(__name__)

# Type alias for event callbacks
EventCallback = Callable[[str], None]
MoveCallback = Callable[[str, str], None]  # (src_path, dest_path)
FilterCallback = Callable[[str], bool]

# Floor on how soon a still-changing file is checked again, so a zero
# debounce window cannot spin on stat.
_MIN_RECHECK_SECONDS = 0.05

# How many times a callback that hit a file still locked by its writer
# (PermissionError, e.g. an exclusive open on Windows) is retried, 1, 2 and 4
# windows (of at least a second) apart, before the change is given up on.
_MAX_LOCKED_RETRIES = 3

# How deep a folder rescan looks: the folder's own files, also any subfolder
# it has not seen before, or everything below it.
_RESCAN_FILES, _RESCAN_NEW_SUBDIRS, _RESCAN_ALL = 0, 1, 2

# Default chunk size for file hashing (64KB)
HASH_CHUNK_SIZE = 65536


def compute_file_hash(
    path: Union[str, Path],
    algorithm: str = "sha256",
    chunk_size: int = HASH_CHUNK_SIZE,
    allowed_dir: Optional[Union[str, Path]] = None,
) -> Optional[str]:
    """
    Compute a hash of a file's contents.

    Uses chunked reading to handle large files efficiently without
    loading the entire file into memory.

    Args:
        path: Path to the file to hash.
        algorithm: Hash algorithm to use (default: sha256).
                   Supports any algorithm from hashlib.
        chunk_size: Size of chunks to read at a time (default: 64KB).
        allowed_dir: Directory the file must be contained in. Required —
                     the containment check is not opt-in, so no caller can
                     hash a path outside the root it meant to scan.

    Returns:
        Hex-encoded hash string, or None if the file cannot be read or
        lies outside *allowed_dir*.

    Raises:
        ValueError: If *allowed_dir* is not supplied.

    Example:
        from gaia.utils import compute_file_hash

        # Check if file was already processed
        file_hash = compute_file_hash("intake_form.pdf", allowed_dir=watch_dir)
        if file_hash in processed_hashes:
            print("Already processed")
        else:
            process_file("intake_form.pdf")
            processed_hashes.add(file_hash)
    """
    # Outside the try: the handler below catches ValueError, which would
    # otherwise swallow this guard and return None.
    if allowed_dir is None:
        raise ValueError(
            "compute_file_hash() requires allowed_dir: the directory the file "
            "must be contained in. Pass the already-validated root you are "
            "scanning (e.g. str(self._watch_dir)). Omitting it leaves the hash "
            "target unconstrained, which is a path-traversal sink."
        )

    try:
        # Resolve to canonical absolute path
        file_path = os.path.realpath(str(path))

        # Containment is unconditional — allowed_dir is guaranteed non-None.
        real_base = os.path.realpath(str(allowed_dir))
        if not file_path.startswith(real_base + os.sep) and file_path != real_base:
            logger.warning("Path is outside allowed directory")
            return None

        if not os.path.isfile(file_path):
            return None

        hasher = hashlib.new(algorithm)
        with open(file_path, "rb") as f:
            while chunk := f.read(chunk_size):
                hasher.update(chunk)
        return hasher.hexdigest()
    except (OSError, IOError, ValueError) as e:
        logger.warning(f"Could not compute hash: {e}")
        return None


def compute_bytes_hash(
    data: bytes,
    algorithm: str = "sha256",
) -> str:
    """
    Compute a hash of bytes data.

    Useful when the file content is already loaded in memory.

    Args:
        data: Bytes to hash.
        algorithm: Hash algorithm to use (default: sha256).

    Returns:
        Hex-encoded hash string.

    Example:
        from gaia.utils import compute_bytes_hash

        with open("file.pdf", "rb") as f:
            content = f.read()
        file_hash = compute_bytes_hash(content)
    """
    hasher = hashlib.new(algorithm)
    hasher.update(data)
    return hasher.hexdigest()


class FileChangeHandler(FileSystemEventHandler):
    """
    Generic handler for file system events.

    A flexible, callback-based file system event handler that can be used
    with any agent or application. Supports:
    - Callbacks for created, modified, deleted, and moved events
    - File extension filtering
    - Custom filter predicates
    - Waiting until a file has settled before reporting it
    - Telemetry tracking

    Callbacks run on the handler's own dispatch thread, never on the observer's,
    so a slow callback (a reindex) cannot hold up event delivery. A created or
    modified file is reported once it has had no events for
    ``debounce_seconds`` and its size and modification time held still across
    that window, so a file still being written is not read half-finished. A
    burst of events for one file becomes one callback. Deletes and moves are
    reported in order as they arrive and cancel a pending report for the path.

    Example:
        from gaia.utils import FileChangeHandler
        from watchdog.observers import Observer

        def handle_new_file(path: str):
            print(f"Processing: {path}")

        handler = FileChangeHandler(
            on_created=handle_new_file,
            extensions=[".pdf", ".png", ".jpg"],
            debounce_seconds=2.0,
        )

        observer = Observer()
        observer.schedule(handler, "./intake_forms", recursive=False)
        observer.start()
    """

    # Default extensions for document processing
    DEFAULT_EXTENSIONS: List[str] = [
        ".pdf",
        ".txt",
        ".md",
        ".markdown",
        ".csv",
        ".json",
        ".py",
        ".js",
        ".ts",
        ".java",
        ".cpp",
        ".c",
        ".html",
        ".css",
        ".yaml",
        ".yml",
        ".xml",
        ".rst",
        ".log",
    ]

    def __init__(
        self,
        on_created: Optional[EventCallback] = None,
        on_modified: Optional[EventCallback] = None,
        on_deleted: Optional[EventCallback] = None,
        on_moved: Optional[MoveCallback] = None,
        extensions: Optional[List[str]] = None,
        filter_func: Optional[FilterCallback] = None,
        debounce_seconds: float = 2.0,
        ignore_directories: bool = True,
    ):
        """
        Initialize FileChangeHandler.

        Args:
            on_created: Callback for file creation. Receives file path.
            on_modified: Callback for file modification. Receives file path.
            on_deleted: Callback for file deletion. Receives file path.
            on_moved: Callback for file move/rename. Receives (src_path, dest_path).
            extensions: List of file extensions to watch (e.g., [".pdf", ".txt"]).
                       If None, uses DEFAULT_EXTENSIONS.
                       If empty list [], watches all files.
            filter_func: Custom filter function. If provided, called with file path
                        and should return True to process the event.
                        Takes precedence over extensions filter.
            debounce_seconds: How long a created or modified file must go
                without events, its size and mtime unchanged, before its
                callback runs.
            ignore_directories: If True, ignores directory events.

        Example:
            # Watch only PDFs and images
            handler = FileChangeHandler(
                on_created=process_file,
                extensions=[".pdf", ".png", ".jpg"],
            )

            # Watch all files with custom filter
            handler = FileChangeHandler(
                on_created=process_file,
                extensions=[],  # Watch all
                filter_func=lambda p: not p.startswith("."),  # Exclude hidden
            )
        """
        super().__init__()
        self._on_created = on_created
        self._on_modified = on_modified
        self._on_deleted = on_deleted
        self._on_moved = on_moved

        # Set up extensions filter
        if extensions is None:
            self._extensions: Set[str] = set(self.DEFAULT_EXTENSIONS)
        else:
            # Normalize extensions to lowercase with leading dot
            self._extensions = {
                ext.lower() if ext.startswith(".") else f".{ext.lower()}"
                for ext in extensions
            }

        self._filter_func = filter_func
        self._debounce_seconds = debounce_seconds
        self._ignore_directories = ignore_directories

        # Settle tracking: path -> [kind, due time, (size, mtime_ns) or None].
        # Guarded by _cond, which also wakes the dispatch thread.
        self._pending: Dict[str, list] = {}
        # Folders to rescan (path -> _RESCAN_* depth); new folders to rescan
        # again until their listing holds still (path -> [due time or None
        # while running, depth, listing]); the roots that may be rescanned
        # (real path -> recursive); and the real paths of the subfolders seen.
        # By _key(): each file's signature when last seen or reported, and
        # when last reported successfully. Guarded by _cond.
        self._rescans: Dict[str, int] = {}
        self._rechecks: Dict[str, list] = {}
        self._roots: Dict[str, bool] = {}
        self._dirs: Set[str] = set()
        self._known: Dict[str, tuple] = {}
        self._reported: Dict[str, tuple] = {}
        self._ready: deque = deque()
        self._cond = threading.Condition()
        self._dispatcher: Optional[threading.Thread] = None
        self._busy = False
        self._closed = False
        self._locked_retries: Dict[str, int] = {}

        # Telemetry
        self._telemetry: Dict[str, Any] = {
            "files_created": 0,
            "files_modified": 0,
            "files_deleted": 0,
            "files_moved": 0,
            "total_events": 0,
            "last_event_time": None,
        }

    def _should_process(self, file_path: str) -> bool:
        """Check if file should be processed based on filters."""
        # Custom filter takes precedence
        if self._filter_func is not None:
            return self._filter_func(file_path)

        # Empty extensions list means watch all files
        if not self._extensions:
            return True

        # Check extension
        file_lower = file_path.lower()
        return any(file_lower.endswith(ext) for ext in self._extensions)

    @staticmethod
    def _signature(file_path: str):
        try:
            st = os.stat(file_path)
        except FileNotFoundError:
            return None
        except OSError as e:
            logger.warning(
                f"Cannot check {file_path}, so it will not be reindexed: {e}"
            )
            return None
        return (st.st_size, st.st_mtime_ns)

    @staticmethod
    def _key(file_path: str) -> str:
        """One key per file however it is spelled (FSEvents reports real paths)."""
        return os.path.join(
            os.path.realpath(os.path.dirname(file_path)), os.path.basename(file_path)
        )

    def watch_root(self, directory: Union[str, Path], recursive: bool = False) -> None:
        """Record what ``directory`` holds now, so a folder event can be rescanned.

        Call it before the observer starts. Under load macOS drops per-file
        events and reports only that a folder changed; with a root recorded, the
        handler lists that folder and reports each new or changed file once,
        as if its own event had arrived. Folder events outside every recorded
        root are ignored.

        Raises:
            FileNotFoundError: If ``directory`` is not a directory.
        """
        root = os.path.realpath(directory)
        if not os.path.isdir(root):
            raise FileNotFoundError(f"Cannot watch {directory}: not a directory")
        depth = _RESCAN_ALL if recursive else _RESCAN_FILES
        logger.info("Scanning %s before watching it", directory)
        found, dirs = self._list_files(str(directory), depth, set())
        with self._cond:
            prefix = root + os.sep
            for key in [k for k in self._known if k.startswith(prefix)]:
                del self._known[key]
            self._dirs = {d for d in self._dirs if not d.startswith(prefix)}
            for key, (_path, signature) in found.items():
                self._known[key] = signature
            self._dirs.update(dirs)
            self._roots[root] = recursive

    def _list_files(self, directory: str, depth: int, known_dirs: Set[str]):
        """Watched files under ``directory`` to ``depth``, and the subfolders
        listed: ({key: (path, signature)}, {real path})."""
        found: Dict[str, tuple] = {}
        listed_dirs: Set[str] = set()
        folders = [(directory, depth)]
        while folders:
            folder, folder_depth = folders.pop()
            real = os.path.realpath(folder)
            try:
                with os.scandir(folder) as entries:
                    listed = list(entries)
            except FileNotFoundError:
                continue  # removed since its event; the deletes report that
            except OSError as e:
                logger.warning(
                    f"Cannot list {folder}, so changes in it may be missed: {e}"
                )
                continue
            listed_dirs.add(real)
            for entry in listed:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        child = os.path.join(real, entry.name)
                        if folder_depth == _RESCAN_ALL or (
                            folder_depth == _RESCAN_NEW_SUBDIRS
                            and child not in known_dirs
                        ):
                            # A new folder's files are all new, however deep.
                            folders.append((entry.path, _RESCAN_ALL))
                        continue
                    if not entry.is_file():
                        continue
                except OSError as e:
                    logger.warning(f"Cannot check {entry.path}: {e}")
                    continue
                if not self._should_process(entry.path):
                    continue
                signature = self._signature(entry.path)
                if signature is not None:
                    found[os.path.join(real, entry.name)] = (entry.path, signature)
        return found, listed_dirs

    def _request_rescan(self, directory: str, subdirs: bool) -> None:
        """Queue ``directory`` for a rescan on the dispatch thread."""
        real = os.path.realpath(directory)
        with self._cond:
            if self._closed:
                return
            for root, recursive in self._roots.items():
                if real == root or (recursive and real.startswith(root + os.sep)):
                    break
            else:
                return
            if not recursive:
                depth = _RESCAN_FILES
            elif subdirs:
                depth = _RESCAN_ALL
            else:
                depth = _RESCAN_NEW_SUBDIRS
            self._rescans[directory] = max(depth, self._rescans.get(directory, 0))
            self._ensure_dispatcher()
            self._cond.notify()

    def _rescan(self, directory: str, depth: int) -> None:
        """Report each file in ``directory`` that changed since it was last seen."""
        if not os.path.isdir(directory):
            with self._cond:
                self._rechecks.pop(directory, None)
            return  # removed since its event; the deletes report that
        with self._cond:
            known_dirs = set(self._dirs)
        found, dirs = self._list_files(directory, depth, known_dirs)
        with self._cond:
            if self._closed:
                return
            self._dirs.update(dirs)
            now = time.monotonic()
            due = now + self._debounce_seconds
            # A new folder may still be filling, and the events for what lands
            # in it later can be lost too, so look again once it holds still.
            listing = (frozenset((k, v[1]) for k, v in found.items()), frozenset(dirs))
            recheck = self._rechecks.get(directory)
            if recheck is not None and recheck[0] is None and recheck[2] == listing:
                del self._rechecks[directory]
            elif recheck is not None or depth == _RESCAN_ALL or dirs - known_dirs:
                self._rechecks[directory] = [
                    now + max(self._debounce_seconds, _MIN_RECHECK_SECONDS),
                    max(depth, recheck[1]) if recheck else depth,
                    listing,
                ]
            for key, (path, signature) in found.items():
                if path in self._pending:
                    continue  # its own event got through
                known = self._known.get(key)
                if known == signature:
                    continue
                kind = "created" if known is None else "modified"
                if (self._on_created if known is None else self._on_modified) is None:
                    self._known[key] = signature
                    continue
                logger.debug(f"Rescan of {directory} found {kind} {path}")
                self._pending[path] = [kind, due, signature]
            self._cond.notify()

    def _ensure_dispatcher(self) -> None:
        # Caller holds _cond.
        if self._dispatcher is None or not self._dispatcher.is_alive():
            self._dispatcher = threading.Thread(
                target=self._dispatch_loop, name="file-watch-dispatch", daemon=True
            )
            self._dispatcher.start()

    def _schedule_settle(self, kind: str, file_path: str) -> None:
        """Report ``file_path`` once it has stopped changing."""
        # stat outside the lock: a slow share must not stall the observer.
        signature = self._signature(file_path)
        with self._cond:
            if self._closed:
                return
            # A new change starts a fresh set of locked-file retries; they still
            # run out once the program holding the file stops changing it.
            self._locked_retries.pop(file_path, None)
            entry = self._pending.get(file_path)
            first_kind = entry[0] if entry else kind
            self._pending[file_path] = [
                first_kind,
                time.monotonic() + self._debounce_seconds,
                signature,
            ]
            self._ensure_dispatcher()
            self._cond.notify()

    def _schedule_now(self, *item) -> None:
        with self._cond:
            if self._closed:
                return
            self._ready.append(item)
            self._ensure_dispatcher()
            self._cond.notify()

    def _settle(self, checked: List[tuple], now: float) -> List[tuple]:
        """Decide which checked paths have settled. Caller holds ``_cond``."""
        settled = []
        for path, key, entry, current in checked:
            if self._pending.get(path) is not entry:
                continue  # a newer event restarted its window
            kind, _due, signature = entry
            if current is None:
                # Gone before it settled; its delete event reports that.
                del self._pending[path]
                logger.debug(f"File vanished before it settled: {path}")
            elif current != signature:
                # Still being written: wait another full window.
                entry[1] = now + max(self._debounce_seconds, _MIN_RECHECK_SECONDS)
                entry[2] = current
            elif self._reported.get(key) == current:
                # Already reported as it is now, e.g. found by a rescan first.
                del self._pending[path]
                logger.debug(f"Unchanged since last reported: {path}")
            else:
                del self._pending[path]
                self._known[key] = current
                settled.append((kind, path))
        return settled

    def _dispatch_loop(self) -> None:
        while True:
            try:
                if not self._dispatch_once():
                    return
            except Exception:
                # A bug here must not end dispatch silently on stderr; log it
                # and keep serving, after a pause so it cannot spin.
                logger.exception("File watcher dispatch failed; continuing")
                with self._cond:
                    self._busy = False
                    self._cond.notify_all()
                time.sleep(1.0)

    def _dispatch_once(self) -> bool:
        """Run one batch. False once the handler is closed."""
        with self._cond:
            while True:
                if self._closed:
                    return False
                now = time.monotonic()
                due = [(p, e) for p, e in self._pending.items() if e[1] <= now]
                for folder, recheck in self._rechecks.items():
                    if recheck[0] is not None and recheck[0] <= now:
                        recheck[0] = None
                        self._rescans[folder] = max(
                            recheck[1], self._rescans.get(folder, 0)
                        )
                if self._ready or due or self._rescans:
                    items = list(self._ready)
                    self._ready.clear()
                    rescans = dict(self._rescans)
                    self._rescans.clear()
                    self._busy = True
                    break
                dues = [e[1] for e in self._pending.values()] + [
                    r[0] for r in self._rechecks.values() if r[0] is not None
                ]
                if dues:
                    self._cond.wait(max(0.0, min(dues) - now))
                else:
                    self._cond.wait()
        try:
            for directory, depth in rescans.items():
                self._rescan(directory, depth)
            # stat outside the lock, as in _schedule_settle.
            checked = [(p, self._key(p), e, self._signature(p)) for p, e in due]
            with self._cond:
                items.extend(self._settle(checked, time.monotonic()))
            for item in items:
                if self._closed:
                    logger.info(
                        "File watcher closed; dropping %d unreported change(s)",
                        len(items) - items.index(item),
                    )
                    return False
                self._run_callback(*item)
        finally:
            with self._cond:
                self._busy = False
                self._cond.notify_all()
        return True

    def _run_callback(self, kind: str, *paths: str) -> None:
        callback = {
            "created": self._on_created,
            "modified": self._on_modified,
            "deleted": self._on_deleted,
            "moved": self._on_moved,
        }[kind]
        if callback is None:
            return
        logger.debug(f"File {kind}: {' -> '.join(paths)}")
        try:
            callback(*paths)
        except PermissionError:
            retry_kind = self._locked_retry_kind(kind, paths[-1])
            if retry_kind is None:
                logger.exception(f"Error in on_{kind} callback for {paths[0]}")
            elif not self._retry_locked(retry_kind, paths[-1]):
                logger.exception(
                    f"Gave up on {paths[-1]}: still locked by another program "
                    f"(or unreadable) after {_MAX_LOCKED_RETRIES} retries. Close "
                    f"the program using {os.path.basename(paths[-1])}, then save "
                    "it again so the change is picked up"
                )
            return
        except Exception:
            # Nothing above this thread can handle it; log the traceback.
            logger.exception(f"Error in on_{kind} callback for {paths[0]}")
            return
        key = self._key(paths[-1])
        with self._cond:
            self._locked_retries.pop(paths[-1], None)
            if kind != "deleted" and key in self._known:
                self._reported[key] = self._known[key]
        self._update_telemetry(f"files_{kind}")

    def _locked_retry_kind(self, kind: str, file_path: str) -> Optional[str]:
        """The event to report ``file_path`` again as, if its callback hit a lock.

        Editors save by renaming a temp file onto the document, so a locked
        move destination is retried as a modification of it.
        """
        if kind in ("created", "modified"):
            return kind
        if kind == "moved" and self._should_process(file_path):
            if self._on_modified is not None:
                return "modified"
            if self._on_created is not None:
                return "created"
        return None

    def _retry_locked(self, kind: str, file_path: str) -> bool:
        """Report ``file_path`` again after another window, a bounded number of
        times; its writer may still hold it open exclusively."""
        signature = self._signature(file_path)
        with self._cond:
            if self._closed:
                return True
            if file_path in self._pending:
                # A newer change is already queued and starts its own retries.
                return True
            tries = self._locked_retries.get(file_path, 0)
            if tries >= _MAX_LOCKED_RETRIES:
                self._locked_retries.pop(file_path, None)
                return False
            self._locked_retries[file_path] = tries + 1
            self._pending[file_path] = [
                kind,
                time.monotonic() + max(self._debounce_seconds, 1.0) * (2**tries),
                signature,
            ]
            self._cond.notify()
        logger.warning(
            f"{file_path} is locked by another program; retrying "
            f"({tries + 1}/{_MAX_LOCKED_RETRIES})"
        )
        return True

    def wait_idle(self, timeout: Optional[float] = None) -> bool:
        """Block until every reported event has been dispatched.

        Returns False if ``timeout`` passed first, for example while a file is
        still changing.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while (
                self._pending
                or self._ready
                or self._rescans
                or self._rechecks
                or self._busy
            ):
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return False
                self._cond.wait(remaining if remaining is not None else 0.5)
        return True

    def reopen(self) -> None:
        """Accept events again after :meth:`close`."""
        with self._cond:
            self._closed = False

    def close(self) -> None:
        """Stop the dispatch thread. Pending reports are dropped and logged."""
        with self._cond:
            self._closed = True
            dropped = len(self._pending) + len(self._ready)
            self._pending.clear()
            self._ready.clear()
            self._rescans.clear()
            self._rechecks.clear()
            self._cond.notify_all()
            dispatcher = self._dispatcher
        if dropped:
            logger.info(f"File watcher closed with {dropped} unreported change(s)")
        if dispatcher is not None and dispatcher is not threading.current_thread():
            dispatcher.join(timeout=5.0)

    def _update_telemetry(self, event_type: str) -> None:
        """Update telemetry statistics."""
        self._telemetry[event_type] += 1
        self._telemetry["total_events"] += 1
        self._telemetry["last_event_time"] = time.time()

        # Log telemetry periodically
        if self._telemetry["total_events"] % 10 == 0:
            logger.debug(
                f"File Watch Telemetry: "
                f"Created: {self._telemetry['files_created']}, "
                f"Modified: {self._telemetry['files_modified']}, "
                f"Deleted: {self._telemetry['files_deleted']}, "
                f"Moved: {self._telemetry['files_moved']}, "
                f"Total: {self._telemetry['total_events']}"
            )

    def on_created(self, event: FileSystemEvent) -> None:
        """Handle file creation."""
        if event.is_directory:
            # Its files' own events can be lost, so look inside.
            self._request_rescan(event.src_path, subdirs=True)
        if self._ignore_directories and event.is_directory:
            return
        if self._on_created and self._should_process(event.src_path):
            self._schedule_settle("created", event.src_path)

    def on_modified(self, event: FileSystemEvent) -> None:
        """Handle file modification."""
        if event.is_directory:
            # FSEvents may report only the folder for a file it dropped.
            self._request_rescan(
                event.src_path, subdirs=getattr(event, "rescan_subdirs", False)
            )
        if self._ignore_directories and event.is_directory:
            return
        if self._on_modified and self._should_process(event.src_path):
            self._schedule_settle("modified", event.src_path)

    def on_attrib(self, event: FileSystemEvent) -> None:
        """Treat Windows attribute events as file modifications.

        watchdog 7 emits some content-write notifications as attribute events
        on Windows.  They must follow the same settle path or edits can be
        silently lost when the watcher is busy.
        """
        self.on_modified(event)

    def _forget_dir(self, directory: str) -> None:
        real = os.path.realpath(directory)
        with self._cond:
            self._dirs = {
                d for d in self._dirs if d != real and not d.startswith(real + os.sep)
            }

    def on_deleted(self, event: FileSystemEvent) -> None:
        """Handle file deletion."""
        if event.is_directory:
            self._forget_dir(event.src_path)
        if self._ignore_directories and event.is_directory:
            return
        if self._should_process(event.src_path):
            if os.path.exists(event.src_path):
                # macOS reports a file replaced by rename as deleted; it is not.
                if self._on_modified or self._on_created:
                    self._schedule_settle(
                        "modified" if self._on_modified else "created",
                        event.src_path,
                    )
                return
            key = self._key(event.src_path)
            with self._cond:
                self._pending.pop(event.src_path, None)
                self._locked_retries.pop(event.src_path, None)
                self._known.pop(key, None)
                self._reported.pop(key, None)
            if self._on_deleted:
                self._schedule_now("deleted", event.src_path)

    def on_moved(self, event: FileSystemEvent) -> None:
        """Handle file move/rename."""
        src_path = event.src_path
        dest_path = getattr(event, "dest_path", None)
        if event.is_directory:
            self._forget_dir(src_path)
            if dest_path:
                self._request_rescan(dest_path, subdirs=True)
        if self._ignore_directories and event.is_directory:
            return

        src_key = self._key(src_path)
        with self._cond:
            self._known.pop(src_key, None)
            self._reported.pop(src_key, None)

        if self._on_moved and dest_path:
            # Process if either source or destination matches filter
            if self._should_process(src_path) or self._should_process(dest_path):
                dest_key = self._key(dest_path)
                dest_signature = self._signature(dest_path)
                with self._cond:
                    self._pending.pop(src_path, None)
                    self._locked_retries.pop(src_path, None)
                    # The move reports the destination; a rescan must not too.
                    if dest_signature is not None:
                        self._known[dest_key] = dest_signature
                self._schedule_now("moved", src_path, dest_path)

    @property
    def telemetry(self) -> Dict[str, Any]:
        """Get current telemetry statistics."""
        return self._telemetry.copy()

    def reset_telemetry(self) -> None:
        """Reset telemetry counters."""
        self._telemetry = {
            "files_created": 0,
            "files_modified": 0,
            "files_deleted": 0,
            "files_moved": 0,
            "total_events": 0,
            "last_event_time": None,
        }


if FSEventsEmitter is not None:

    class _RescanEvent(DirModifiedEvent):
        """A folder, subfolders included, whose file events may have been lost."""

        rescan_subdirs = True

    class _RescanningFSEventsEmitter(FSEventsEmitter):
        """Reports FSEvents' must-rescan and dropped-event flags as folder events.

        watchdog ignores kFSEventStreamEventFlagMustScanSubDirs and the
        user/kernel dropped flags, which macOS sets instead of per-file events
        when it falls behind, so without this the change is never seen.
        """

        def queue_events(self, timeout, events):
            for event in events:
                if getattr(event, "must_scan_subdirs", False):
                    self.queue_event(_RescanEvent(event.path))
                elif getattr(event, "is_user_dropped", False) or getattr(
                    event, "is_kernel_dropped", False
                ):
                    self.queue_event(_RescanEvent(os.path.realpath(self.watch.path)))
            super().queue_events(timeout, events)

    class _RescanningFSEventsObserver(FSEventsObserver):
        def __init__(self, **kwargs):
            BaseObserver.__init__(self, _RescanningFSEventsEmitter, **kwargs)


def start_observer(
    handler: FileChangeHandler, directory: Union[str, Path], recursive: bool = False
):
    """Watch ``directory`` with ``handler`` and return the started observer.

    Records the folder's files with :meth:`FileChangeHandler.watch_root` first,
    so a file whose own events macOS drops under load is still reported, and
    on macOS reports FSEvents' must-rescan signal, which watchdog ignores.

    Raises:
        ImportError: If watchdog is not installed.
        FileNotFoundError: If ``directory`` is not a directory.
    """
    if not WATCHDOG_AVAILABLE:
        raise ImportError(
            "File watching requires the 'watchdog' package.\n"
            "Install with: pip install 'watchdog>=2.1.0,<7'\n"
            "Or: uv pip install -e '.[dev]'"
        )
    handler.watch_root(directory, recursive=recursive)
    if FSEventsEmitter is not None and Observer is FSEventsObserver:
        observer = _RescanningFSEventsObserver()
    else:
        observer = Observer()
    observer.schedule(handler, str(directory), recursive=recursive)
    observer.start()
    return observer


class FileWatcher:
    """
    Convenience wrapper for watching a directory with FileChangeHandler.

    Combines Observer and FileChangeHandler for easy directory watching.
    Handles start/stop lifecycle and provides a clean API.

    Example:
        from gaia.utils import FileWatcher

        def process_intake(path: str):
            print(f"Processing intake form: {path}")

        watcher = FileWatcher(
            directory="./intake_forms",
            on_created=process_intake,
            extensions=[".pdf", ".png", ".jpg"],
        )

        watcher.start()
        # ... do work ...
        watcher.stop()

        # Or use as context manager:
        with FileWatcher("./data", on_created=process) as watcher:
            # watcher is running
            pass
        # watcher is stopped
    """

    def __init__(
        self,
        directory: Union[str, Path],
        on_created: Optional[EventCallback] = None,
        on_modified: Optional[EventCallback] = None,
        on_deleted: Optional[EventCallback] = None,
        on_moved: Optional[MoveCallback] = None,
        extensions: Optional[List[str]] = None,
        filter_func: Optional[FilterCallback] = None,
        debounce_seconds: float = 2.0,
        recursive: bool = False,
    ):
        """
        Initialize FileWatcher.

        Args:
            directory: Directory path to watch.
            on_created: Callback for file creation.
            on_modified: Callback for file modification.
            on_deleted: Callback for file deletion.
            on_moved: Callback for file move/rename.
            extensions: File extensions to watch. None uses defaults, [] watches all.
            filter_func: Custom filter predicate.
            debounce_seconds: Debounce time between processing same file.
            recursive: If True, watch subdirectories recursively.

        Raises:
            ImportError: If watchdog package is not installed.
            FileNotFoundError: If directory does not exist.
        """
        if not WATCHDOG_AVAILABLE:
            raise ImportError(
                "FileWatcher requires the 'watchdog' package.\n"
                "Install with: pip install 'watchdog>=2.1.0,<7'\n"
                "Or: uv pip install -e '.[dev]'"
            )

        self._directory = Path(directory)
        if not self._directory.exists():
            raise FileNotFoundError(f"Directory does not exist: {directory}")

        self._recursive = recursive
        self._observer: Optional[Observer] = None

        self._handler = FileChangeHandler(
            on_created=on_created,
            on_modified=on_modified,
            on_deleted=on_deleted,
            on_moved=on_moved,
            extensions=extensions,
            filter_func=filter_func,
            debounce_seconds=debounce_seconds,
        )

    def start(self) -> None:
        """
        Start watching the directory.

        Safe to call multiple times - will not start multiple observers.
        """
        if self._observer is not None:
            logger.warning("FileWatcher already running")
            return

        self._handler.reopen()
        self._observer = start_observer(
            self._handler, self._directory, recursive=self._recursive
        )
        logger.info(
            f"Started watching: {self._directory} " f"(recursive={self._recursive})"
        )

    def stop(self) -> None:
        """
        Stop watching the directory.

        Safe to call multiple times.
        """
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=5.0)
            self._observer = None
            self._handler.close()
            logger.info(f"Stopped watching: {self._directory}")

    @property
    def is_running(self) -> bool:
        """True if watcher is currently running."""
        return self._observer is not None and self._observer.is_alive()

    @property
    def directory(self) -> Path:
        """Directory being watched."""
        return self._directory

    @property
    def telemetry(self) -> Dict[str, Any]:
        """Get telemetry from the handler."""
        return self._handler.telemetry

    def __enter__(self) -> "FileWatcher":
        """Context manager entry - starts watching."""
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        """Context manager exit - stops watching."""
        self.stop()


def check_watchdog_available() -> bool:
    """Check if watchdog package is available."""
    return WATCHDOG_AVAILABLE


class FileWatcherMixin:
    """
    Mixin providing file watching capabilities for GAIA agents.

    Manages multiple FileWatcher instances with automatic cleanup.

    Example:
        from gaia import Agent, FileWatcherMixin

        class IntakeAgent(Agent, FileWatcherMixin):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)

                self.watch_directory(
                    "./intake_forms",
                    on_created=self._process_form,
                    extensions=[".pdf", ".png"],
                )

            def _process_form(self, path: str):
                print(f"Processing: {path}")
    """

    _watchers: List[FileWatcher]

    def watch_directory(
        self,
        directory: Union[str, Path],
        on_created: Optional[EventCallback] = None,
        on_modified: Optional[EventCallback] = None,
        on_deleted: Optional[EventCallback] = None,
        on_moved: Optional[MoveCallback] = None,
        extensions: Optional[List[str]] = None,
        filter_func: Optional[FilterCallback] = None,
        debounce_seconds: float = 2.0,
        recursive: bool = False,
        auto_start: bool = True,
    ) -> FileWatcher:
        """
        Watch a directory for file changes.

        Args:
            directory: Directory path to watch.
            on_created: Callback for file creation.
            on_modified: Callback for file modification.
            on_deleted: Callback for file deletion.
            on_moved: Callback for file move/rename.
            extensions: File extensions to watch. None uses defaults, [] watches all.
            filter_func: Custom filter predicate.
            debounce_seconds: Debounce time between processing same file.
            recursive: If True, watch subdirectories recursively.
            auto_start: If True, start watching immediately.

        Returns:
            The FileWatcher instance.

        Example:
            self.watch_directory(
                "./data",
                on_created=self.handle_new_file,
                extensions=[".pdf", ".txt"],
            )
        """
        # Initialize watchers list if needed
        if not hasattr(self, "_watchers"):
            self._watchers = []

        watcher = FileWatcher(
            directory=directory,
            on_created=on_created,
            on_modified=on_modified,
            on_deleted=on_deleted,
            on_moved=on_moved,
            extensions=extensions,
            filter_func=filter_func,
            debounce_seconds=debounce_seconds,
            recursive=recursive,
        )

        self._watchers.append(watcher)

        if auto_start:
            watcher.start()

        return watcher

    def stop_all_watchers(self) -> None:
        """Stop all file watchers."""
        if hasattr(self, "_watchers"):
            for watcher in self._watchers:
                watcher.stop()
            logger.info(f"Stopped {len(self._watchers)} file watcher(s)")

    @property
    def watchers(self) -> List[FileWatcher]:
        """List of active file watchers."""
        if not hasattr(self, "_watchers"):
            self._watchers = []
        return self._watchers

    @property
    def watching_directories(self) -> List[Path]:
        """List of directories being watched."""
        return [w.directory for w in self.watchers if w.is_running]

    @property
    def watcher_telemetry(self) -> Dict[str, Any]:
        """Combined telemetry from all watchers."""
        combined = {
            "files_created": 0,
            "files_modified": 0,
            "files_deleted": 0,
            "files_moved": 0,
            "total_events": 0,
            "watcher_count": len(self.watchers),
            "active_count": sum(1 for w in self.watchers if w.is_running),
        }
        for watcher in self.watchers:
            t = watcher.telemetry
            combined["files_created"] += t.get("files_created", 0)
            combined["files_modified"] += t.get("files_modified", 0)
            combined["files_deleted"] += t.get("files_deleted", 0)
            combined["files_moved"] += t.get("files_moved", 0)
            combined["total_events"] += t.get("total_events", 0)
        return combined
