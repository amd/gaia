# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Private ownership of one checked upload copy across Python and native indexing.

Only a negotiated local backend opts in. The sidecar reads the two versioned
views on a fresh read-only connection. It must recheck the exact grant and
session at use, independently of its ordinary workspace and tool checks.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import queue
import re
import secrets
import sqlite3
import stat
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, ContextManager

from gaia.home import runtime_home
from gaia.security import ALLOWED_PATHS_ENV
from gaia.utils.document_formats import (
    STRUCTURED_DOCUMENT_EXTENSIONS,
    TEXT_DOCUMENT_EXTENSIONS,
)
from gaia.utils.process_owner import current_owner, owner_is_gone

logger = logging.getLogger(__name__)

# These include Python-owned, revoked and busy files, across app processes.
_MAX_COPIES = 16
_MAX_BYTES = 128 * 1024 * 1024
_LIFETIME_SECONDS = 300
_FORMATS = TEXT_DOCUMENT_EXTENSIONS | STRUCTURED_DOCUMENT_EXTENSIONS

# A same-content upload can own the Python task (pending_id) even if its
# path or timestamp rules out native reuse (document_id). Only a positive
# settle gives a grant an expiry and makes it visible to the sidecar.
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS native_document_copies (
        revision INTEGER PRIMARY KEY AUTOINCREMENT, lease TEXT UNIQUE NOT NULL,
        issuer TEXT NOT NULL, owner TEXT NOT NULL,
        pending_id TEXT UNIQUE REFERENCES documents(id) ON DELETE SET NULL,
        document_id TEXT UNIQUE REFERENCES documents(id) ON DELETE SET NULL,
        filepath TEXT NOT NULL, file_hash TEXT NOT NULL, file_size INTEGER NOT NULL,
        file_mtime REAL NOT NULL, original_id TEXT NOT NULL,
        snapshot TEXT UNIQUE, snapshot_id TEXT NOT NULL,
        expires_at INTEGER, source_closed INTEGER NOT NULL DEFAULT 0
    )""",
    # An explicit reindex starts a new attempt even when the bytes, owner and
    # timestamps are unchanged. This includes reindexes by another process.
    """CREATE TRIGGER IF NOT EXISTS native_document_reindexed
        AFTER UPDATE OF file_hash, indexing_owner, indexed_at ON documents
        BEGIN
            UPDATE native_document_copies SET pending_id = NULL, document_id = NULL
                WHERE pending_id = OLD.id OR document_id = OLD.id;
        END""",
    # A chat can attach a document while it is being indexed (zero chunks)
    # or report a different positive count afterwards. Neither is a retry.
    """CREATE TRIGGER IF NOT EXISTS native_document_changed
        AFTER UPDATE OF filename, filepath, file_size, file_mtime, indexing_status,
                        chunk_count ON documents
        WHEN OLD.filename IS NOT NEW.filename OR OLD.filepath IS NOT NEW.filepath
          OR OLD.file_size IS NOT NEW.file_size OR OLD.file_mtime IS NOT NEW.file_mtime
          OR OLD.indexing_status IS NOT NEW.indexing_status
          OR (NEW.indexing_status = 'complete' AND COALESCE(NEW.chunk_count, 0) <= 0)
        BEGIN
            UPDATE native_document_copies SET document_id = NULL,
                pending_id = CASE WHEN OLD.indexing_status IS NEW.indexing_status THEN pending_id END
                WHERE pending_id = OLD.id OR document_id = OLD.id;
        END""",
    # Some writers of an existing library may not enable SQLite foreign keys.
    """CREATE TRIGGER IF NOT EXISTS native_document_deleted AFTER DELETE ON documents
        BEGIN
            UPDATE native_document_copies SET pending_id = NULL, document_id = NULL
                WHERE pending_id = OLD.id OR document_id = OLD.id;
        END""",
    """CREATE VIEW IF NOT EXISTS native_document_grants_v1 AS
        SELECT c.document_id, c.revision, c.lease, c.filepath, c.file_hash,
               c.file_size, c.file_mtime, c.original_id, c.expires_at,
               CASE WHEN NOT c.source_closed THEN c.snapshot END AS snapshot,
               CASE WHEN NOT c.source_closed THEN c.snapshot_id END AS snapshot_id
        FROM native_document_copies c JOIN documents d ON d.id = c.document_id
        WHERE c.expires_at > CAST(strftime('%s','now') AS INTEGER)
          AND d.filepath = c.filepath AND d.file_hash = c.file_hash
          AND d.file_size = c.file_size AND d.file_mtime = c.file_mtime
          AND d.indexing_status = 'complete' AND d.chunk_count > 0""",
    """CREATE VIEW IF NOT EXISTS native_document_sessions_v1 AS
        SELECT s.id AS session_id, g.document_id, g.filepath, g.revision
        FROM native_document_grants_v1 g
        JOIN session_documents a ON a.document_id = g.document_id
        JOIN sessions s ON s.id = a.session_id
        LEFT JOIN session_environment e ON e.session_id = s.id
        WHERE s.agent_type = 'gaia' AND s.kind = 'chat' AND s.private = 0
          AND (e.session_id IS NULL OR e.withheld = '[]')""",
)


@dataclass(frozen=True)
class PreparationGrant:
    """Backend-only reference. Never part of a document response or URL."""

    document_id: str
    revision: int
    lease: str = field(repr=False)


def _identity(info: os.stat_result) -> str:
    # File IDs on Windows need not fit in a signed SQLite integer.
    return f"{info.st_dev}:{info.st_ino}"


def _linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def preparation_directory() -> Path:
    """Private staging root, including when opened from a different app."""
    return runtime_home() / "document-preparations"


class DocumentWaitError(RuntimeError):
    """A safe, actionable reason to stop before sending an incomplete selection."""


class UploadChanged(ValueError):
    """The checked upload no longer matches the source used for indexing."""


class SnapshotLog(logging.LoggerAdapter):
    """Name the user file on just this upload's reader, including lazy log arguments."""

    def log(self, level, msg, *args, **kwargs):
        if self.isEnabledFor(level):
            from gaia.rag.sdk import name_file_for_user

            text = logging.LogRecord("", level, "", 0, msg, args, None).getMessage()
            if self.extra["path"].name in text:
                text = name_file_for_user(
                    text, str(self.extra["path"]), self.extra["name"]
                )
            # Reader exceptions can include the private path in the traceback.
            kwargs.pop("exc_info", None)
            self.logger.log(level, text, **kwargs)


def copy_upload(
    fd: int, destination: int, size: int | None = None, digest: str | None = None
) -> None:
    """Handle short writes. For reserved copies also enforce the byte limit and hash."""
    os.lseek(fd, 0, os.SEEK_SET)
    actual = hashlib.sha256() if digest is not None else None
    copied = 0
    while block := os.read(fd, 65536):
        copied += len(block)
        if size is not None and copied > size:
            break
        if actual:
            actual.update(block)
        view = memoryview(block)
        while view:
            written = os.write(destination, view)
            if not written:
                raise OSError("Could not finish copying the document.")
            view = view[written:]
    if (size is not None and size != copied) or (
        actual and actual.hexdigest() != digest
    ):
        raise UploadChanged("The document changed while being added. Add it again.")


@dataclass(repr=False)
class UploadSnapshot:
    """One reservation. Bind it and publish it only inside the status transaction."""

    manager: DocumentPreparations
    path: Path
    revision: int
    lease: str
    original: Path
    info: os.stat_result
    digest: str
    settled: asyncio.Event = field(default_factory=asyncio.Event, init=False)
    reindex: bool = field(default=False, init=False)
    _can_publish: bool = field(default=False, init=False)

    def reserve_task(self, conn: sqlite3.Connection, doc_id: str) -> None:
        """Link the task before the library row commits, without taking a busy row."""
        conn.execute(
            """UPDATE native_document_copies SET pending_id = ?
               WHERE revision = ? AND lease = ? AND expires_at IS NULL
                 AND file_hash = (SELECT file_hash FROM documents WHERE id = ?)
                 AND NOT EXISTS (SELECT 1 FROM native_document_copies WHERE pending_id = ?)""",
            (doc_id, self.revision, self.lease, doc_id, doc_id),
        )

    def claim_status(self, conn: sqlite3.Connection, doc_id: str) -> bool:
        """Check ownership before each status write clears the provisional links."""
        row = conn.execute(
            """SELECT document_id FROM native_document_copies
               WHERE revision = ? AND lease = ? AND pending_id = ? AND expires_at IS NULL""",
            (self.revision, self.lease, doc_id),
        ).fetchone()
        self._can_publish = row is not None and row["document_id"] == doc_id
        return row is not None

    def begin_reindex(self, conn: sqlite3.Connection, doc_id: str) -> None:
        """The file may have changed. Commit its new hash only with a successful read."""
        if not conn.execute(
            """UPDATE native_document_copies SET pending_id = ?, document_id = ?
               WHERE revision = ? AND lease = ? AND expires_at IS NULL""",
            (doc_id, doc_id, self.revision, self.lease),
        ).rowcount:
            raise UploadChanged("The document changed while being read. Retry it.")
        self.reindex = True

    def bind(self, conn: sqlite3.Connection, doc_id: str, status: str) -> None:
        if status == "indexing":
            self.reserve_task(conn, doc_id)
        elif not self._can_publish or not self.manager.enabled or not self.unchanged():
            return
        conn.execute(
            """UPDATE native_document_copies AS c
               SET document_id = ?, expires_at = CASE WHEN ? = 'complete'
                   THEN CAST(strftime('%s','now') AS INTEGER) + ? END
               WHERE revision = ? AND lease = ? AND expires_at IS NULL AND EXISTS (
                   SELECT 1 FROM documents d WHERE d.id = ?
                   AND d.filepath = c.filepath AND d.file_hash = c.file_hash
                   AND d.file_size = c.file_size AND d.file_mtime = c.file_mtime
                   AND (d.indexing_status = 'indexing' OR d.chunk_count > 0))""",
            (doc_id, status, _LIFETIME_SECONDS, self.revision, self.lease, doc_id),
        )

    def unchanged(self) -> bool:
        try:
            info = self.original.lstat()
            return (
                not _linked(info)
                and os.path.samestat(info, self.info)
                and info.st_mtime_ns == self.info.st_mtime_ns
                and info.st_size == self.info.st_size
            )
        except OSError:
            return False

    def finished(self) -> None:
        """Run after commit or on any failure, even cancellation before task start."""
        try:
            self.manager.finish_upload(self.revision, self.lease)
        finally:
            self.manager.pending.pop(self.revision, None)
            self.settled.set()


class DocumentPreparations:
    """The app's bounded ledger. Nothing is created until an eligible upload."""

    def __init__(
        self,
        transaction: Callable[[], ContextManager[sqlite3.Connection]],
        ready: Callable[[PreparationGrant], None],
        host: str = "",
    ):
        if host and not re.fullmatch("[0-9a-f]{32}", host):
            raise ValueError("Invalid preparation host.")
        self._host = host
        self._transaction = transaction
        self._ready = ready
        self._issuer = secrets.token_hex(16)
        self.pending: dict[int, UploadSnapshot] = {}
        self._root = preparation_directory()
        self._initialized = False
        self._closed = False
        self.enabled = True
        self.cleanup_pending = False

    def _private_directory(self) -> bool:
        info = self._root.lstat()
        return (
            stat.S_ISDIR(info.st_mode)
            and not _linked(info)
            and self._root.resolve(strict=True) == self._root
            and (os.name == "nt" or not info.st_mode & 0o077)
        )

    @staticmethod
    def _at_capacity(conn: sqlite3.Connection, size: int) -> bool:
        # An expiry notice without a file no longer consumes a staging slot.
        count, used = conn.execute(
            """SELECT COUNT(*), COALESCE(SUM(CASE WHEN snapshot IS NOT NULL
               THEN file_size END), 0) FROM native_document_copies
               WHERE expires_at IS NULL OR expires_at > 0 OR snapshot IS NOT NULL"""
        ).fetchone()
        return count >= _MAX_COPIES or used + size > _MAX_BYTES

    def reindex_blocked(self, doc_id: str, *, copy_size: int | None = None) -> bool:
        """Protect a live grant or a pending read while the queue is full.

        Omit copy_size when the dispatcher already denied a slot. A document
        without a grant keeps its ordinary Python reindex in either case.
        """
        if copy_size is not None and copy_size > _MAX_BYTES:
            return False
        with self._transaction() as conn:
            # A fresh process can see a full library on its first upload.
            return (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'view' AND name = 'native_document_grants_v1'"
                ).fetchone()
                is not None
                and (copy_size is None or self._at_capacity(conn, copy_size))
                and conn.execute(
                    """SELECT 1 FROM native_document_grants_v1 WHERE document_id = ?
                       UNION ALL SELECT 1 FROM native_document_copies
                       WHERE pending_id = ? AND expires_at IS NULL""",
                    (doc_id, doc_id),
                ).fetchone()
                is not None
            )

    def stage(
        self, fd: int, path: Path, info: os.stat_result, digest: str
    ) -> UploadSnapshot | None:
        """Use the upload's checked descriptor, never a caller-specified copy path."""
        if (
            not self.enabled
            # Leave custom agent scopes and nonlocal files to the guarded tool.
            or ALLOWED_PATHS_ENV in os.environ
            or not path.is_absolute()
            or path.drive.startswith("\\\\")
            or path.suffix.lower() not in _FORMATS
            or not 0 < info.st_size <= _MAX_BYTES
            or path.is_relative_to(self._root.parent)
            or not info.st_ino
            or info.st_nlink != 1
            or _linked(info)
        ):
            return None
        # The separate extraction process has its own reader and logging.
        # Keep its existing transient copy until it supports private snapshots.
        from gaia.rag import extraction_worker

        if (
            path.suffix.lower() in extraction_worker.OFFLOADABLE_EXTENSIONS
            and info.st_size >= extraction_worker.OFFLOAD_MIN_BYTES
        ):
            return None
        try:
            self._root.mkdir(mode=0o700, exist_ok=True)
            if not self._private_directory():
                return None
        except OSError:
            logger.warning("Private document preparation storage is unavailable.")
            return None
        # The relay can reconnect after a restart. Bind a fresh private
        # nonce to the negotiated process, including for early chat joins.
        lease = (
            self._host + secrets.token_hex(16) if self._host else secrets.token_hex(32)
        )
        copy = self._root / (secrets.token_hex(16) + path.suffix)
        with ExitStack() as rollback:
            with self._transaction() as conn:
                if not self._initialized:
                    for statement in _SCHEMA:
                        conn.execute(statement)
                self._reap(conn)
                if self._at_capacity(conn, info.st_size):
                    return None
                flags = (
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
                )
                try:
                    out = os.open(copy, flags, 0o600)
                except OSError as exc:
                    raise OSError(
                        exc.errno, "Could not create a private document copy."
                    ) from None
                rollback.callback(copy.unlink)
                rollback.callback(os.close, out)
                revision = conn.execute(
                    """INSERT INTO native_document_copies
                       (lease, issuer, owner, filepath, file_hash, file_size, file_mtime,
                        original_id, snapshot, snapshot_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        lease,
                        self._issuer,
                        current_owner(),
                        str(path),
                        digest,
                        info.st_size,
                        info.st_mtime,
                        _identity(info),
                        copy.name,
                        _identity(os.fstat(out)),
                    ),
                ).lastrowid
            rollback.pop_all()
        self._initialized = True
        upload = UploadSnapshot(self, copy, revision, lease, path, info, digest)
        try:
            try:
                copy_upload(fd, out, info.st_size, digest)
            finally:
                os.close(out)
        except BaseException:
            upload.finished()
            raise
        self.pending[revision] = upload
        return upload

    def finish_upload(self, revision: int, lease: str) -> None:
        """A successful settle transfers ownership. Otherwise drop the reservation."""
        if self._closed:
            return
        with self._transaction() as conn:
            row = conn.execute(
                """SELECT g.document_id FROM native_document_grants_v1 g
                   JOIN native_document_copies c ON g.revision = c.revision
                   WHERE g.revision = ? AND g.lease = ? AND c.issuer = ?""",
                (revision, lease, self._issuer),
            ).fetchone()
            if not row:
                conn.execute(
                    """UPDATE native_document_copies SET expires_at = 0, document_id = NULL
                       WHERE revision = ? AND lease = ? AND issuer = ?""",
                    (revision, lease, self._issuer),
                )
                self._reap(conn)
                return
        grant = PreparationGrant(row[0], revision, lease)
        try:
            # Synchronous, local enqueue only. A transport timeout must not
            # be confused with a refusal to enqueue.
            self._ready(grant)
        except (asyncio.QueueFull, queue.Full, RuntimeError):
            self.cancel(grant)
            logger.warning("Could not queue native document preparation.")

    def cancel(self, grant: PreparationGrant) -> None:
        """Withdraw a specific issuance without revoking a newer one."""
        self._release(grant, cancel=True)

    def source_closed(self, grant: PreparationGrant) -> None:
        """Only after confirmed reader closure. A transport timeout is ambiguous."""
        self._release(grant, cancel=False)

    def _release(self, grant: PreparationGrant, *, cancel: bool) -> None:
        if self._closed:
            return
        with self._transaction() as conn:
            conn.execute(
                """UPDATE native_document_copies SET source_closed = 1,
                       expires_at = CASE WHEN ? THEN 0 ELSE expires_at END,
                       document_id = CASE WHEN ? THEN NULL ELSE document_id END
                   WHERE revision = ? AND lease = ? AND issuer = ? AND document_id = ?""",
                (
                    cancel,
                    cancel,
                    grant.revision,
                    grant.lease,
                    self._issuer,
                    grant.document_id,
                ),
            )
            self._reap(conn)

    def stop(self, *, closing: bool = False) -> None:
        """Disable or close this issuer without interrupting Python or another app."""
        self.enabled = False
        self._closed = closing
        if self._initialized:
            with self._transaction() as conn:
                conn.execute(
                    """UPDATE native_document_copies SET document_id = NULL, expires_at = 0
                       WHERE issuer = ? AND (expires_at IS NOT NULL OR ?)""",
                    (self._issuer, closing),
                )
                self._reap(conn)

    def sweep(self) -> None:
        """Reclaim expired, abandoned and previously busy files."""
        with self._transaction() as conn:
            if (
                self._initialized
                or conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name = 'native_document_copies'"
                ).fetchone()
            ):
                self._reap(conn)

    def _reap(self, conn: sqlite3.Connection) -> None:
        self.cleanup_pending = False
        for row in conn.execute(
            """SELECT *, expires_at <= CAST(strftime('%s','now') AS INTEGER) AS expired
               FROM native_document_copies"""
        ).fetchall():
            revision = row["revision"]
            expired = row["expires_at"] is not None and (
                row["expired"] or not row["document_id"]
            )
            abandoned = owner_is_gone(row["owner"])
            if expired or abandoned:
                # Any issuer may reclaim the file first. Keep only the expired
                # job's association until its live owner observes the timeout.
                # Replacement, Stop, deletion and owner death all clear it.
                conn.execute(
                    """UPDATE native_document_copies SET expires_at = 0,
                           document_id = CASE WHEN ? THEN NULL ELSE document_id END
                       WHERE revision = ?""",
                    (abandoned, revision),
                )
            elif not row["source_closed"] or not row["snapshot"]:
                continue
            if row["snapshot"]:
                try:
                    self._remove(row["snapshot"], row["snapshot_id"])
                except OSError:
                    # Keep charging it against the limits and retry on the next pass.
                    self.cleanup_pending = True
                    logger.warning("Could not retire a document preparation copy yet.")
                    continue
            conn.execute(
                "UPDATE native_document_copies SET snapshot = NULL WHERE revision = ?",
                (revision,),
            )
        conn.execute("""DELETE FROM native_document_copies WHERE expires_at = 0
               AND snapshot IS NULL AND document_id IS NULL""")

    def _remove(self, name: str, identity: str) -> None:
        """Never enumerate or delete by user path. Keep live reader pins intact."""
        path = self._root / name
        if (
            not self._private_directory()
            or not re.fullmatch(r"[a-f0-9]{32}\.[A-Za-z0-9]+", name)
            or path.suffix.lower() not in _FORMATS
        ):
            raise OSError("Invalid document preparation copy.")
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        if (
            not stat.S_ISREG(info.st_mode)
            or _linked(info)
            or info.st_nlink != 1
            or _identity(info) != identity
        ):
            raise OSError("Unexpected document preparation copy.")
        if os.name == "nt":
            # The native reader must open without FILE_SHARE_DELETE.
            path.unlink()
        else:
            # It takes a shared pin before rechecking the grant and reading.
            import fcntl

            with path.open("rb") as source:
                fcntl.flock(source, fcntl.LOCK_EX | fcntl.LOCK_NB)
                path.unlink()
