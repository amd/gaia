# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Copies of the files a turn changes, so the turn can be undone.

Every agent tool that writes, edits, creates or deletes a file calls
:func:`before_change` first. While a turn is being recorded
(:func:`recording_turn`), the first call for each path saves the file as it
was — or notes that it did not exist — under
``<gaia_home>/snapshots/<session>/<turn>/``. When the turn ends, the state it
left each file in is saved too, so a later undo can tell whether someone has
changed the file since.

What a turn cannot account for — a shell command or a Python snippet that may
have written files on its own — is recorded with :func:`note_untracked`, and
the turn is reported as "undo may be incomplete". Work noted as read-only is
kept in the record but does not mark the turn. A script that may write gets
the folders its code names copied first (:func:`watch_script_folders`), so the
files it moves or renames there come back on undo.

A restore is all or nothing: every file is checked before any is touched, and
a write that fails part-way puts back the files already restored.
"""

from __future__ import annotations

import contextlib
import contextvars
import difflib
import json
import logging
import os
import re
import shutil
import stat
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

from gaia.utils.file_lock import replace_retrying
from gaia.utils.hashing import sha256_file as _sha256_file

logger = logging.getLogger(__name__)

MANIFEST = "manifest.json"
MANIFEST_VERSION = 1
#: The answer a turn belongs to, when another process recorded the turn.
MESSAGE_LINK = "message.json"

#: A review diff longer than this is cut, and says so.
MAX_DIFF_CHARS = 200_000

#: Files larger than this are not read for a review diff.
MAX_DIFF_BYTES = 2 * 1024 * 1024

#: A turn's end state is copied only up to this size; larger files keep a checksum.
MAX_AFTER_COPY_BYTES = 8 * 1024 * 1024

_SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")

#: What :func:`new_turn_id` makes; a turn's folders sort in the order they ran.
TURN_ID_PATTERN = r"^\d{14}-[0-9a-f]{8}$"


class SnapshotError(RuntimeError):
    """A snapshot could not be taken, read, or restored exactly."""


class SnapshotNotFound(SnapshotError):
    """No saved changes exist for that turn (never recorded, or expired)."""


class SnapshotInProgress(SnapshotError):
    """The native recorder has started this turn but has not sealed its file list."""

    def __init__(self, paths: List[str]) -> None:
        super().__init__("The file list for this answer was not finished.")
        self.paths = paths


class RestoreConflict(SnapshotError):
    """A file changed after the turn, so undoing it would lose that change."""

    def __init__(self, message: str, conflicts: List[Dict[str, str]]):
        super().__init__(message)
        self.conflicts = conflicts


def snapshots_root() -> Path:
    """Where every session's snapshots live: ``<gaia_home>/snapshots``."""
    from gaia.config import gaia_home

    return gaia_home() / "snapshots"


def _check_id(kind: str, value: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID.match(value) or value in (".", ".."):
        raise SnapshotError(f"Invalid {kind} {value!r}.")
    return value


def new_turn_id() -> str:
    """A fresh turn id, starting with the time so turns sort by when they ran."""
    now = time.time_ns()
    second = time.strftime("%Y%m%d%H%M%S", time.localtime(now // 10**9))
    # Two short turns can start within one second.
    return f"{second}-{now // 1000 % 10**6:05x}{uuid.uuid4().hex[:3]}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    replace_retrying(tmp, path)


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total


def _missing_parents(path: Path) -> List[str]:
    """Ancestors of *path* that do not exist yet, outermost first."""
    missing: List[str] = []
    parent = path.parent
    while parent != parent.parent and not parent.exists():
        missing.append(str(parent))
        parent = parent.parent
    return list(reversed(missing))


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------

_ACTIVE: contextvars.ContextVar[Optional["TurnRecorder"]] = contextvars.ContextVar(
    "gaia_file_snapshot_turn", default=None
)


def _new_entry(target: Path, tool: Optional[str]) -> Dict[str, Any]:
    return {
        "path": str(target),
        "tool": tool,
        "existed": False,
        "before_blob": None,
        "before_sha256": None,
        "before_size": None,
        "mode": None,
        "created_dirs": [],
        "after_exists": None,
        "after_blob": None,
        "after_sha256": None,
    }


class TurnRecorder:
    """Records the prior state of every file one turn changes."""

    def __init__(self, session_id: str, turn_id: str, root: Path):
        self.session_id = _check_id("session id", session_id)
        self.turn_id = _check_id("turn id", turn_id)
        self.dir = root / session_id / turn_id
        self._lock = threading.Lock()
        self._manifest: Dict[str, Any] = {
            "version": MANIFEST_VERSION,
            "session_id": session_id,
            "turn_id": turn_id,
            "message_id": None,
            "started_at": _now_iso(),
            "finished_at": None,
            "restored_at": None,
            "files": [],
            "untracked": [],
        }
        self._index: Dict[str, Dict[str, Any]] = {}
        self._closed = False
        self._finished = False
        self._manifest_saved = False

    @property
    def has_changes(self) -> bool:
        return bool(self._manifest["files"] or _may_have_written(self._manifest))

    def _save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(self.dir / MANIFEST, self._manifest)
        self._manifest_saved = True

    def capture(self, path: os.PathLike | str, tool: Optional[str] = None) -> None:
        """Save *path* as it is now, unless this turn already saved it."""
        with self._lock:
            target = self._capture_locked(path, tool)
            if target is not None:
                self._save_or_raise(target)

    def capture_folder_files(self, paths: Iterable[str], tool: str) -> bool:
        """Save every file in *paths* before a script that may move them runs.

        All or none: when one file can't be copied (locked, unreadable), the
        copies already made for *paths* are dropped and False is returned. The
        copies of files still unchanged when the turn ends are dropped then.
        """
        with self._lock:
            added: List[Dict[str, Any]] = []
            try:
                for path in paths:
                    if self._capture_locked(path, tool, watched=True) is not None:
                        added.append(self._manifest["files"][-1])
            except SnapshotError as e:
                logger.warning("Undo won't cover a folder a script names: %s", e)
                for entry in added:
                    self._manifest["files"].remove(entry)
                    self._index.pop(os.path.normcase(entry["path"]), None)
                    if entry["before_blob"]:
                        (self.dir / "blobs" / entry["before_blob"]).unlink(
                            missing_ok=True
                        )
                return False
            if added:
                self._save_or_raise(Path(added[-1]["path"]))
            return True

    def note_created(self, created: Iterable[tuple], tool: str) -> None:
        """Record each ``(path, created_dirs)`` as new since a watched script ran."""
        with self._lock:
            last = None
            for path, created_dirs in created:
                target = Path(os.path.realpath(path))
                key = os.path.normcase(str(target))
                if self._closed or key in self._index:
                    continue
                entry = _new_entry(target, tool)
                entry["created_dirs"] = list(created_dirs)
                self._manifest["files"].append(entry)
                self._index[key] = entry
                last = target
            if last is not None:
                self._save_or_raise(last)

    def _save_or_raise(self, target: Path) -> None:
        try:
            self._save()
        except OSError as e:
            raise SnapshotError(
                f"Could not save the undo record for {target}, so it was left "
                f"unchanged: {e}. Check free space and permissions under "
                f"{self.dir.parent.parent}."
            ) from e

    def _capture_locked(
        self, path: os.PathLike | str, tool: Optional[str], watched: bool = False
    ) -> Optional[Path]:
        """Copy *path* into the turn; returns it when a new entry needs saving."""
        # realpath: one file reached through a link or a short name is one entry.
        target = Path(os.path.realpath(os.fspath(path)))
        key = os.path.normcase(str(target))
        if self._closed:
            self._note_late("late_write", str(target))
            return None
        if key in self._index:
            return None
        entry = _new_entry(target, tool)
        if watched:
            entry["watched"] = True
        try:
            if target.is_dir():
                raise SnapshotError(
                    f"{target} is a folder; only files can be saved for undo."
                )
            if target.exists():
                blob = f"{len(self._manifest['files']):04d}.before"
                (self.dir / "blobs").mkdir(parents=True, exist_ok=True)
                shutil.copyfile(target, self.dir / "blobs" / blob)
                entry.update(
                    existed=True,
                    before_blob=blob,
                    before_sha256=_sha256_file(self.dir / "blobs" / blob),
                    before_size=target.stat().st_size,
                    mode=stat.S_IMODE(target.stat().st_mode),
                )
            else:
                entry["created_dirs"] = _missing_parents(target)
        except OSError as e:
            raise SnapshotError(
                f"Could not save a copy of {target} before changing it, so "
                f"it was left unchanged: {e}. Check free space and "
                f"permissions under {self.dir.parent.parent}."
            ) from e
        self._manifest["files"].append(entry)
        self._index[key] = entry
        return target

    def note_untracked(
        self,
        kind: str,
        detail: str,
        paths: Optional[List[str]] = None,
        may_write: bool = True,
    ) -> None:
        """Record work done without a copy being saved.

        *may_write* False records work known not to have written files; it is
        saved with the turn but does not make undo incomplete.
        """
        with self._lock:
            if self._closed:
                if may_write:
                    self._note_late(kind, detail)
                return
            self._manifest["untracked"].append(
                {
                    "kind": kind,
                    "detail": detail[:500],
                    "paths": list(paths or []),
                    "may_write": may_write,
                }
            )
            if may_write:
                self._save()

    def _note_late(self, kind: str, detail: str) -> None:
        """A tool abandoned at its time limit wrote after the turn ended.

        Edits the manifest on disk, never the in-memory copy, so an undo that
        already happened is not forgotten.
        """
        path = self.dir / MANIFEST
        if not path.is_file():
            return
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["untracked"].append(
            {
                "kind": kind,
                "detail": f"after the turn ended: {detail[:480]}",
                "paths": [],
                "may_write": True,
            }
        )
        _write_json_atomic(path, manifest)

    def finish(self) -> None:
        """Save the state the turn left each file in; drop an empty turn.

        A call after one that succeeded does nothing: by then an undo may have
        been saved. One after a failure tries again.
        """
        with self._lock:
            if self._finished:
                return
            self._closed = True
            self._drop_unchanged_watched()
            # An earlier save marks the turn as pending on disk. Close it even
            # if every step is now omitted from the user's list of changes.
            if not self._manifest_saved and not self.has_changes:
                self._finished = True
                return
            (self.dir / "blobs").mkdir(parents=True, exist_ok=True)
            for i, entry in enumerate(self._manifest["files"]):
                target = Path(entry["path"])
                if target.is_file():
                    size = target.stat().st_size
                    blob = None
                    if size <= MAX_AFTER_COPY_BYTES:
                        blob = f"{i:04d}.after"
                        shutil.copyfile(target, self.dir / "blobs" / blob)
                    entry.update(
                        after_exists=True,
                        after_blob=blob,
                        after_size=size,
                        after_sha256=_sha256_file(
                            self.dir / "blobs" / blob if blob else target
                        ),
                    )
                else:
                    entry.update(
                        after_exists=False,
                        after_blob=None,
                        after_size=None,
                        after_sha256=None,
                    )
            self._manifest["finished_at"] = _now_iso()
            self._save()
            self._finished = True

    def _drop_unchanged_watched(self) -> None:
        """Forget the copies of watched files the turn left as they were."""
        kept = []
        for entry in self._manifest["files"]:
            if entry.get("watched") and _unchanged_since_copy(entry):
                (self.dir / "blobs" / entry["before_blob"]).unlink(missing_ok=True)
                continue
            kept.append(entry)
        self._manifest["files"] = kept

    def link_message(self, message_id: int) -> None:
        """Tie this turn to the assistant message that answered it."""
        with self._lock:
            if not self.has_changes:
                return
            self._manifest["message_id"] = message_id
            path = self.dir / MANIFEST
            if self._closed and path.is_file():
                # Re-read: a tool abandoned at its time limit may have noted a late write.
                manifest = json.loads(path.read_text(encoding="utf-8"))
                manifest["message_id"] = message_id
                _write_json_atomic(path, manifest)
                return
            self._save()


@contextlib.contextmanager
def recording_turn(
    session_id: str,
    turn_id: Optional[str] = None,
    root: Optional[Path] = None,
) -> Iterator[TurnRecorder]:
    """Record every file change made inside this block as one undoable turn.

    Tools reach the recorder through a context variable, so a tool body run on
    a worker thread sees it only when that thread copies this context (the
    agent's tool runner does).
    """
    turn_id = turn_id or new_turn_id()
    recorder = TurnRecorder(session_id, turn_id, root or snapshots_root())
    token = _ACTIVE.set(recorder)
    try:
        yield recorder
    finally:
        _ACTIVE.reset(token)
        try:
            recorder.finish()
        except OSError as e:
            raise SnapshotError(
                f"Could not save the end state of turn {turn_id}: {e}. Undo for "
                "this turn may refuse; check free space under "
                f"{recorder.dir.parent.parent}."
            ) from e


def before_change(path: os.PathLike | str, tool: Optional[str] = None) -> None:
    """Call before writing, replacing, creating or deleting *path*.

    Outside a recorded turn this does nothing. Inside one it raises
    :class:`SnapshotError` when the copy cannot be saved; the caller must
    then not make the change.
    """
    recorder = _ACTIVE.get()
    if recorder is not None:
        recorder.capture(path, tool)


def note_untracked(
    kind: str,
    detail: str,
    paths: Optional[List[str]] = None,
    may_write: bool = True,
) -> None:
    """Record work in the current turn that GAIA kept no copy for.

    Unless *may_write* is False, the turn's undo is marked as possibly
    incomplete.
    """
    recorder = _ACTIVE.get()
    if recorder is not None:
        recorder.note_untracked(kind, detail, paths, may_write)


#: A folder a script names is copied before the script runs only within these
#: bounds; past them what the script changes there stays untracked work.
MAX_WATCH_FILES = 1000
MAX_WATCH_BYTES = 128 * 1024 * 1024


@dataclass
class FolderWatch:
    """The folders a script names, as they were before it ran."""

    folders: List[str]
    files: set
    dirs: set
    tool: str


def _walk_folder(
    folder: str, max_files: Optional[int] = None, max_bytes: Optional[int] = None
) -> Optional[tuple]:
    """``(files, dirs, bytes)`` under *folder*, links not followed.

    None when the folder holds more than *max_files* files or *max_bytes*
    bytes, or a size can't be read; no limit when they are None.
    """
    files: List[str] = []
    dirs: List[str] = [folder]
    total = 0
    bounded = max_files is not None
    for current, dir_names, file_names in os.walk(folder):
        dir_names[:] = [
            d for d in dir_names if not os.path.islink(os.path.join(current, d))
        ]
        dirs.extend(os.path.join(current, d) for d in dir_names)
        for name in file_names:
            path = os.path.join(current, name)
            if os.path.islink(path):
                continue
            files.append(path)
            if not bounded:
                continue
            try:
                total += os.stat(path).st_size
            except OSError:
                return None
            if len(files) > max_files or total > max_bytes:
                return None
    return files, dirs, total


def watch_script_folders(folders: Iterable[str], tool: str) -> Optional[FolderWatch]:
    """Copy the files in *folders* so a script that moves or renames them can
    be undone. Call :func:`note_folder_changes` once the script has run.

    Folders are taken in order while together they stay within
    :data:`MAX_WATCH_FILES` / :data:`MAX_WATCH_BYTES`; one that doesn't fit, or
    has a file that can't be copied, is left out. Returns None outside a
    recorded turn or when no folder is watched.

    Raises:
        SnapshotError: the undo record could not be saved; the script must not run.
    """
    recorder = _ACTIVE.get()
    if recorder is None:
        return None
    watched: List[str] = []
    files: List[str] = []
    dirs: List[str] = []
    total = 0
    for folder in folders:
        folder = os.path.realpath(os.fspath(folder))
        if not os.path.isdir(folder):
            continue
        listing = _walk_folder(
            folder, MAX_WATCH_FILES - len(files), MAX_WATCH_BYTES - total
        )
        if listing is None:
            continue
        if not recorder.capture_folder_files(listing[0], tool):
            continue
        watched.append(folder)
        files += listing[0]
        dirs += listing[1]
        total += listing[2]
    if not watched:
        return None
    return FolderWatch(
        folders=watched,
        files={os.path.normcase(f) for f in files},
        dirs={os.path.normcase(d) for d in dirs},
        tool=tool,
    )


def note_folder_changes(watch: Optional[FolderWatch]) -> None:
    """Record the files that appeared in *watch*'s folders while the script ran."""
    recorder = _ACTIVE.get()
    if recorder is None or watch is None:
        return
    created = []
    for folder in watch.folders:
        files, _dirs, _size = _walk_folder(folder)
        for path in files:
            if os.path.normcase(path) in watch.files:
                continue
            new_dirs = []
            parent = os.path.dirname(path)
            while os.path.normcase(parent) not in watch.dirs:
                if os.path.dirname(parent) == parent:
                    raise SnapshotError(f"{path} is outside {folder}.")
                new_dirs.append(parent)
                parent = os.path.dirname(parent)
            created.append((path, list(reversed(new_dirs))))
    recorder.note_created(created, watch.tool)


def _unchanged_since_copy(entry: Dict[str, Any]) -> bool:
    """A copied file is still where it was, with the same bytes."""
    target = Path(entry["path"])
    try:
        if not entry["existed"] or not target.is_file():
            return False
        if target.stat().st_size != entry["before_size"]:
            return False
        return _sha256_file(target) == entry["before_sha256"]
    except OSError:
        return False


#: Tools that change nothing of the user's, which chats saved by gaiacpp up to
#: v0.28.2 still list. ``call_tool`` is a call that found no tool to run.
_CHANGED_NOTHING = frozenset("""
    browser_back browser_find browser_open browser_scroll browser_sessions
    browser_snapshot browser_tabs browser_wait_for_login call_tool
    clear_code_index delegate_task engineering_status env_inspect
    gaia_fix_status index_codebase index_document notify_desktop
    open_engineering_app open_url request_user_input reset_shell_session
    set_loop_state skill_status sleep summarize_document transcribe_audio unload_skill
    """.split())


def _may_have_written(manifest: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The turn's untracked work that may have changed files.

    Entries saved before ``may_write`` existed count as writes.
    """
    return [
        u
        for u in manifest.get("untracked", [])
        if u.get("may_write", True) and u.get("kind") not in _CHANGED_NOTHING
    ]


# ---------------------------------------------------------------------------
# Reading, reviewing, restoring
# ---------------------------------------------------------------------------


@dataclass
class _Turn:
    dir: Path
    manifest: Dict[str, Any]


def _turn_dir(session_id: str, turn_id: str, root: Optional[Path]) -> Path:
    return (
        (root or snapshots_root())
        / _check_id("session id", session_id)
        / _check_id("turn id", turn_id)
    )


def _load(session_id: str, turn_id: str, root: Optional[Path] = None) -> _Turn:
    turn_dir = _turn_dir(session_id, turn_id, root)
    path = turn_dir / MANIFEST
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise SnapshotNotFound(
            f"No saved changes for turn {turn_id} in session {session_id}; "
            "it may have been removed by the retention limit in Settings."
        ) from e
    except (OSError, ValueError) as e:
        raise SnapshotError(f"Cannot read {path}: {e}") from e
    if not isinstance(manifest, dict):
        raise SnapshotError(f"Invalid undo record in {path}.")
    if manifest.get("version") != MANIFEST_VERSION:
        raise SnapshotError(
            f"{path} was written by a different GAIA version "
            f"(format {manifest.get('version')!r}); it cannot be restored here."
        )
    link = turn_dir / MESSAGE_LINK
    if link.is_file():
        try:
            manifest["message_id"] = json.loads(link.read_text(encoding="utf-8"))[
                "message_id"
            ]
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise SnapshotError(f"Cannot read {link}: {e}") from e
    return _Turn(turn_dir, manifest)


def link_turn_message(
    session_id: str, turn_id: str, message_id: int, root: Optional[Path] = None
) -> bool:
    """Tie a turn another process recorded to the answer it belongs to.

    Saved beside the manifest, never in it, so it cannot overwrite that
    process's own save. Returns False when the turn changed nothing.
    """
    turn_dir = _turn_dir(session_id, turn_id, root)
    if not (turn_dir / MANIFEST).is_file():
        return False
    _write_json_atomic(turn_dir / MESSAGE_LINK, {"message_id": message_id})
    return True


def _temporary(entry: Dict[str, Any]) -> bool:
    """A leftover in GAIA's own temporary folder: undone if still there, never listed."""
    return entry.get("temporary") is True


def _temporary_paths(turn: _Turn) -> List[str]:
    return [f["path"] for f in turn.manifest["files"] if _temporary(f)]


def temporary_paths_for_turn(session_id: str, turn_id: str) -> List[str]:
    """Read just the finished native turn, before its answer gets a message id."""
    try:
        turn = _load(session_id, turn_id)
    except SnapshotNotFound:
        # Turns without recorded changes need not have a manifest.
        return []
    # Native marks temporary writes in the final save. An earlier manifest
    # survives if that save failed, but does not describe the delivered files.
    manifest = turn.manifest
    files = manifest.get("files")
    if (
        manifest.get("session_id") != session_id
        or manifest.get("turn_id") != turn_id
        or not isinstance(files, list)
        or any(
            not isinstance(f, dict)
            or not isinstance(f.get("path"), str)
            or not f["path"]
            or "\0" in f["path"]
            or not isinstance(f.get("temporary", False), bool)
            for f in files
        )
    ):
        raise SnapshotError("The file list for this answer is unreadable.")
    if "finished_at" in manifest and manifest["finished_at"] is None:
        raise SnapshotInProgress([f["path"] for f in files])
    finished = manifest.get("finished_at")
    if not isinstance(finished, str) or not finished.strip():
        raise SnapshotError("The file list has no valid completion time.")
    return _temporary_paths(turn)


def _change_kind(entry: Dict[str, Any]) -> str:
    after = entry.get("after_exists")
    if after is None:
        return "pending"
    if entry["existed"] and after:
        return (
            "unchanged" if entry["before_sha256"] == entry["after_sha256"] else "edited"
        )
    if entry["existed"]:
        return "deleted"
    return "created" if after else "unchanged"


def _original(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Offer the start of the turn only if a re-read moved the Undo baseline."""
    first = entry.get("turn_start")
    if first is None or (
        first["existed"] == entry["existed"]
        and first["before_sha256"] == entry["before_sha256"]
    ):
        return None
    # Paths and conflict checks always come from the same recorded file.
    return {
        **entry,
        **{
            key: first[key]
            for key in (
                "existed",
                "before_blob",
                "before_sha256",
                "before_size",
                "mode",
                "created_dirs",
            )
        },
    }


def _summary(turn: _Turn) -> Dict[str, Any]:
    m = turn.manifest
    changed = []
    for entry in m["files"]:
        if _temporary(entry):
            continue
        change = _change_kind(entry)
        item = {"path": entry["path"], "change": change, "tool": entry.get("tool")}
        original = _original(entry)
        if original is not None:
            item["turn_start"] = "restore" if original["existed"] else "remove"
            if change == "unchanged":
                item["change"] = _change_kind(original)
        if item["change"] != "unchanged":
            changed.append(item)
    return {
        "turn_id": m["turn_id"],
        "session_id": m["session_id"],
        "message_id": m.get("message_id"),
        "started_at": m["started_at"],
        "finished_at": m.get("finished_at"),
        "restored_at": m.get("restored_at"),
        "files": changed,
        "untracked": _may_have_written(m),
        "incomplete": bool(_may_have_written(m)),
    }


def list_turns(
    session_id: str,
    root: Optional[Path] = None,
    *,
    include_temporary_paths: bool = False,
) -> List[Dict[str, Any]]:
    """Every recorded turn, oldest first. Only internal callers joining other
    records need the paths excluded from the visible changes.
    """
    session_dir = (root or snapshots_root()) / _check_id("session id", session_id)
    if not session_dir.is_dir():
        return []
    turns = []
    for turn_dir in sorted(session_dir.iterdir()):
        if not (turn_dir / MANIFEST).is_file():
            continue
        turn = _load(session_id, turn_dir.name, root)
        summary = _summary(turn)
        if include_temporary_paths:
            summary["temporary_paths"] = _temporary_paths(turn)
        turns.append(summary)
    return turns


def _read_blob(turn: _Turn, blob: Optional[str]) -> bytes:
    if blob is None:
        return b""
    return (turn.dir / "blobs" / blob).read_bytes()


def _as_text(data: bytes) -> Optional[str]:
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def diff_turn(
    session_id: str, turn_id: str, root: Optional[Path] = None
) -> List[Dict[str, Any]]:
    """The change the turn made to each file, as a unified diff."""
    turn = _load(session_id, turn_id, root)
    out = []
    for entry in turn.manifest["files"]:
        kind = _change_kind(entry)
        if kind == "unchanged" or _temporary(entry):
            continue
        item: Dict[str, Any] = {
            "path": entry["path"],
            "change": kind,
            "binary": False,
            "too_large": False,
            "truncated": False,
            "unified": "",
            "before_size": entry.get("before_size") or 0,
            "after_size": entry.get("after_size") or 0,
        }
        uncopied = entry.get("after_exists") and not entry.get("after_blob")
        if uncopied or max(item["before_size"], item["after_size"]) > MAX_DIFF_BYTES:
            item["too_large"] = True
            out.append(item)
            continue
        before = _read_blob(turn, entry.get("before_blob"))
        after = _read_blob(turn, entry.get("after_blob"))
        before_text, after_text = _as_text(before), _as_text(after)
        if before_text is None or after_text is None:
            item["binary"] = True
        else:
            name = Path(entry["path"]).name
            unified = _unified_diff(
                before_text,
                after_text,
                f"a/{name}" if entry["existed"] else "/dev/null",
                f"b/{name}" if entry.get("after_exists") else "/dev/null",
            )
            if len(unified) > MAX_DIFF_CHARS:
                unified = unified[:MAX_DIFF_CHARS]
                item["truncated"] = True
            item["unified"] = unified
        out.append(item)
    return out


def _current_matches_after(entry: Dict[str, Any]) -> Optional[str]:
    """Why the file is no longer as the turn left it, or None when it is."""
    target = Path(entry["path"])
    if entry.get("after_exists"):
        if not target.is_file():
            return "deleted after this turn"
        if _sha256_file(target) != entry["after_sha256"]:
            return "changed after this turn"
    elif target.exists():
        return "created again after this turn"
    return None


def _restore_file(target: Path, source: Path, mode: Optional[int]) -> None:
    """Replace *target* with a copy of *source* in one atomic rename."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.gaia-undo-{uuid.uuid4().hex[:8]}")
    try:
        shutil.copyfile(source, tmp)
        if mode is not None:
            os.chmod(tmp, mode)
        replace_retrying(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


@dataclass
class _Step:
    """Put one file back: copy *source* over it, or remove it when None."""

    path: str
    source: Optional[Path]
    sha256: Optional[str]
    mode: Optional[int]
    created_dirs: List[str]

    @classmethod
    def before(cls, turn: _Turn, entry: Dict[str, Any]) -> "_Step":
        """The state *entry*'s file had before *turn*."""
        existed = entry["existed"]
        return cls(
            path=entry["path"],
            source=turn.dir / "blobs" / entry["before_blob"] if existed else None,
            sha256=entry["before_sha256"] if existed else None,
            mode=entry.get("mode"),
            created_dirs=list(entry.get("created_dirs") or []),
        )


def _reviewed_blobs(entry: Dict[str, Any]) -> List[str]:
    """Saved versions someone else left while the turn ran, latest first."""
    if "turn_start" not in entry:
        return []
    blobs = [entry.get("before_blob"), *reversed(entry.get("earlier_blobs") or [])]
    return [b for b in blobs if b]


def _keep_others(others: List[tuple], turn: _Turn) -> List[str]:
    """Save each version this undo does not put back; return the copies.

    *others* is (target, source file, SHA-256 being put back). The copies stay
    with *turn*'s snapshots, so the same limits delete them.
    """
    folder = turn.dir / "kept"
    shutil.rmtree(folder, ignore_errors=True)  # from an undo that failed
    kept, seen = [], set()
    for path, source, restored_sha in others:
        target = Path(path)
        try:
            sha = _sha256_file(source)
            if sha == restored_sha or (path, sha) in seen:
                continue
            seen.add((path, sha))
            folder.mkdir(exist_ok=True)
            copy, n = folder / target.name, 1
            while copy.exists():
                n += 1
                copy = folder / f"{target.stem} ({n}){target.suffix}"
            shutil.copyfile(source, copy)
        except OSError as e:
            raise SnapshotError(
                f"Could not save the other version of {target} ({e}). "
                "Nothing was restored."
            ) from e
        kept.append(str(copy))
    return kept


def _on_disk(entry: Dict[str, Any]) -> List[tuple]:
    """The file a forced undo replaces: it may hold edits no turn recorded."""
    path = Path(entry["path"])
    return [(entry["path"], path, entry["before_sha256"])] if path.is_file() else []


def _check_copies(steps: List[_Step]) -> None:
    """Every saved copy must be intact before any file is touched."""
    for step in steps:
        if step.source is None:
            continue
        try:
            intact = _sha256_file(step.source) == step.sha256
        except OSError as e:
            raise SnapshotError(
                f"The saved copy of {step.path} is missing ({e}); nothing "
                "was restored."
            ) from e
        if not intact:
            raise SnapshotError(
                f"The saved copy of {step.path} is damaged (checksum "
                "mismatch); nothing was restored."
            )


def _raise_conflicts(checks: List[tuple], since: str) -> None:
    conflicts = [{"path": path, "reason": why} for path, why in checks if why]
    if not conflicts:
        return
    names = ", ".join(c["path"] for c in conflicts[:5])
    more = f" and {len(conflicts) - 5} more" if len(conflicts) > 5 else ""
    raise RestoreConflict(
        f"{len(conflicts)} file(s) changed after {since}: {names}{more}. "
        "Undoing it would overwrite those changes. Nothing was restored.",
        conflicts,
    )


def _apply(
    steps: List[_Step], rollback_dir: Path, extra_dirs: Iterable[str] = ()
) -> List[str]:
    """Write every step, or none: a failure puts back the files already written.

    Returns the folders a removed file's turn created (plus *extra_dirs*) that
    could not be removed because something else is in them.
    """
    # Copy what is on disk now, so a failure part-way can be rolled back.
    shutil.rmtree(rollback_dir, ignore_errors=True)
    rollback_dir.mkdir(parents=True)
    rollback: List[tuple] = []
    try:
        for i, step in enumerate(steps):
            target = Path(step.path)
            saved = None
            if target.is_file():
                saved = rollback_dir / f"{i:04d}"
                shutil.copyfile(target, saved)
            rollback.append((target, saved, step))
    except OSError as e:
        shutil.rmtree(rollback_dir, ignore_errors=True)
        raise SnapshotError(
            f"Could not keep a safety copy of {target} before undoing ({e}); "
            "nothing was restored."
        ) from e

    done: List[tuple] = []
    failing: Optional[Path] = None
    try:
        for target, saved, step in rollback:
            failing = target
            # Counted as done before the write, so a failed write is rolled back too.
            done.append((target, saved, step))
            if step.source is not None:
                _restore_file(target, step.source, step.mode)
                if _sha256_file(target) != step.sha256:
                    raise SnapshotError(
                        f"{target} does not match its saved copy after writing it"
                    )
            elif target.exists():
                target.unlink()
    except (OSError, SnapshotError) as e:
        failed_back = []
        for target, saved, step in reversed(done):
            try:
                if saved is None:
                    target.unlink(missing_ok=True)
                else:
                    _restore_file(target, saved, step.mode)
            except OSError as back_err:
                failed_back.append(f"{target} ({back_err})")
        if failed_back:
            raise SnapshotError(
                f"Undo failed on {failing}: {e}. Putting the files back as they "
                "were before the undo also failed for: "
                + "; ".join(failed_back)
                + f". Copies of them are in {rollback_dir}."
            ) from e
        shutil.rmtree(rollback_dir, ignore_errors=True)
        raise SnapshotError(
            f"Undo failed on {failing}: {e}. Every file was put back as it was, "
            "so nothing changed."
        ) from e
    shutil.rmtree(rollback_dir, ignore_errors=True)

    kept_dirs = []
    created = {d for step in steps for d in step.created_dirs} | set(extra_dirs)
    for folder in sorted(created, key=lambda d: len(Path(d).parts), reverse=True):
        path = Path(folder)
        if not path.is_dir():
            continue
        try:
            path.rmdir()
        except OSError:
            kept_dirs.append(folder)
    return kept_dirs


def _folders_made_by(entries: Iterable[Dict[str, Any]]) -> set:
    return {d for e in entries for d in e.get("created_dirs") or []}


def restore_turn(
    session_id: str,
    turn_id: str,
    force: bool = False,
    root: Optional[Path] = None,
    *,
    original_paths: Iterable[str] = (),
) -> Dict[str, Any]:
    """Undo the turn, keeping mid-turn edits unless the user chose the original.

    The requested paths only select existing manifest entries. They are never
    used as filesystem destinations, even for a forced restore.

    Raises :class:`RestoreConflict` when a file changed after the turn (pass
    ``force`` to overwrite those changes) and :class:`SnapshotError` when the
    saved copies cannot reproduce the old files exactly. Nothing on disk is
    changed in either case.
    """
    turn = _load(session_id, turn_id, root)
    m = turn.manifest
    if m.get("restored_at"):
        raise SnapshotError(f"This turn was already undone at {m['restored_at']}.")
    if not m.get("finished_at"):
        raise SnapshotError(
            "This turn did not finish (GAIA stopped while it was running), so "
            "GAIA cannot tell which file states are the turn's own. Restore the "
            "files by hand from the copies in " + str(turn.dir / "blobs") + "."
        )

    requested = set(original_paths)
    entries = []
    leftovers = []
    others = []
    for entry in m["files"]:
        original = _original(entry)
        blobs = _reviewed_blobs(entry)
        if original is not None and original["before_blob"]:
            blobs.append(original["before_blob"])
        if entry["path"] in requested:
            if original is None:
                raise SnapshotError(
                    "No separate original for this file. Nothing was restored."
                )
            requested.remove(entry["path"])
            entry = original
        if _temporary(entry):
            if _change_kind(entry) != "unchanged" and not _current_matches_after(entry):
                leftovers.append(entry)
        elif _change_kind(entry) != "unchanged":
            entries.append(entry)
            others += [
                (entry["path"], turn.dir / "blobs" / b, entry["before_sha256"])
                for b in blobs
            ]
    if requested:
        raise SnapshotError(
            "A selected file is not in this turn. Nothing was restored."
        )
    steps = [_Step.before(turn, e) for e in entries + leftovers]
    _check_copies(steps)
    if not force:
        _raise_conflicts(
            [(e["path"], _current_matches_after(e)) for e in entries], "this turn"
        )
    else:
        others += [copy for e in entries for copy in _on_disk(e)]
    kept_copies = _keep_others(others, turn)
    kept_dirs = _apply(steps, turn.dir / "rollback")

    m["restored_at"] = _now_iso()
    _write_json_atomic(turn.dir / MANIFEST, m)
    return {
        "turn_id": turn_id,
        "restored": [e["path"] for e in entries if e["existed"]],
        "removed": [e["path"] for e in entries if not e["existed"]],
        "kept_folders": sorted(set(kept_dirs) - _folders_made_by(leftovers)),
        "kept_copies": kept_copies,
        "untracked": _may_have_written(m),
        "incomplete": bool(_may_have_written(m)),
    }


# ---------------------------------------------------------------------------
# The whole chat
# ---------------------------------------------------------------------------


def _live_turns(session_id: str, root: Optional[Path]) -> List[_Turn]:
    """The session's turns that were not undone, oldest first."""
    session_dir = (root or snapshots_root()) / _check_id("session id", session_id)
    if not session_dir.is_dir():
        return []
    turns = []
    for turn_dir in sorted(session_dir.iterdir()):
        if not (turn_dir / MANIFEST).is_file():
            continue
        turn = _load(session_id, turn_dir.name, root)
        if not turn.manifest.get("restored_at"):
            turns.append(turn)
    return turns


@dataclass
class _Span:
    """One file from its latest reviewed baseline through the last write."""

    first_turn: _Turn
    first: Dict[str, Any]
    last_turn: _Turn
    last: Dict[str, Any]
    message_ids: List[int]
    #: The file before the chat, when a re-read moved ``first`` past it.
    start_turn: Optional[_Turn] = None
    start: Optional[Dict[str, Any]] = None
    #: Saved versions someone else left along the way.
    reviewed: List[Path] = field(default_factory=list)
    #: No turn that changed it showed it to the person.
    temporary: bool = True

    @property
    def change(self) -> str:
        change = self._change_from(self.first)
        if change == "unchanged" and self.original is not None:
            return self._change_from(self.original)
        return change

    @property
    def original(self) -> Optional[Dict[str, Any]]:
        """The file before the chat, if that is not what Undo keeps by default."""
        start = self.start
        if start is None or (
            start["existed"] == self.first["existed"]
            and start["before_sha256"] == self.first["before_sha256"]
        ):
            return None
        return start

    def _change_from(self, first: Dict[str, Any]) -> str:
        existed, after = first["existed"], self.last.get("after_exists")
        if existed and after:
            same = first["before_sha256"] == self.last["after_sha256"]
            return "unchanged" if same else "edited"
        if existed:
            return "deleted"
        return "created" if after else "unchanged"

    def step(self, original: bool) -> tuple:
        """The entry this undo goes back to, and how."""
        if original:
            return self.start, _Step.before(self.start_turn, self.start)
        return self.first, _Step.before(self.first_turn, self.first)


def _spans(turns: List[_Turn], include_unchanged: bool = False) -> List[_Span]:
    spans: Dict[str, _Span] = {}
    for turn in turns:
        message_id = turn.manifest.get("message_id")
        for entry in turn.manifest["files"]:
            key = os.path.normcase(entry["path"])
            span = spans.get(key)
            # A re-read can establish a new user-owned version mid-turn.
            # Neither the chat diff nor Undo all may cross that boundary.
            original = _original(entry)
            began = original or entry
            if (
                span is not None
                and began["before_blob"]
                and began["before_sha256"] != span.last.get("after_sha256")
            ):  # someone else changed it between the two turns
                span.reviewed.append(turn.dir / "blobs" / began["before_blob"])
            if span is None or original is not None:
                before = span
                span = spans[key] = _Span(turn, entry, turn, entry, [])
                if before is not None:
                    span.start_turn = before.start_turn or before.first_turn
                    span.start = before.start or before.first
                    span.reviewed = before.reviewed
                    span.temporary = before.temporary
                elif original is not None:
                    span.start_turn, span.start = turn, original
            span.reviewed += [turn.dir / "blobs" / b for b in _reviewed_blobs(entry)]
            span.last_turn, span.last = turn, entry
            span.temporary = span.temporary and _temporary(entry)
            if message_id is not None and message_id not in span.message_ids:
                span.message_ids.append(message_id)
    if include_unchanged:
        return list(spans.values())
    return [s for s in spans.values() if s.change != "unchanged"]


def _newline_lines(text: str) -> list:
    """*text* split after each ``\\n`` only, keeping the ends, as git splits it.

    ``str.splitlines`` also breaks on form feeds and Unicode line separators,
    which would put a false "No newline" marker inside the diff.
    """
    return re.findall(r"[^\n]*\n|[^\n]+$", text)


def _unified_diff(before: str, after: str, fromfile: str, tofile: str) -> str:
    """A unified diff that marks a last line with no newline, as git does.

    ``difflib`` leaves that line unterminated, so it ran into the next one.
    """
    lines = []
    for line in difflib.unified_diff(
        _newline_lines(before),
        _newline_lines(after),
        fromfile=fromfile,
        tofile=tofile,
    ):
        lines.append(line)
        if not line.endswith("\n"):
            lines.append("\n\\ No newline at end of file\n")
    return "".join(lines)


def _count_lines(unified: str) -> tuple:
    added = removed = 0
    for line in unified.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return added, removed


def _span_diff(span: _Span) -> Dict[str, Any]:
    first, last = span.first, span.last
    item: Dict[str, Any] = {
        "path": first["path"],
        "change": span.change,
        "binary": False,
        "too_large": False,
        "truncated": False,
        "unified": "",
        "additions": None,
        "deletions": None,
        "before_size": first.get("before_size") or 0,
        "after_size": last.get("after_size") or 0,
        "message_ids": span.message_ids,
        "changed_since": _current_matches_after(last),
    }
    if span.original is not None:
        item["turn_start"] = "restore" if span.original["existed"] else "remove"
    uncopied = last.get("after_exists") and not last.get("after_blob")
    if uncopied or max(item["before_size"], item["after_size"]) > MAX_DIFF_BYTES:
        item["too_large"] = True
        return item
    before = _read_blob(span.first_turn, first.get("before_blob"))
    after = _read_blob(span.last_turn, last.get("after_blob"))
    before_text, after_text = _as_text(before), _as_text(after)
    if before_text is None or after_text is None:
        item["binary"] = True
        return item
    name = Path(first["path"]).name
    unified = _unified_diff(
        before_text,
        after_text,
        f"a/{name}" if first["existed"] else "/dev/null",
        f"b/{name}" if last.get("after_exists") else "/dev/null",
    )
    item["additions"], item["deletions"] = _count_lines(unified)
    if len(unified) > MAX_DIFF_CHARS:
        unified = unified[:MAX_DIFF_CHARS]
        item["truncated"] = True
    item["unified"] = unified
    return item


def session_changes(session_id: str, root: Optional[Path] = None) -> Dict[str, Any]:
    """Every file the chat changed, from before its first turn to after its last.

    Undone turns are left out. A turn still running is not counted yet and
    sets ``pending``.
    """
    turns = _live_turns(session_id, root)
    finished = [t for t in turns if t.manifest.get("finished_at")]
    files = [_span_diff(span) for span in _spans(finished) if not span.temporary]
    untracked = [u for t in finished for u in _may_have_written(t.manifest)]
    counted = [f for f in files if f["additions"] is not None]
    return {
        "files": files,
        "totals": {
            "files": len(files),
            "additions": sum(f["additions"] for f in counted),
            "deletions": sum(f["deletions"] for f in counted),
            "uncounted": len(files) - len(counted),
        },
        "turns": len(finished),
        "pending": len(finished) < len(turns),
        "untracked": untracked,
        "incomplete": bool(untracked),
    }


def restore_session(
    session_id: str,
    force: bool = False,
    root: Optional[Path] = None,
    *,
    original_paths: Iterable[str] = (),
) -> Dict[str, Any]:
    """Put every file the chat changed back as it was before its first turn.

    A version someone else left mid-turn stays, as in :func:`restore_turn`,
    except for *original_paths*. Whichever is passed over is saved.

    All or nothing, like :func:`restore_turn`: copies are checked, then a file
    changed outside GAIA since the chat last touched it is a conflict unless
    *force*, and a failure part-way puts every file back.
    """
    turns = _live_turns(session_id, root)
    if not turns:
        raise SnapshotError("This chat has no file changes left to undo.")
    unfinished = [t for t in turns if not t.manifest.get("finished_at")]
    if unfinished:
        raise SnapshotError(
            f"{len(unfinished)} turn(s) in this chat did not finish (GAIA "
            "stopped while they were running), so GAIA cannot tell which file "
            "states are the chat's own. Undo the finished turns one at a time, "
            "or restore the files by hand from "
            + str(unfinished[0].dir / "blobs")
            + "."
        )
    spans = [
        s
        for s in _spans(turns)
        if not s.temporary or not _current_matches_after(s.last)
    ]
    requested = set(original_paths)
    if requested - {s.first["path"] for s in spans if s.original is not None}:
        raise SnapshotError(
            "No separate original for a selected file. Nothing was restored."
        )
    targets, leftovers, steps, others = [], [], [], []
    for span in spans:
        entry, step = span.step(span.first["path"] in requested)
        steps.append(step)
        if span.temporary:
            leftovers.append(entry)
            continue
        targets.append(entry)
        sources = list(span.reviewed)
        if span.original is not None and span.original["before_blob"]:
            sources.append(span.start_turn.dir / "blobs" / span.original["before_blob"])
        others += [(entry["path"], s, entry["before_sha256"]) for s in sources]
    _check_copies(steps)
    if not force:
        _raise_conflicts(
            [(s.first["path"], _current_matches_after(s.last)) for s in spans],
            "this chat last changed them",
        )
    else:
        others += [copy for e in targets for copy in _on_disk(e)]
    kept_copies = _keep_others(others, turns[-1])
    session_dir = turns[0].dir.parent
    # A file made and then deleted within the chat leaves only its folders.
    leftover = [
        d
        for span in _spans(turns, include_unchanged=True)
        if span.change == "unchanged" and not span.first["existed"]
        for d in span.first.get("created_dirs") or []
    ]
    kept_dirs = _apply(steps, session_dir / "rollback", extra_dirs=leftover)

    restored_at = _now_iso()
    for turn in turns:
        turn.manifest["restored_at"] = restored_at
        _write_json_atomic(turn.dir / MANIFEST, turn.manifest)
    untracked = [u for t in turns for u in _may_have_written(t.manifest)]
    return {
        "turn_ids": [t.manifest["turn_id"] for t in turns],
        "restored": [e["path"] for e in targets if e["existed"]],
        "removed": [e["path"] for e in targets if not e["existed"]],
        "kept_folders": sorted(set(kept_dirs) - _folders_made_by(leftovers)),
        "kept_copies": kept_copies,
        "untracked": untracked,
        "incomplete": bool(untracked),
    }


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------


def usage(root: Optional[Path] = None) -> Dict[str, Any]:
    base = root or snapshots_root()
    turns = 0
    if base.is_dir():
        for session_dir in base.iterdir():
            if session_dir.is_dir():
                turns += sum(1 for t in session_dir.iterdir() if t.is_dir())
    return {
        "path": str(base),
        "bytes": _dir_size(base) if base.is_dir() else 0,
        "turns": turns,
    }


def _all_turn_dirs(base: Path) -> List[tuple]:
    out = []
    for session_dir in base.iterdir():
        if not session_dir.is_dir():
            continue
        for turn_dir in session_dir.iterdir():
            manifest = turn_dir / MANIFEST
            if manifest.is_file():
                out.append((manifest.stat().st_mtime, turn_dir))
    return sorted(out)


def _finished(turn_dir: Path) -> bool:
    try:
        manifest = json.loads((turn_dir / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise SnapshotError(f"Cannot read {turn_dir / MANIFEST}: {e}") from e
    return bool(manifest.get("finished_at"))


def prune(
    retention_days: int,
    max_bytes: int,
    root: Optional[Path] = None,
    keep: Optional[Path] = None,
) -> Dict[str, Any]:
    """Drop turns older than *retention_days*, then the oldest past *max_bytes*.

    *keep* (default: the newest turn) is never dropped by the size limit, so
    the latest turn stays undoable even when it alone is over the limit. Nor is
    a turn still running in another chat; a crashed one ages out by time.
    """
    base = root or snapshots_root()
    if not base.is_dir():
        return {"removed": 0, "bytes": 0}
    cutoff = time.time() - retention_days * 86400
    removed = 0
    turns = _all_turn_dirs(base)
    if keep is None and turns:
        keep = turns[-1][1]
    sizes = {d: _dir_size(d) for _, d in turns}
    total = sum(sizes.values())
    for mtime, turn_dir in turns:
        expired = mtime < cutoff
        over = total > max_bytes and turn_dir != keep and _finished(turn_dir)
        if not (expired or over):
            continue
        shutil.rmtree(turn_dir)
        total -= sizes[turn_dir]
        removed += 1
    for session_dir in base.iterdir():
        if session_dir.is_dir() and not any(session_dir.iterdir()):
            session_dir.rmdir()
    return {"removed": removed, "bytes": total}


def delete_session(session_id: str, root: Optional[Path] = None) -> None:
    """Remove every saved copy for a deleted chat."""
    session_dir = (root or snapshots_root()) / _check_id("session id", session_id)
    if session_dir.is_dir():
        shutil.rmtree(session_dir)
