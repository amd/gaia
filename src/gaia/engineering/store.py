# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Private, atomic job records shared by GAIA and its local MCP clients."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Callable, TypeGuard

from gaia.credential_shapes import mask_private_keys
from gaia.engineering.repository import repository_lock
from gaia.home import gaia_home
from gaia.utils.file_lock import replace_retrying
from gaia.utils.owner_only import OwnerOnlyError, lock_down_windows_acl

BACKENDS = frozenset({"claude", "codex"})
MAX_CONTEXT_BYTES = 128 * 1024
MAX_RECORD_BYTES = 2 * 1024 * 1024
_ID = re.compile(r"[a-f0-9]{32}\Z")


def is_json_integer(value: object) -> TypeGuard[int]:
    """A JSON boolean cannot stand in for a count or revision."""
    return isinstance(value, int) and not isinstance(value, bool)


def default_root() -> Path:
    """An explicit test/profile root never aliases the normal engineering store."""
    override = os.environ.get("GAIA_ENGINEERING_HOME")
    if override is not None:
        return Path(override).expanduser().resolve()
    return (gaia_home() / "engineering").resolve()


def private_directory(path: Path) -> Path:
    if path.is_symlink() or path.resolve() != path.parent.resolve() / path.name:
        raise ValueError("Engineering directories must not be symlinks")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    if os.name == "nt":
        # Without inheritance, refreshing a folder's DACL can remove the
        # owner's rights to existing lock files and new records.
        _lock_down_windows_acl(path)
    return path


def _lock_down_windows_acl(path: Path) -> None:
    try:
        lock_down_windows_acl(path, inherit=True)
    except OwnerOnlyError as exc:
        raise RuntimeError(
            f"Cannot protect engineering directory {path}. {exc}"
        ) from exc


def read_job(path: Path, *, self_test: bool = False) -> dict:
    """Detect interrupted chat workers without persisting process or user identifiers.

    A job can live for minutes. Elapsed time alone never expires an active
    worker. The OS releases its lock if the host or native session exits.
    """
    record = read_json(path)
    status = record.get("status")
    if status not in ("running", "checking"):
        return record
    marker = path.with_suffix(".lock" if status == "checking" else ".active")
    # The launcher writes the record just before scheduling its worker.
    if not marker.exists() and time.time() - path.stat().st_mtime < 30:
        return record
    try:
        # A repair holds .active across editing, verification and a possible
        # correction. Its .lock may briefly be free between those steps.
        with (
            (
                repository_lock(path.with_suffix(".active"), timeout=0)
                if status == "checking"
                else nullcontext()
            ),
            repository_lock(marker, timeout=0),
        ):
            latest = read_json(path)
            if latest.get("status") != status:
                return latest
            latest.update(
                status=(
                    "error"
                    if self_test
                    else "failed_checks" if status == "checking" else "failed"
                ),
                failure_kind="interrupted",
                error="This job stopped before it completed. Start a fresh run.",
            )
            if status == "checking":
                latest.update(verified=None, verification_version=None)
            atomic_json(path, latest)
            return latest
    except TimeoutError:
        return record


def atomic_json(path: Path, value: dict) -> None:
    """Replace an owner-only record; never expose a partly written grant."""
    payload = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
    if len(payload) > MAX_RECORD_BYTES:
        raise ValueError("Engineering record is full; create a new handoff")
    private_directory(path.parent)
    fd, name = tempfile.mkstemp(prefix=".record-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        replace_retrying(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_json(path: Path) -> dict:
    if path.is_symlink() or path.stat().st_size > MAX_RECORD_BYTES:
        raise ValueError("Unsafe or oversized engineering record")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Engineering record must be an object")
    return value


def validate_backend(backend: str) -> str:
    if backend not in BACKENDS:
        raise ValueError("Select claude or codex")
    return backend


def clean_context(text: str) -> str:
    """Remove terminal controls and common credentials before storing evidence."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Context must be nonempty text")
    if len(text.encode("utf-8")) > MAX_CONTEXT_BYTES:
        raise ValueError("Select at most 128 KiB of context per snapshot")
    text = re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))", "", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
    text = mask_private_keys(text, "[REDACTED PRIVATE KEY]")
    text = re.sub(
        r"(?i)([A-Za-z0-9_.-]*"
        r"(?:api[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|secret|authorization)"
        # A suffix needs a separator, so "secretary:" stays prose.
        r"(?:[_-][A-Za-z0-9_.-]*)?[\"']?\s*[:=]\s*)([^\n]+)",
        r"\1[REDACTED]",
        text,
    )
    text = re.sub(
        r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b",
        "[REDACTED]",
        text,
    )
    return text


class JobStore:
    """Operations require host consent; MCP is only given the read/report subset."""

    def __init__(self, root: Path | None = None):
        raw_root = Path(root) if root is not None else default_root()
        if raw_root.is_symlink():
            raise ValueError("Engineering root must not be a symlink")
        self.root = private_directory(raw_root.expanduser().resolve())
        self.jobs = private_directory(self.root / "jobs")

    def path(self, job_id: str) -> Path:
        if not isinstance(job_id, str) or not _ID.fullmatch(job_id):
            raise ValueError("Invalid engineering job ID")
        folder = self.jobs / job_id
        if folder.is_symlink():
            raise ValueError("Engineering job cannot be a symlink")
        return folder / "job.json"

    def read(self, job_id: str) -> dict:
        job = read_json(self.path(job_id))
        if (
            not is_json_integer(job.get("schema"))
            or job["schema"] != 1
            or job.get("id") != job_id
            or not is_json_integer(job.get("revision"))
            or job["revision"] < 1
            or not isinstance(job.get("code_approved"), bool)
        ):
            raise ValueError("Unsupported or corrupt engineering job")
        return job

    def update(
        self,
        job_id: str,
        mutate: Callable[[dict], None],
        *,
        expected_revision: int | None = None,
    ) -> dict:
        path = self.path(job_id)
        with repository_lock(path.parent / "job.lock"):
            job = self.read(job_id)
            if expected_revision is not None and (
                not is_json_integer(expected_revision)
                or job["revision"] != expected_revision
            ):
                raise ValueError("Job changed; read its current revision and retry")
            mutate(job)
            job["revision"] += 1
            job["updated_at"] = time.time()
            atomic_json(path, job)
            return job

    def create(self, backend: str, summary: str, context: str, identity: dict) -> dict:
        validate_backend(backend)
        summary = clean_context(summary)
        if len(summary) > 2000:
            raise ValueError("Keep the task summary under 2000 characters")
        text = clean_context(context)
        now = time.time()
        job_id = secrets.token_hex(16)
        job = {
            "schema": 1,
            "id": job_id,
            "revision": 1,
            "backend": backend,
            "summary": summary,
            "created_at": now,
            "updated_at": now,
            "grant": {
                "mode": "snapshot",
                "expires_at": now + 24 * 3600,
                "revoked": False,
            },
            "identity": identity,
            "evidence": [self.evidence(1, text)],
            "diagnosis": None,
            "code_approved": False,
            "worktree": None,
            "previews": [],
            "results": [],
            "operations": {},
        }
        atomic_json(self.path(job_id), job)
        return job

    @staticmethod
    def evidence(seq: int, text: str) -> dict:
        return {
            "id": str(seq),
            "seq": seq,
            "text": text,
            "captured_at": time.time(),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        }

    @staticmethod
    def require_access(job: dict, backend: str) -> None:
        grant = job.get("grant")
        expiry = grant.get("expires_at") if isinstance(grant, dict) else None
        if (
            job["backend"] != validate_backend(backend)
            or not isinstance(grant, dict)
            or grant.get("mode") != "snapshot"
            or grant.get("revoked") is not False
            or not (
                is_json_integer(expiry)
                or isinstance(expiry, float)
                and math.isfinite(expiry)
            )
            or expiry <= time.time()
        ):
            raise PermissionError("No active sharing grant for this client and job")

    def context(self, job_id: str, backend: str, after_seq: int = 0) -> dict:
        if not is_json_integer(after_seq) or after_seq < 0:
            raise ValueError("after_seq must be a nonnegative integer")
        job = self.read(job_id)
        self.require_access(job, backend)
        return {
            "id": job_id,
            "revision": job["revision"],
            "summary": job["summary"],
            "identity": job["identity"],
            "grant": job["grant"],
            "evidence": [e for e in job["evidence"] if e["seq"] > after_seq],
            "next_seq": len(job["evidence"]),
            "code_approved": job["code_approved"],
            "worktree": job["worktree"],
            "diagnosis": job["diagnosis"],
        }

    def append(self, job_id: str, context: str) -> dict:
        text = clean_context(context)

        def mutate(job):
            self.require_access(job, job["backend"])
            job["evidence"].append(self.evidence(len(job["evidence"]) + 1, text))

        return self.update(job_id, mutate)

    def revoke(self, job_id: str) -> dict:
        def mutate(job):
            job["grant"]["revoked"] = True

        return self.update(job_id, mutate)
