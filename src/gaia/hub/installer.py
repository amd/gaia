# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Agent Hub install lifecycle: download, verify, install, rollback, uninstall.

This module owns what happens after a user clicks *Install* in the Agent Hub.
It fetches the artifact named in the per-agent manifest (``manifest.json`` →
``versions[v].artifact``), verifies its SHA-256 against the manifest, installs
it under ``~/.gaia/agents/<id>/`` (``uv pip install --target`` for Python
wheels, archive extraction for C++ binaries), records an ``.installed``
sentinel, and hot-registers the agent into the live :class:`AgentRegistry` so it
appears without a server restart.

Safety properties (CLAUDE.md — fail loudly, no silent fallbacks):

* **Checksum verified** before anything is written to the install dir — a
  mismatch raises :class:`ChecksumError` and nothing is installed.
* **Archive members validated** — every entry in a C++ agent archive is checked
  to resolve inside the install dir (and links / non-regular entries refused)
  before extraction, so a self-consistent malicious archive cannot escape via
  ``../`` traversal (CWE-22) even when ``GAIA_HUB_URL`` points at an untrusted
  origin.
* **Disk + platform checked** up front via
  :func:`gaia.hub.compatibility.check_compatibility`; a hard blocker raises
  before any download.
* **One install per id** — a re-entrant install for the same agent raises
  :class:`InstallInProgressError` (HTTP 409) instead of racing on the same dir.
* **Backup before update** — updating an already-installed agent snapshots the
  current install to ``.backup/<id>/`` first, so :func:`rollback` can restore it.
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from gaia.config import gaia_agents_dir
from gaia.daemon.sidecars.spec import builtin_specs
from gaia.frozen import is_frozen
from gaia.hub import catalog as catalog_mod
from gaia.hub import prerelease as prerelease_mod
from gaia.hub.compatibility import check_compatibility, current_platform_key
from gaia.logger import get_logger
from gaia.retired_agents import RETIRED_AGENT_IDS, retired_install_message
from gaia.utils.archive import ArchiveError, ArchiveSizeError, safe_extract
from gaia.utils.file_lock import (
    FileLockTimeout,
    HeldFileLock,
    acquire_file_lock,
    file_lock,
    write_text_atomic,
)
from gaia.utils.paths import UnsafePathSegment, safe_path_segment

logger = get_logger(__name__)

# Sentinel file written into each hub-installed agent dir. Its presence marks a
# directory as hub-managed (vs. a hand-authored custom agent with agent.py).
SENTINEL_NAME = ".installed"

# Sub-directory under the install root holding pre-update snapshots for rollback.
BACKUP_DIRNAME = ".backup"

# Where Python wheels get installed (``uv pip install --target``).
SITE_PACKAGES_DIRNAME = "site-packages"

# ``.pth`` file written into the ACTIVE environment's own site-packages
# (never the isolated per-agent one above) at wheel install time. A `pip
# install --target` install is only importable via an explicit sys.path
# mutation in the installing process (see _hot_register) -- a later, unrelated
# process using the SAME interpreter/venv (e.g. the next `gaia chat`
# invocation, which imports `gaiapy` directly rather than through
# AgentRegistry) would otherwise never see it. Python's `site` module reads
# every `.pth` file in site-packages at interpreter startup and appends each
# line to sys.path, so one shared file with one absolute path per installed
# wheel agent closes that gap with no code change anywhere else (#2358). This
# is the same mechanism `pip install -e` uses for editable installs -- a
# pointer file, not core-bundling.
ACTIVE_ENV_PTH_FILENAME = "gaia-hub-agents.pth"

# ``artifact_kind`` values recorded in the sentinel. A sentinel written before
# this field existed reads as "wheel" (the only kind installed pre-#2084).
ARTIFACT_KIND_WHEEL = "wheel"
ARTIFACT_KIND_BINARY = "binary"
ARTIFACT_KIND_CPP = "cpp"

# The only security tier whose agents install without an explicit trust opt-in.
# Any non-verified agent (``community`` / ``experimental``, of any language)
# requires the caller to pass ``trusted=True``.
VERIFIED_TIER = "verified"

# Least-privileged default when a manifest omits its tier (mirrors the manifest
# parser: an unknown package is treated as untrusted).
DEFAULT_SECURITY_TIER = "experimental"

# Injectable pip runner: takes the full ``uv pip install`` argument list (after
# ``uv pip install``) and runs it, raising InstallError on failure.
PipRunner = Callable[[List[str]], None]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class InstallError(RuntimeError):
    """Base class for install-lifecycle failures (actionable message)."""


class RetiredAgentError(InstallError):
    """The requested agent was removed from GAIA."""


def refuse_retired_agent(agent_id: str) -> None:
    """Raise :class:`RetiredAgentError` when *agent_id* was removed from GAIA."""
    if agent_id in RETIRED_AGENT_IDS:
        raise RetiredAgentError(retired_install_message(agent_id))


class ChecksumError(InstallError):
    """Downloaded artifact's SHA-256 did not match the manifest."""


class DiskSpaceError(InstallError):
    """Not enough free disk space to install the agent."""


class CompatibilityError(InstallError):
    """The current machine does not satisfy the agent's requirements."""


class UnsupportedPlatformError(InstallError):
    """The hub publishes this agent, but not a build for this platform.

    Distinct from a generic ``InstallError`` so a caller can tell "there is
    nothing here for this machine" (survivable — the agent simply is not
    available) from "the install was attempted and failed" (loud). Without
    the distinction, `gaia init` either hard-fails on every platform the
    flagship has no build for, or swallows real install failures.
    """


class CoreTooOldError(InstallError):
    """The agent version needs a newer GAIA core than the one running.

    Raised instead of installing an agent whose ``min_gaia_version`` this core
    does not meet. ``required`` is the core version to upgrade to.
    """

    def __init__(self, message: str, *, required: str, core: str):
        super().__init__(message)
        self.required = required
        self.core = core


class InstallInProgressError(InstallError):
    """An install for this agent id is already running (maps to HTTP 409)."""


class TrustRequiredError(InstallError):
    """A non-verified agent needs an explicit trust opt-in to install.

    A non-verified agent runs third-party code on the user's machine, so any
    ``community``/``experimental`` package (of any language) is only installed
    when the caller explicitly opts in (``trusted=True`` / the UI's
    *Trust & Install* confirmation). Maps to HTTP 403 at the router boundary.
    """


class NotInstalledError(InstallError):
    """The agent is not installed (uninstall/rollback target missing)."""


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

# Superset of the hub manifest id slug (manifest._ID_RE) that also tolerates
# builtin/custom ids with uppercase, '.', or '_'. The security property is
# that a valid id is exactly ONE path component: no '/', '\', ':', null, no
# leading '.', so ``install_root / agent_id`` can never escape install_root.
_AGENT_ID_SAFE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _require_safe_agent_id(agent_id: str) -> str:
    """Return *agent_id* if it is safe to use as a directory name.

    Agent ids reach this module from untrusted surfaces (the Agent UI's
    ``POST /api/agents/install`` body, the downloaded hub catalog), and are
    joined onto ``~/.gaia/agents/`` for destructive operations (rmtree,
    move, write). Reject anything that is not a single sane path component.

    Raises:
        InstallError: If *agent_id* could traverse outside the install root.
    """
    if not isinstance(agent_id, str) or not _AGENT_ID_SAFE_RE.match(agent_id):
        raise InstallError(
            f"Invalid agent id {agent_id!r}: agent ids must start with a letter "
            "or digit and contain only letters, digits, '.', '_' or '-' "
            "(max 128 chars). Check the id against the package's gaia-agent.yaml."
        )
    return agent_id


def default_install_root() -> Path:
    return gaia_agents_dir()


def agent_install_dir(agent_id: str, install_root: Optional[Path] = None) -> Path:
    return (install_root or default_install_root()) / _require_safe_agent_id(agent_id)


def _backup_dir(agent_id: str, install_root: Optional[Path] = None) -> Path:
    return (
        (install_root or default_install_root())
        / BACKUP_DIRNAME
        / _require_safe_agent_id(agent_id)
    )


def _sentinel_path(agent_id: str, install_root: Optional[Path] = None) -> Path:
    return agent_install_dir(agent_id, install_root) / SENTINEL_NAME


# ---------------------------------------------------------------------------
# Installed-agent state
# ---------------------------------------------------------------------------


@dataclass
class InstalledAgent:
    """A hub-installed agent recorded by its ``.installed`` sentinel."""

    id: str
    version: str
    language: str
    installed_at: str
    artifact_sha256: str = ""
    path: Optional[Path] = None
    artifact_kind: str = ARTIFACT_KIND_WHEEL
    # Generic executable filename for binary-kind installs (health checks
    # probe it); empty for wheel/cpp kinds.
    executable: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "language": self.language,
            "installed_at": self.installed_at,
            "artifact_sha256": self.artifact_sha256,
            "path": str(self.path) if self.path else None,
            "artifact_kind": self.artifact_kind,
            "executable": self.executable,
        }


def read_sentinel(
    agent_id: str, install_root: Optional[Path] = None
) -> Optional[InstalledAgent]:
    """Return the :class:`InstalledAgent` for *agent_id*, or ``None``."""
    path = _sentinel_path(agent_id, install_root)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("installer: unreadable sentinel %s: %s", path, exc)
        return None
    executable = data.get("executable", "")
    # The sentinel is written from remote publish metadata; an executable
    # with path separators could point health checks / the daemon outside
    # the install dir. Treat it like any other corrupt sentinel.
    if executable and (
        not isinstance(executable, str)
        or "/" in executable
        or "\\" in executable
        or Path(executable).name != executable
    ):
        logger.warning(
            "installer: sentinel %s has unsafe executable %r (must be a bare "
            "filename); treating agent as not installed — re-install it",
            path,
            executable,
        )
        return None
    return InstalledAgent(
        id=data.get("id", agent_id),
        version=data.get("version", ""),
        language=data.get("language", "python"),
        installed_at=data.get("installed_at", ""),
        artifact_sha256=data.get("artifact_sha256", ""),
        path=agent_install_dir(agent_id, install_root),
        # Missing key = a pre-#2084 sentinel; every kind installed back then
        # was a wheel.
        artifact_kind=data.get("artifact_kind", ARTIFACT_KIND_WHEEL),
        executable=data.get("executable", ""),
    )


def binary_changed(
    agent_id: str,
    before: Optional[InstalledAgent],
    install_root: Optional[Path] = None,
) -> bool:
    """True when an install replaced *before* with different bytes.

    A same-version reinstall writes the same artifact, so a running copy of it
    has nothing to restart for.
    """
    if before is None:
        return False
    after = read_sentinel(agent_id, install_root)
    return after is not None and after.artifact_sha256 != before.artifact_sha256


def list_installed(install_root: Optional[Path] = None) -> Dict[str, InstalledAgent]:
    """Map ``agent_id -> InstalledAgent`` for every hub-installed agent."""
    root = install_root or default_install_root()
    result: Dict[str, InstalledAgent] = {}
    if not root.exists():
        return result
    for child in sorted(root.iterdir()):
        # Dot-names are never agent ids: the backup and lock queue folders.
        if not child.is_dir() or child.name.startswith("."):
            continue
        if not _AGENT_ID_SAFE_RE.match(child.name):
            # Not a directory this installer could have created — skip it
            # rather than crash the listing on stray junk in the root.
            logger.warning("installer: ignoring non-agent directory %s", child)
            continue
        if not (child / SENTINEL_NAME).exists():
            continue
        installed = read_sentinel(child.name, install_root)
        if installed is not None:
            result[child.name] = installed
    return result


def installed_versions(install_root: Optional[Path] = None) -> Dict[str, str]:
    """Map ``agent_id -> version`` for hub-installed agents (catalog merge)."""
    return {aid: ia.version for aid, ia in list_installed(install_root).items()}


# ---------------------------------------------------------------------------
# Concurrency guard (one install per id)
# ---------------------------------------------------------------------------

_GUARD_LOCK = threading.Lock()
_IN_PROGRESS: set = set()


class InstallSlot:
    """A claimed install slot for one agent id; :meth:`release` frees it.

    Not tied to a thread, so a request can claim it and hand it to the
    background worker that runs the install.
    """

    def __init__(self, agent_id: str, root: Path, held: HeldFileLock):
        self.agent_id = agent_id
        self.root = root
        self._held = held

    @property
    def held(self) -> bool:
        return self._held.held

    def release(self) -> None:
        """Free the slot here and in every other process; a second call does nothing."""
        if not self._held.held:
            return
        try:
            self._held.release()
        finally:
            with _GUARD_LOCK:
                _IN_PROGRESS.discard(self.agent_id)

    def __enter__(self) -> "InstallSlot":
        return self

    def __exit__(self, *exc_info) -> None:
        self.release()


def claim_install_slot(
    agent_id: str, install_root: Optional[Path] = None
) -> InstallSlot:
    """Claim *agent_id* in this process and, through a file lock, in every other.

    The Agent UI, the daemon and ``gaia hub`` can each start an install; the
    file lock keeps two of them from writing one agent's directory at once.
    The caller must :meth:`InstallSlot.release` it, or use it as a context manager.

    Raises:
        InstallInProgressError: this process or another one holds the slot.
    """
    root = install_root or default_install_root()
    lock_target = root / f".{_require_safe_agent_id(agent_id)}.install"
    with _GUARD_LOCK:
        if agent_id in _IN_PROGRESS:
            raise InstallInProgressError(
                f"An install or uninstall of '{agent_id}' is already running in "
                "this process. Wait for it to finish, then retry."
            )
        _IN_PROGRESS.add(agent_id)
    try:
        # Not 0: a waiter queued ahead for an instant must not reject a claim.
        held = acquire_file_lock(lock_target, timeout=0.5)
    except FileLockTimeout as exc:
        with _GUARD_LOCK:
            _IN_PROGRESS.discard(agent_id)
        raise InstallInProgressError(
            f"Another GAIA process (the Agent UI, the daemon or `gaia hub`) is "
            f"installing or removing '{agent_id}': it holds {exc.lock_path}. Its "
            "progress shows in that process, not this one. Wait for it to "
            "finish, then retry."
        ) from exc
    except BaseException:
        with _GUARD_LOCK:
            _IN_PROGRESS.discard(agent_id)
        raise
    return InstallSlot(agent_id, root, held)


@contextmanager
def _install_slot(
    agent_id: str,
    install_root: Optional[Path] = None,
    slot: Optional[InstallSlot] = None,
):
    """Hold *agent_id*'s slot for the block: *slot* if the caller claimed one."""
    if slot is None:
        with claim_install_slot(agent_id, install_root):
            yield
        return
    root = install_root or default_install_root()
    if slot.agent_id != agent_id or slot.root != root:
        raise ValueError(
            f"The install slot passed for '{agent_id}' under {root} belongs to "
            f"'{slot.agent_id}' under {slot.root}; claim one for this agent "
            "and root with claim_install_slot()."
        )
    if not slot.held:
        raise ValueError(
            f"The install slot passed for '{agent_id}' was already released; "
            "claim a new one with claim_install_slot()."
        )
    yield


def is_installing(agent_id: str) -> bool:
    with _GUARD_LOCK:
        return agent_id in _IN_PROGRESS


# ---------------------------------------------------------------------------
# Progress tracking (polling endpoint)
# ---------------------------------------------------------------------------

_PROGRESS_LOCK = threading.Lock()
_PROGRESS: Dict[str, Dict[str, Any]] = {}


def _set_progress(
    agent_id: str,
    *,
    status: str,
    phase: str,
    percent: int,
    version: Optional[str] = None,
    error: Optional[str] = None,
) -> None:
    with _PROGRESS_LOCK:
        _PROGRESS[agent_id] = {
            "id": agent_id,
            "status": status,
            "phase": phase,
            "percent": percent,
            "version": version,
            "error": error,
        }


def get_install_status(agent_id: str) -> Optional[Dict[str, Any]]:
    """Return the latest install progress for *agent_id*, or ``None``."""
    with _PROGRESS_LOCK:
        state = _PROGRESS.get(agent_id)
        return dict(state) if state is not None else None


def clear_progress(agent_id: Optional[str] = None) -> None:
    """Clear progress state (test/maintenance hook)."""
    with _PROGRESS_LOCK:
        if agent_id is None:
            _PROGRESS.clear()
        else:
            _PROGRESS.pop(agent_id, None)


# ---------------------------------------------------------------------------
# Download + verify
# ---------------------------------------------------------------------------


def _download_and_verify(
    url: str, expected_sha256: str, fetcher: catalog_mod.Fetcher
) -> bytes:
    if fetcher is catalog_mod.fetch_bytes:
        try:
            data = catalog_mod.download_artifact(url)
        except catalog_mod.ArtifactDownloadError as exc:
            raise InstallError(str(exc)) from exc
    else:
        data = fetcher(url)
    actual = hashlib.sha256(data).hexdigest()
    if actual != (expected_sha256 or "").lower():
        raise ChecksumError(
            f"Artifact checksum mismatch for {url}: expected {expected_sha256}, "
            f"got {actual}. The download is corrupt or tampered; nothing was "
            f"installed. Try again, or report it if it persists."
        )
    return data


# ---------------------------------------------------------------------------
# Pip runner
# ---------------------------------------------------------------------------


#: Default for how long one pip/uv install may go without any activity (CPU or
#: disk, across its whole process tree) before it is stopped as stuck. A slow
#: download still uses CPU; a process parked on a lock or a hung build does not.
PIP_TIMEOUT_SECONDS = 900.0

#: Overrides ``PIP_TIMEOUT_SECONDS``.
PIP_TIMEOUT_ENV = "GAIA_HUB_PIP_TIMEOUT"

#: Ceiling on one install however busy it is, so a process spinning forever
#: (which never looks idle) still ends. Far above any real install.
PIP_MAX_SECONDS = 7200.0

#: Overrides ``PIP_MAX_SECONDS``.
PIP_MAX_ENV = "GAIA_HUB_PIP_MAX_SECONDS"

#: How long uv may wait for another install's package-cache lock. uv's own
#: default (300 s), and always under the no-progress window, so uv's clear
#: lock error arrives before GAIA would have to stop it as stuck.
UV_LOCK_WAIT_SECONDS = 300

#: How often a running install's process tree is sampled.
_PIP_POLL_SECONDS = 1.0

#: How long to wait for the output pipes after the installer exits; a stray
#: descendant can hold them open.
_PIP_PIPE_WAIT_SECONDS = 10.0

#: What uv prints when another uv holds its package-cache lock: while waiting
#: ("Waiting to acquire shared lock for ..."), and when it gives up.
_UV_WAITING = re.compile(r"waiting to acquire (?:\w+ )?lock")
_UV_GAVE_UP_MARKER = "could not acquire lock"

# The agent whose install is running on this thread, so the pip runner can say
# in its progress that it is waiting for another install.
_install_context = threading.local()


def _seconds_from_env(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = 0.0
    if not math.isfinite(value) or value <= 0:
        raise InstallError(
            f"{name}={raw!r} is not a positive number of seconds. Set it to "
            f"e.g. {default * 2:.0f}, or unset it for the {default:.0f}s default."
        )
    return value


def _pip_timeout() -> float:
    return _seconds_from_env(PIP_TIMEOUT_ENV, PIP_TIMEOUT_SECONDS)


def _known_uv_binaries() -> List[str]:
    """uv where its installers put it, for a GUI launch whose PATH lacks them."""
    from gaia.home import gaia_home

    name = "uv.exe" if os.name == "nt" else "uv"
    on_path = shutil.which("uv")
    found: List[str] = []
    for folder in (
        gaia_home() / "bin",
        Path.home() / ".local" / "bin",
        Path.home() / ".cargo" / "bin",
    ):
        candidate = folder / name
        if not candidate.is_file():
            continue
        if on_path and os.path.normcase(str(candidate)) == os.path.normcase(on_path):
            continue
        found.append(str(candidate))
    return found


def _pip_frontends() -> List[List[str]]:
    # Without --python, uv resolves for whichever Python it finds first, not
    # the one GAIA runs on.
    for_this_python = ["--python", sys.executable]
    return [
        ["uv", "pip", "install", *for_this_python],
        *([uv, "pip", "install", *for_this_python] for uv in _known_uv_binaries()),
        [sys.executable, "-m", "uv", "pip", "install", *for_this_python],
        [sys.executable, "-m", "pip", "install"],
    ]


def _mentions_uv_lock(output: str, *, still_running: bool = False) -> bool:
    """True when uv gave up on its lock, or was stopped while still waiting.

    A finished wait is not a lock failure: uv carries on once it gets the lock.
    """
    text = output.lower()
    if _UV_GAVE_UP_MARKER in text:
        return True
    return still_running and _UV_WAITING.search(text) is not None


def _uv_lock_timeout(window: float) -> str:
    """The ``UV_LOCK_TIMEOUT`` for the child: a user's own value is kept only
    when it is shorter, so uv always gives up before GAIA's window does."""
    limit = max(1, min(UV_LOCK_WAIT_SECONDS, int(window * 0.5)))
    raw = os.environ.get("UV_LOCK_TIMEOUT", "").strip()
    try:
        user = int(float(raw)) if raw else None
    except ValueError:
        user = None
    if user is not None and 0 < user < limit:
        return str(user)
    return str(limit)


def _tail(text: str, limit: int = 500) -> str:
    """The last ``limit`` characters of ``text``, starting at a line."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[-limit:]
    newline = cut.find("\n")
    return cut[newline + 1 :] if 0 <= newline < len(cut) - 1 else cut


def _report_lock_wait(agent_id: Optional[str]) -> None:
    logger.warning(
        "installer: %s is waiting for another install to finish (uv cache lock)",
        agent_id or "a package install",
    )
    if agent_id is None:
        return
    state = get_install_status(agent_id) or {}
    _set_progress(
        agent_id,
        status="running",
        phase="waiting for another install to finish",
        percent=int(state.get("percent") or 60),
        version=state.get("version"),
    )


class _PipStuck(Exception):
    def __init__(self, output: str, reason: str = "idle") -> None:
        super().__init__(output)
        self.output = output
        self.reason = reason


def _tree_activity(root, seen: Dict[int, Any]) -> float:
    """A number that changes whenever anything in ``root``'s tree does work.

    Every process ever seen stays in ``seen``, so a grandchild whose parent
    exited (and which no longer shows up as a descendant) is still counted.
    A process whose pid was reused since is dropped (``is_running`` compares
    creation times).
    """
    import psutil

    try:
        for process in [root, *root.children(recursive=True)]:
            seen.setdefault(process.pid, process)
    except psutil.Error:
        pass  # the root is exiting; the processes already seen are sampled
    total = 0.0
    for pid, process in list(seen.items()):
        if not process.is_running():
            del seen[pid]
            continue
        try:
            cpu = process.cpu_times()
            total += cpu.user + cpu.system
            io = process.io_counters()
        except (psutil.Error, AttributeError):
            continue  # gone, or no I/O counters on this platform (macOS)
        # CPU time is the main signal (a download decrypts and unpacks). The
        # I/O counters add file activity; which socket traffic they include,
        # if any, varies by platform, so nothing relies on it.
        for name in ("read_bytes", "write_bytes", "read_chars", "write_chars"):
            total += getattr(io, name, 0)
        total += getattr(io, "other_bytes", 0)
    return total


def _job_error(call: str) -> InstallError:
    # Not OSError: errno 2 would make it a FileNotFoundError, read as "not on PATH".
    import ctypes

    return InstallError(
        f"Could not set up the process group for the pip install: {call} failed "
        f"(Windows error {ctypes.get_last_error()}). Retry; if it keeps failing, "
        "report it at https://github.com/amd/gaia/issues with `gaia diagnostics`."
    )


class _ProcessGroup:
    """Everything an install starts, so it can all be killed together.

    Windows: a Job Object with KILL_ON_JOB_CLOSE. The child starts suspended
    and is assigned before it runs, so even a grandchild orphaned before the
    first sample dies with the job. POSIX: the child leads its own session,
    and ``killpg`` reaches every process left in it.
    """

    def __init__(self) -> None:
        self._job = None

    @staticmethod
    def popen_kwargs() -> Dict[str, Any]:
        if os.name == "nt":
            return {"creationflags": 0x00000004}  # CREATE_SUSPENDED
        return {"start_new_session": True}

    def adopt(self, proc: "subprocess.Popen") -> None:
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll")

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                (n, ctypes.c_ulonglong)
                for n in (
                    "ReadOperationCount",
                    "WriteOperationCount",
                    "OtherOperationCount",
                    "ReadTransferCount",
                    "WriteTransferCount",
                    "OtherTransferCount",
                )
            ]

        class _BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimits),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        try:
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                raise _job_error("CreateJobObjectW")
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
            if not kernel32.SetInformationJobObject(
                job, 9, ctypes.byref(limits), ctypes.sizeof(limits)
            ):
                raise _job_error("SetInformationJobObject")
            if not kernel32.AssignProcessToJobObject(
                job, wintypes.HANDLE(int(proc._handle))
            ):
                raise _job_error("AssignProcessToJobObject")
            self._job = job
        finally:
            # Always resumed: a child left suspended would never run.
            ntdll.NtResumeProcess(wintypes.HANDLE(int(proc._handle)))

    def kill(self, proc: "subprocess.Popen") -> None:
        if os.name == "nt":
            if self._job is not None:
                import ctypes

                kernel32 = ctypes.WinDLL("kernel32")
                kernel32.TerminateJobObject(self._job, 1)
        else:
            try:
                os.killpg(proc.pid, 9)
            except OSError as e:
                logger.debug("installer: process group already gone: %s", e)

    def close(self) -> None:
        if self._job is not None:
            import ctypes

            ctypes.WinDLL("kernel32").CloseHandle(self._job)
            self._job = None


def _kill_tree(
    proc: "subprocess.Popen", seen: Dict[int, Any], group: _ProcessGroup
) -> None:
    import psutil

    group.kill(proc)
    if proc.returncode is None:  # once reaped, its pid may belong to another
        try:
            for process in psutil.Process(proc.pid).children(recursive=True):
                seen.setdefault(process.pid, process)
        except psutil.Error:
            pass  # already gone; kill what was seen
    for process in seen.values():
        try:
            process.kill()  # checks the pid was not reused
        except psutil.Error:
            continue
    proc.kill()
    _, alive = psutil.wait_procs(list(seen.values()), timeout=5)
    for process in alive:
        logger.error(
            "installer: pip process %s survived a kill; end it by hand", process.pid
        )


def _run_frontend(cmd: List[str], timeout: float) -> subprocess.CompletedProcess:
    """Run one pip frontend, stopping it after ``timeout`` seconds of no work.

    Activity is sampled across the whole process tree (``python -m uv`` and a
    ``uv`` shim run the real ``uv`` as a grandchild), so a long download keeps
    it alive and a process waiting on a lock does not. A run is also capped at
    ``GAIA_HUB_PIP_MAX_SECONDS`` however busy it looks. On any failure the
    whole tree is killed (see :class:`_ProcessGroup`).
    """
    import psutil

    ceiling = _seconds_from_env(PIP_MAX_ENV, PIP_MAX_SECONDS)
    env = dict(os.environ)
    env["UV_LOCK_TIMEOUT"] = _uv_lock_timeout(timeout)
    # uv logs its lock wait only at info level; this enables just that module.
    env.setdefault("RUST_LOG", "uv_fs=info")
    group = _ProcessGroup()
    proc = subprocess.Popen(  # noqa: S603 - args are constructed, not shell
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        env=env,
        **group.popen_kwargs(),
    )
    output: Dict[str, List[str]] = {"stdout": [], "stderr": []}
    # Read here: the context is per thread, and the readers run on their own.
    agent_id = getattr(_install_context, "agent_id", None)

    def read(name: str, stream) -> None:
        reported = False
        for line in iter(stream.readline, ""):
            output[name].append(line)
            if not reported and _UV_WAITING.search(line.lower()):
                reported = True
                _report_lock_wait(agent_id)

    readers = []
    seen: Dict[int, Any] = {}
    try:
        group.adopt(proc)
        for name, stream in (("stdout", proc.stdout), ("stderr", proc.stderr)):
            reader = threading.Thread(target=read, args=(name, stream), daemon=True)
            reader.start()
            readers.append(reader)
        try:
            root = psutil.Process(proc.pid)
        except psutil.NoSuchProcess:
            root = None  # finished before it could be sampled
        started = last_change = time.monotonic()
        last_activity: Optional[float] = None
        while True:
            try:
                proc.wait(timeout=_PIP_POLL_SECONDS)
                break
            except subprocess.TimeoutExpired:
                pass
            activity = _tree_activity(root, seen) if root is not None else 0.0
            now = time.monotonic()
            if activity != last_activity:
                last_activity, last_change = activity, now
            elif now - last_change >= timeout:
                raise _PipStuck("")
            if now - started >= ceiling:
                raise _PipStuck("", reason="ceiling")
        for reader in readers:
            reader.join(_PIP_PIPE_WAIT_SECONDS)
        if any(reader.is_alive() for reader in readers):
            # A stray descendant still holds the pipes after the installer
            # exited. It is part of this install: end it, keep the result.
            logger.warning(
                "installer: a process left behind by %s kept its output open; "
                "stopped it",
                cmd[0],
            )
            _kill_tree(proc, seen, group)
            for reader in readers:
                reader.join(_PIP_PIPE_WAIT_SECONDS)
    except BaseException as e:
        _kill_tree(proc, seen, group)
        for reader in readers:
            reader.join(_PIP_PIPE_WAIT_SECONDS)
        if isinstance(e, _PipStuck):
            text = "".join(output["stderr"]) + "".join(output["stdout"])
            raise _PipStuck(_tail(text), reason=e.reason) from None
        raise
    finally:
        group.close()
    return subprocess.CompletedProcess(
        cmd, proc.returncode, "".join(output["stdout"]), "".join(output["stderr"])
    )


def _uv_lock_error(frontend: List[str], output: str) -> InstallError:
    return InstallError(
        f"'{' '.join(frontend)}' could not get the package cache: another install "
        "is using it (another GAIA session, or a uv/pip command in a terminal). "
        "Nothing was changed by this one. Wait for the other install to finish, "
        "then retry." + (f"\nLast output: {output}" if output else "")
    )


def _default_run_pip(args: List[str]) -> None:
    """Install ``args`` via pip, trying frontends in order until one works.

    The standalone ``uv`` binary leads (fastest, honours the active venv), then
    ``python -m uv``, then ``python -m pip`` -- present in any venv uv did not
    create, so a machine with no ``uv`` on PATH (the #2358 dead end: a stock
    ``pip install amd-gaia`` user hitting ``gaia init --profile chat``)
    still installs the wheel instead of hard-failing. Raises InstallError
    if every frontend fails, or at once when one is stuck or blocked on the
    package-cache lock -- that is not handed to the next frontend, which
    would wait on the same lock.
    """
    from gaia.agents.install_hints import FROZEN_NO_INSTALL

    if is_frozen():
        raise InstallError(FROZEN_NO_INSTALL)
    timeout = _pip_timeout()
    attempts: List[str] = []
    for frontend in _pip_frontends():
        cmd = [*frontend, *args]
        try:
            proc = _run_frontend(cmd, timeout)
        except FileNotFoundError:
            attempts.append(f"{frontend[0]} (not found on PATH)")
            continue
        except _PipStuck as e:
            if _mentions_uv_lock(e.output, still_running=True):
                raise _uv_lock_error(frontend, e.output) from e
            if e.reason == "ceiling":
                raise InstallError(
                    f"'{' '.join(frontend)}' was still running after "
                    f"{_seconds_from_env(PIP_MAX_ENV, PIP_MAX_SECONDS):.0f}s and "
                    "was stopped. No install takes that long; it is most likely "
                    "stuck in a loop. Retry, or raise the ceiling with "
                    f"{PIP_MAX_ENV}=<seconds>."
                    + (f"\nLast output: {e.output}" if e.output else "")
                ) from e
            raise InstallError(
                f"'{' '.join(frontend)}' did no work for {timeout:.0f}s (no CPU "
                "or disk activity) and was stopped as stuck before it "
                "finished. Retry; if a package build or a very slow connection "
                f"needs longer, raise the limit with {PIP_TIMEOUT_ENV}=<seconds>."
                + (f"\nLast output: {e.output}" if e.output else "")
            ) from e
        if proc.returncode == 0:
            return
        output = (proc.stderr or "") + (proc.stdout or "")
        if _mentions_uv_lock(output):
            raise _uv_lock_error(frontend, _tail(output))
        attempts.append(
            f"{' '.join(frontend)} (exit {proc.returncode}): "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    raise InstallError(
        "Could not install the agent's Python package -- every pip frontend "
        "failed:\n" + "\n".join(f"  - {a}" for a in attempts) + "\n"
        f"Install uv (https://docs.astral.sh/uv/) or ensure "
        f"'{sys.executable} -m pip' works, then retry."
    )


# ---------------------------------------------------------------------------
# Artifact installation
# ---------------------------------------------------------------------------


def _install_python_artifact(
    artifact_bytes: bytes,
    filename: str,
    install_dir: Path,
    run_pip: PipRunner,
) -> Path:
    """Install a Python wheel/sdist into ``install_dir/site-packages``."""
    site_packages = install_dir / SITE_PACKAGES_DIRNAME
    site_packages.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="gaia-hub-") as tmp:
        wheel_path = Path(tmp) / filename
        wheel_path.write_bytes(artifact_bytes)
        run_pip(["--target", str(site_packages), str(wheel_path)])
    return site_packages


#: Unpacked-size caps for a C++ agent archive; GAIA's largest agent is ~150 MB.
CPP_ARCHIVE_MAX_MEMBER_BYTES = 1024 * 1024 * 1024
CPP_ARCHIVE_MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024


def _install_cpp_artifact(
    artifact_bytes: bytes, filename: str, install_dir: Path
) -> Path:
    """Extract a C++ agent archive into ``install_dir``.

    Extraction goes through :func:`gaia.utils.archive.safe_extract` with links
    refused, so a malicious archive cannot write outside the agent's install
    dir via ``../`` traversal, an absolute path, a link, or a special file.
    """
    lower = filename.lower()
    if lower.endswith(".zip"):
        kind = "zip"
    elif lower.endswith((".tar.gz", ".tgz", ".tar")):
        kind = "tar"
    else:
        raise InstallError(
            f"Unsupported C++ artifact format '{filename}'. Expected a .zip "
            f"or .tar.gz archive."
        )
    install_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="gaia-hub-") as tmp:
        archive_path = Path(tmp) / filename
        archive_path.write_bytes(artifact_bytes)
        try:
            safe_extract(
                archive_path,
                install_dir,
                kind=kind,
                max_member_bytes=CPP_ARCHIVE_MAX_MEMBER_BYTES,
                max_total_bytes=CPP_ARCHIVE_MAX_TOTAL_BYTES,
            )
        except ArchiveSizeError as e:
            raise InstallError(
                f"Refusing to install '{filename}' into {install_dir}: {e}. "
                f"The archive is larger than GAIA allows for a C++ agent."
            ) from e
        except ArchiveError as e:
            raise InstallError(
                f"Refusing to install '{filename}' into {install_dir}: {e}. "
                f"Report this hub artifact as malicious."
            ) from e
    return install_dir


def _install_binary_artifact(
    artifact_bytes: bytes, generic_name: str, install_dir: Path
) -> Path:
    """Write a checksum-verified platform binary as ``install_dir/generic_name``.

    Writes atomically (temp file + ``os.replace``) so a crash mid-write never
    leaves a half-written executable. Unlike a wheel/cpp install, this never
    goes through :func:`_snapshot_backup` — the caller must skip that for
    binary kinds — because a dir-level move would relocate a live sidecar's
    own cache dir out from under it.
    """
    install_dir.mkdir(parents=True, exist_ok=True)
    target = install_dir / generic_name
    _remove_replaced_binaries(target)
    tmp_fd, tmp_name = tempfile.mkstemp(dir=str(install_dir), prefix=".gaia-hub-tmp-")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "wb") as f:
            f.write(artifact_bytes)
        if os.name != "nt":
            try:
                mode = tmp_path.stat().st_mode
                tmp_path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            except OSError as exc:
                raise InstallError(
                    f"Could not make {target.name} executable in {install_dir}: "
                    f"{exc}. Check that you own that folder and that its drive "
                    "supports file permissions, then install again."
                ) from exc
        _replace_binary(tmp_path, target)
    except InstallError:
        tmp_path.unlink(missing_ok=True)
        raise
    except PermissionError as exc:
        tmp_path.unlink(missing_ok=True)
        raise InstallError(
            f"Could not write {target.name} to {install_dir}: {exc}. The agent "
            f"appears to be running — close it and retry."
        ) from exc
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


#: Prefix of a binary moved aside because a running process held it.
_REPLACED_PREFIX = ".replaced-"


def _replace_binary(new: Path, target: Path) -> None:
    """Move *new* over *target*, even while *target* is running on Windows.

    Windows refuses to overwrite a running executable but lets it be renamed,
    so the old one moves aside (the running process keeps its image) and the
    next install deletes it.
    """
    try:
        os.replace(str(new), str(target))
        return
    except PermissionError:
        if os.name != "nt" or not target.exists():
            raise
    aside = target.with_name(f"{_REPLACED_PREFIX}{uuid.uuid4().hex[:8]}-{target.name}")
    os.replace(str(target), str(aside))
    try:
        os.replace(str(new), str(target))
    except OSError as swap_error:
        try:
            os.replace(str(aside), str(target))
        except OSError as restore_error:
            raise InstallError(
                f"Could not install the new {target.name} ({swap_error}) or put "
                f"the previous one back ({restore_error}). The previous one is "
                f"{aside}: rename it to {target.name}, or run the install again."
            ) from swap_error
        raise
    logger.info("Replaced running %s; the old copy is %s", target, aside.name)


def _remove_replaced_binaries(target: Path) -> None:
    """Delete binaries earlier installs moved aside, except ones still running."""
    for old in target.parent.glob(f"{_REPLACED_PREFIX}*-{target.name}"):
        try:
            old.unlink()
        except PermissionError:
            # Still the image of a process started before that install.
            logger.info("Keeping %s: a running process still uses it", old)
        except OSError as exc:
            # A leftover is harmless; the next install tries again.
            logger.warning("Could not delete the old copy %s: %s", old, exc)


def _filename_matches_platform(filename: str, platform_key: str) -> bool:
    """Whether *filename* is the artifact published for *platform_key*.

    Windows binaries carry a ``.exe`` after the platform key; accept it for
    any key (win32-arm64 binaries are planned, #1898).
    """
    return filename.endswith(platform_key) or filename.endswith(platform_key + ".exe")


def _generic_binary_name(filename: str, platform_key: str) -> str:
    """Strip the platform suffix: ``email-agent-win32-x64.exe`` -> ``email-agent.exe``.

    Must match the executable name the sidecar's own cache uses
    (``gaia.daemon.sidecars.platform`` / ``binaries.lock.json``) so a
    same-version install primes it.
    """
    suffix = f"-{platform_key}.exe"
    if filename.endswith(suffix):
        return filename[: -len(suffix)] + ".exe"
    suffix = f"-{platform_key}"
    if filename.endswith(suffix):
        return filename[: -len(suffix)]
    return filename


def _looks_like_wheel(filename: str) -> bool:
    return filename.lower().endswith((".whl", ".tar.gz", ".tgz"))


def _sanitize_artifact_filename(filename: str, agent_id: Optional[str]) -> None:
    """Refuse a filename that could escape the install dir on path-join.

    Shares :func:`gaia.utils.paths.safe_path_segment` with the skills installer:
    a separator scan alone lets ``C:evil.whl`` and ``NUL`` through, and both
    re-root or redirect the join this function exists to protect.

    Raises:
        InstallError: the manifest's filename is not a single safe path segment.
    """
    try:
        safe_path_segment(
            filename, what="artifact filename", origin=f"hub manifest for '{agent_id}'"
        )
    except UnsafePathSegment as exc:
        raise InstallError(str(exc)) from exc


def _select_platform_artifact(
    artifacts: List[Dict[str, Any]], platform_key: str
) -> Optional[Dict[str, Any]]:
    for candidate in artifacts:
        if _filename_matches_platform(candidate.get("filename", ""), platform_key):
            return candidate
    return None


# ---------------------------------------------------------------------------
# Version resolution
# ---------------------------------------------------------------------------


def installs_prerelease_flagship(agent_id: str, version: Optional[str]) -> bool:
    """Whether :func:`install` takes *agent_id* from this release candidate's
    own GitHub pre-release rather than the hub (see :mod:`gaia.hub.prerelease`).
    """
    return (
        version is None
        and agent_id == prerelease_mod.FLAGSHIP_AGENT_ID
        and prerelease_mod.release_candidate_tag(prerelease_mod.CORE_VERSION)
        is not None
    )


def ensure_core_can_install(
    agent_id: str, manifest: Dict[str, Any], version: Optional[str]
) -> None:
    """Refuse up front an install this core is too old for.

    For routes that stop a running sidecar before queuing an install: they call
    this first, so an update the core cannot run never takes the agent down.
    A manifest with no versions is left to :func:`install` to report.

    Raises:
        CoreTooOldError: as :func:`resolve_installable_version`.
        InstallError: the hub published a malformed ``min_gaia_version``.
    """
    if installs_prerelease_flagship(agent_id, version):
        return
    if catalog_mod.version_floors(manifest):
        resolve_installable_version(manifest, version)


def resolve_installable_version(
    manifest: Dict[str, Any],
    version: Optional[str],
    core_version: Optional[str] = None,
) -> str:
    """The version to install, never one this GAIA core is too old to run.

    With no *version*, the newest published version whose ``min_gaia_version``
    *core_version* (default: the running core) satisfies.

    Raises:
        CoreTooOldError: *version* (or, when unset, every published version)
            needs a newer core.
        InstallError: the manifest publishes no versions, or a malformed floor.
    """
    core = core_version or catalog_mod._running_core_version()
    agent_id = manifest.get("id")
    floors = catalog_mod.version_floors(manifest)
    if not floors:
        raise InstallError(f"Hub manifest for '{agent_id}' has no published versions.")
    try:
        gate = catalog_mod.core_gate(manifest, core)
    except (catalog_mod.CatalogError, ValueError) as exc:
        raise InstallError(str(exc)) from exc

    if version is None:
        if gate.installable_version is not None:
            if gate.requires_gaia_version:
                logger.warning(
                    "installer: '%s' %s needs GAIA %s or newer (this is %s); "
                    "installing %s, the newest version this core runs",
                    agent_id,
                    manifest.get("latest_version"),
                    gate.requires_gaia_version,
                    core,
                    gate.installable_version,
                )
            return gate.installable_version
        # Every version is blocked, so every floor is set; name the lowest.
        required = min(
            (f for f in floors.values() if f), key=catalog_mod._parse_version
        )
        raise CoreTooOldError(
            f"No published version of '{agent_id}' runs on GAIA {core}: the "
            f"oldest needs GAIA {required} or newer. Upgrade with "
            f"{catalog_mod.core_upgrade_hint()}, then install '{agent_id}' again.",
            required=required,
            core=core,
        )

    floor = floors.get(version)
    if not catalog_mod.core_satisfies(floor, core):
        hint = (
            f" Version {gate.installable_version} runs on this core; install it "
            f"by leaving the version unset."
            if gate.installable_version
            else ""
        )
        raise CoreTooOldError(
            f"'{agent_id}' {version} needs GAIA {floor} or newer, and this is "
            f"GAIA {core}. Upgrade with {catalog_mod.core_upgrade_hint()}, "
            f"then retry.{hint}",
            required=floor,
            core=core,
        )
    return version


def published_artifact_sha256(
    agent_id: str,
    *,
    manifest: Optional[Dict[str, Any]] = None,
    base_url: Optional[str] = None,
    fetcher: Optional[catalog_mod.Fetcher] = None,
    platform_key: Optional[str] = None,
) -> str:
    """The sha256 of the artifact :func:`install` would fetch for this machine now.

    Same selection as an install with no *version*: the newest published
    version this core can run, and its artifact for *platform_key*. Raises
    :class:`catalog_mod.CatalogError` when the hub can't be read and
    :class:`InstallError` when it has nothing for this machine.
    """
    if manifest is None:
        manifest = catalog_mod.fetch_manifest(
            agent_id, base_url=base_url, fetcher=fetcher
        )
    _, artifact = _resolve_version(manifest, None, platform_key=platform_key)
    return str(artifact.get("sha256") or "")


def _resolve_version(
    manifest: Dict[str, Any],
    version: Optional[str],
    *,
    platform_key: Optional[str] = None,
    core_version: Optional[str] = None,
):
    """Resolve *version* and select its artifact, honest about the artifact's kind.

    With no *version*, resolves the newest published version whose
    ``min_gaia_version`` this core (*core_version*, default the running one)
    satisfies. An explicit *version* the core cannot run is refused too.

    Returns ``(resolved_version, artifact)`` — an unchanged 2-tuple so
    :func:`_artifact_size` (the setup executor's ordering helper) keeps
    working. *artifact* is a copy of the manifest entry with an added
    ``artifact_kind`` key (``"wheel"`` | ``"binary"`` | ``"cpp"``):

    * ``language: cpp`` — classified first: the singular ``artifact`` is used
      exactly as before this fix, regardless of any ``artifacts[]``.
    * ``versions[v].artifacts[]`` present: classify the SET. The hub worker
      writes ``artifacts: [artifact]`` on every publish, so its mere presence
      must not imply binaries — only entries whose filenames don't look like a
      wheel/sdist do. Any binary-like entries → platform-match among those
      only; no match is a loud error (a wheel elsewhere in the same list is
      never substituted). Wheel/sdist-only → the wheel, pip route.
    * No ``artifacts[]`` (legacy shape): the singular ``artifact`` is used.
      A bare platform executable (pre-#1648 published shape) must match
      *platform_key* or raise; a genuine wheel/sdist filename is unaffected
      (pip route, unchanged from before this fix).
    """
    versions = manifest.get("versions") or {}
    if not versions:
        raise InstallError(
            f"Hub manifest for '{manifest.get('id')}' has no published versions."
        )
    if version is not None and version not in versions:
        raise InstallError(
            f"Version '{version}' of '{manifest.get('id')}' is not published. "
            f"Available: {', '.join(sorted(versions))}."
        )
    version = resolve_installable_version(manifest, version, core_version)
    entry = versions[version]
    agent_id = manifest.get("id")
    language = manifest.get("language", "python")
    effective_key = platform_key or current_platform_key()

    artifacts = entry.get("artifacts") or []
    binary_like = [a for a in artifacts if not _looks_like_wheel(a.get("filename", ""))]
    if language == "cpp":
        artifact = dict(entry.get("artifact") or {})
        artifact["artifact_kind"] = ARTIFACT_KIND_CPP
    elif binary_like:
        match = _select_platform_artifact(binary_like, effective_key)
        if match is None:
            available = ", ".join(sorted(a.get("filename", "?") for a in binary_like))
            raise UnsupportedPlatformError(
                f"No published artifact for version '{version}' of "
                f"'{agent_id}' matches this platform ('{effective_key}'). "
                f"Available: {available}."
            )
        artifact = dict(match)
        artifact["artifact_kind"] = ARTIFACT_KIND_BINARY
    elif artifacts:
        # Wheel/sdist-only artifacts[] (the hub worker writes artifacts:
        # [artifact] on every publish) — pip route, platform-independent.
        wheels = sorted(
            artifacts,
            key=lambda a: not a.get("filename", "").lower().endswith(".whl"),
        )
        artifact = dict(wheels[0])
        artifact["artifact_kind"] = ARTIFACT_KIND_WHEEL
    else:
        artifact = dict(entry.get("artifact") or {})
        filename = artifact.get("filename", "")
        if _looks_like_wheel(filename):
            artifact["artifact_kind"] = ARTIFACT_KIND_WHEEL
        else:
            if not _filename_matches_platform(filename, effective_key):
                raise InstallError(
                    f"Version '{version}' of '{agent_id}' has no binary for "
                    f"this platform ('{effective_key}'); the published "
                    f"artifact is '{filename}'."
                )
            artifact["artifact_kind"] = ARTIFACT_KIND_BINARY

    if not artifact.get("path") or not artifact.get("sha256"):
        raise InstallError(
            f"Hub manifest version '{version}' of '{manifest.get('id')}' is "
            f"missing its artifact path or checksum."
        )
    _sanitize_artifact_filename(artifact.get("filename", ""), agent_id)
    return version, artifact


# ---------------------------------------------------------------------------
# Backup / restore
# ---------------------------------------------------------------------------


def _snapshot_backup(agent_id: str, install_root: Path) -> None:
    """Move the current install dir to ``.backup/<id>/`` before an update."""
    install_dir = agent_install_dir(agent_id, install_root)
    if not install_dir.exists():
        return
    backup = _backup_dir(agent_id, install_root)
    if backup.exists():
        shutil.rmtree(backup)
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(install_dir), str(backup))
    logger.info("installer: snapshotted %s -> %s", install_dir, backup)


# ---------------------------------------------------------------------------
# Active-environment .pth priming (#2358)
#
# _hot_register (below) makes a freshly-installed wheel importable in the
# CALLING process only, via an in-memory sys.path mutation. Some callers
# never construct an AgentRegistry at all -- e.g. `gaia chat`'s CLI handler
# does a bare `from gaiapy.agent import GaiaAgent` (cli.py) -- so a
# later, unrelated `gaia` invocation using the SAME interpreter/venv would
# still fail to import a wheel agent installed by an earlier `gaia init`.
# Writing one absolute site-packages path per installed wheel agent into a
# shared `.pth` file in the ACTIVE environment's own site-packages closes
# that gap generically, with no call-site change required anywhere: Python's
# `site` module reads every `.pth` file at interpreter startup and appends
# each line to sys.path before user code runs.
# ---------------------------------------------------------------------------


def _default_active_env_site_packages() -> Path:
    """The current interpreter's own (active-environment) site-packages dir.

    This is deliberately NOT the isolated per-agent ``site-packages`` under
    ``install_root/<id>/`` -- it's the ambient environment's own
    (``sysconfig``'s ``purelib`` scheme path), the one Python's ``site``
    module scans for ``.pth`` files at interpreter startup.
    """
    return Path(sysconfig.get_path("purelib"))


def _read_pth_lines(pth_path: Path) -> List[str]:
    if not pth_path.exists():
        return []
    return [
        line
        for line in pth_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _write_pth_lines(pth_path: Path, lines: List[str]) -> None:
    """Write *lines* to *pth_path* atomically, so a crash mid-write never
    corrupts a ``.pth`` file other packages also rely on. Deletes the file
    entirely when *lines* is empty. Caller holds :func:`file_lock` on it."""
    if not lines:
        pth_path.unlink(missing_ok=True)
        return
    write_text_atomic(pth_path, "\n".join(lines) + "\n")


def _add_wheel_agent_to_active_env_path(
    site_packages: Path, active_env_site_packages: Optional[Path] = None
) -> None:
    """Add *site_packages* to the active environment's ``.pth`` file (idempotent).

    Raises:
        InstallError: If the ``.pth`` file cannot be written (permissions,
            missing directory, etc.) -- a wheel agent that isn't importable
            outside the installing process is a real, actionable failure, not
            one to silently swallow (CLAUDE.md fail-loudly).
    """
    target_dir = active_env_site_packages or _default_active_env_site_packages()
    pth_path = target_dir / ACTIVE_ENV_PTH_FILENAME
    line = str(site_packages)
    try:
        # Locked: two installs each re-writing the file from their own stale
        # copy would drop the other's line.
        with file_lock(pth_path):
            lines = _read_pth_lines(pth_path)
            if line in lines:
                return
            lines.append(line)
            _write_pth_lines(pth_path, lines)
        logger.info(
            "installer: added %s to %s (wheel agent importable in any new "
            "process using this environment)",
            line,
            pth_path,
        )
    except OSError as exc:
        raise InstallError(
            f"Could not write {pth_path} to make the newly installed wheel "
            f"agent at {site_packages} importable outside this process: "
            f"{exc}. Check write permissions on {target_dir}."
        ) from exc


def _remove_wheel_agent_from_active_env_path(
    site_packages: Path, active_env_site_packages: Optional[Path] = None
) -> None:
    """Remove *site_packages* from the active environment's ``.pth`` file.

    No-op if the file or the line is already absent (uninstall of an agent
    whose install predates this mechanism, or a repeated uninstall).

    Raises:
        InstallError: If the ``.pth`` file cannot be rewritten/removed.
    """
    target_dir = active_env_site_packages or _default_active_env_site_packages()
    pth_path = target_dir / ACTIVE_ENV_PTH_FILENAME
    line = str(site_packages)
    try:
        with file_lock(pth_path):
            lines = _read_pth_lines(pth_path)
            if line not in lines:
                return
            remaining = [entry for entry in lines if entry != line]
            _write_pth_lines(pth_path, remaining)
        logger.info("installer: removed %s from %s", line, pth_path)
    except OSError as exc:
        raise InstallError(
            f"Could not clean up {pth_path} after removing the wheel agent "
            f"at {site_packages}: {exc}."
        ) from exc


# ---------------------------------------------------------------------------
# Hot-register
# ---------------------------------------------------------------------------


def _hot_register(agent_id: str, install_dir: Path, language: str, registry) -> bool:
    """Register a freshly-installed Python agent into the live registry.

    Adds the install's ``site-packages`` to ``sys.path`` so entry-point
    discovery can find the new distribution, then asks the registry to rescan.
    Returns whether the agent is now registered. Best-effort: a failure here
    does not undo the on-disk install (the agent loads after a restart).
    """
    if language != "python":
        logger.info(
            "installer: %s is a native agent; it registers via the Electron "
            "process manager, not in-process",
            agent_id,
        )
        return False
    if registry is None:
        return False
    site_packages = install_dir / SITE_PACKAGES_DIRNAME
    try:
        sp = str(site_packages)
        if sp not in sys.path:
            sys.path.insert(0, sp)
        import importlib

        importlib.invalidate_caches()
        registry.discover_installed_agents()
    except Exception as exc:  # noqa: BLE001 - secondary effect; log, don't fail
        logger.warning("installer: hot-register failed for %s: %s", agent_id, exc)
        return False
    return registry.get(agent_id) is not None


def register_installed_sidecars(registry: Any) -> None:
    """Register the native flagship and hub-installed daemon sidecars (#2408).

    Bridges ``gaia.daemon.sidecars.spec.builtin_specs()`` (what the daemon can
    supervise, and the connector scopes it declares) with :func:`list_installed`
    (what is actually on disk) so a binary sidecar agent (e.g. email) is visible
    to the connectors grant flow and ``/api/agents`` without an importable
    wheel. A binary install has no site-packages to entry-point-scan, so
    :func:`_hot_register` never covers it.

    Called once at server startup (right after ``AgentRegistry.discover()``)
    and again the moment a binary sidecar finishes installing from the Hub
    panel, so neither trigger point leaves the registry stale until a
    restart. ``AgentRegistry.register_sidecar`` is itself idempotent against
    an already-registered bare id, so calling this repeatedly is safe.

    Best-effort at the :func:`list_installed` I/O boundary (mirrors
    ``AgentRegistry._prime_installed_wheel_agents_path``): a disk read
    failure should not hide the independently installed native engine.
    """
    if registry is None:
        return
    from gaia.daemon.sidecars import gaiacpp_fetch

    try:
        installed = list_installed()
    except Exception as exc:  # noqa: BLE001 - best-effort discovery step
        logger.warning(
            "installer: could not list installed agents for sidecar "
            "connector registration: %s",
            exc,
        )
        installed = {}

    for agent_id, spec in builtin_specs().items():
        if agent_id not in installed:
            # A native-only installation has no wheel or Hub sentinel. The
            # same check runs on startup and when a first chat refreshes the
            # registry after setup. Never register a damaged download.
            if agent_id != "gaia" or gaiacpp_fetch.ready_version() is None:
                continue
        registry.register_sidecar(
            agent_id,
            spec.display_name,
            spec.required_connections,
            description=spec.description,
            conversation_starters=list(spec.conversation_starters),
            category=spec.category,
            tags=list(spec.tags),
            icon=spec.icon,
            consumes_mcp_servers=spec.consumes_mcp_servers,
        )


# ---------------------------------------------------------------------------
# Security tier / native-agent trust
# ---------------------------------------------------------------------------


def requires_trust_ack(manifest: Dict[str, Any]) -> bool:
    """Whether installing *manifest* needs an explicit trust opt-in.

    True for any agent not in the ``verified`` tier — a non-AMD-verified package
    runs third-party code on the user's machine regardless of its language.
    """
    tier = manifest.get("security_tier", DEFAULT_SECURITY_TIER)
    return tier != VERIFIED_TIER


def ensure_trust_ack(agent_id: str, manifest: Dict[str, Any], *, trusted: bool) -> None:
    """Raise :class:`TrustRequiredError` if trust is needed but not acknowledged.

    No-op for ``verified`` agents. Called both by the router (synchronous 403)
    and :func:`install` (defense in depth).
    """
    if trusted or not requires_trust_ack(manifest):
        return
    tier = manifest.get("security_tier", DEFAULT_SECURITY_TIER)
    raise TrustRequiredError(
        f"'{agent_id}' is a non-verified agent in the '{tier}' security tier. "
        f"It runs third-party code on your machine, so it is not installed "
        f"automatically. Re-install with explicit trust (trusted=true, or the "
        f"UI's 'Trust & Install' confirmation) only if you trust its publisher. "
        f"See https://amd-gaia.ai/docs/spec/agent-hub-restructure."
    )


# ---------------------------------------------------------------------------
# Public: install
# ---------------------------------------------------------------------------


@dataclass
class InstallResult:
    """Outcome of a successful :func:`install`."""

    id: str
    version: str
    language: str
    path: Path
    updated: bool
    hot_registered: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "language": self.language,
            "path": str(self.path),
            "updated": self.updated,
            "hot_registered": self.hot_registered,
        }


def _install_source(
    agent_id: str,
    version: Optional[str],
    manifest: Optional[Dict[str, Any]],
    base_url: str,
    fetcher: catalog_mod.Fetcher,
):
    """The manifest, download origin and RC source :func:`install` uses."""
    rc_source = None
    if version is None:
        try:
            rc_fetcher = fetcher
            if fetcher is catalog_mod.fetch_bytes:
                rc_fetcher = functools.partial(
                    catalog_mod.fetch_bytes,
                    timeout=prerelease_mod.MANIFEST_READ_TIMEOUT_SECONDS,
                )
            rc_source = prerelease_mod.flagship_source(agent_id, fetcher=rc_fetcher)
        except prerelease_mod.PrereleaseFlagshipError as exc:
            raise InstallError(str(exc)) from exc
    if rc_source is not None:
        return rc_source.manifest, rc_source.base_url, rc_source
    if manifest is None:
        manifest = catalog_mod.fetch_manifest(
            agent_id, base_url=base_url, fetcher=fetcher
        )
    return manifest, base_url, None


def _machine_gate(
    manifest: Dict[str, Any], artifact: Dict[str, Any], install_root: Path
) -> None:
    """Refuse a machine the manifest's requirements rule out, or a full disk."""
    report = check_compatibility(
        manifest.get("requirements"),
        download_size_bytes=artifact.get("size_bytes", 0),
        install_dir=install_root,
        artifact_kind=artifact.get("artifact_kind", ARTIFACT_KIND_WHEEL),
    )
    if not report.compatible:
        blockers = "; ".join(report.blockers)
        if not report.disk_ok:
            raise DiskSpaceError(blockers)
        raise CompatibilityError(blockers)


def no_build_reason(
    agent_id: str,
    *,
    base_url: Optional[str] = None,
    fetcher: Optional[catalog_mod.Fetcher] = None,
    platform_key: Optional[str] = None,
    install_root: Optional[Path] = None,
) -> Optional[str]:
    """Why :func:`install` would find no build of *agent_id* for this machine.

    ``None`` when it has one. Runs install's own source, version, artifact and
    machine checks, downloading nothing; these are the refusals
    ``gaia init`` treats as "no build for this machine" rather than a failure.

    Raises:
        catalog_mod.CatalogError, InstallError, requests.RequestException: the
            question could not be answered (hub unreachable, malformed
            manifest, no version this core runs).
    """
    fetcher = fetcher or catalog_mod.fetch_bytes
    base_url = (base_url or catalog_mod.get_hub_base_url()).rstrip("/")
    manifest, _, _ = _install_source(agent_id, None, None, base_url, fetcher)
    try:
        _, artifact = _resolve_version(manifest, None, platform_key=platform_key)
        _machine_gate(manifest, artifact, install_root or default_install_root())
    except (UnsupportedPlatformError, CompatibilityError) as exc:
        return str(exc)
    return None


def install(
    agent_id: str,
    *,
    version: Optional[str] = None,
    manifest: Optional[Dict[str, Any]] = None,
    base_url: Optional[str] = None,
    fetcher: Optional[catalog_mod.Fetcher] = None,
    run_pip: Optional[PipRunner] = None,
    install_root: Optional[Path] = None,
    registry: Any = None,
    skip_compatibility_check: bool = False,
    trusted: bool = False,
    platform_key: Optional[str] = None,
    active_env_site_packages: Optional[Path] = None,
    slot: Optional[InstallSlot] = None,
) -> InstallResult:
    """Download, verify, and install an agent from the hub.

    A release-candidate core installs the flagship (``gaia``) from its own
    GitHub pre-release instead of the hub whenever *version* is not given --
    including when a hub *manifest* was passed in. See :mod:`gaia.hub.prerelease`.

    Args:
        agent_id: Hub agent id to install.
        version: Specific version to install; defaults to the manifest's latest.
        manifest: Pre-fetched per-agent manifest; fetched from the hub if absent.
        base_url / fetcher: Hub origin + HTTP fetcher (injectable for tests).
        run_pip: ``uv pip install`` runner (injectable for tests).
        install_root: Install root; defaults to ``~/.gaia/agents``.
        registry: Live :class:`AgentRegistry` to hot-register into.
        skip_compatibility_check: Skip the platform/disk gate (tests/forced).
        trusted: Explicit opt-in to install a non-verified agent. Required for
            any ``community``/``experimental`` package (of any language).
        platform_key: Artifact-filename platform key (``win32-x64`` etc.) used
            to select among ``versions[v].artifacts[]``; defaults to the real
            host's key (injectable for tests).
        active_env_site_packages: Where to write the ``.pth`` entry that makes
            a wheel install importable by ANY later process using this same
            interpreter/venv (not just the calling process); defaults to this
            interpreter's own site-packages (``sysconfig``'s ``purelib``).
            Injectable so tests don't write into the real active environment.
        slot: A slot the caller already claimed with :func:`claim_install_slot`.
            The install runs under it, and the caller still releases it.

    Raises:
        InstallInProgressError, ChecksumError, DiskSpaceError,
        CompatibilityError, TrustRequiredError, InstallError.
        SkillHumanOnlyError: an agent tool, not the user, is running it.
    """
    from gaia.skills.human_only import AGENT_INSTALL_MESSAGE, require_user_terminal

    require_user_terminal("gaia agent install", AGENT_INSTALL_MESSAGE)
    refuse_retired_agent(agent_id)
    fetcher = fetcher or catalog_mod.fetch_bytes
    run_pip = run_pip or _default_run_pip
    root = install_root or default_install_root()
    base_url = (base_url or catalog_mod.get_hub_base_url()).rstrip("/")

    with _install_slot(agent_id, root, slot):
        _set_progress(
            agent_id, status="running", phase="resolving", percent=5, version=version
        )
        try:
            manifest, base_url, rc_source = _install_source(
                agent_id, version, manifest, base_url, fetcher
            )
            language = manifest.get("language", "python")

            # Trust gate — refuse any non-verified package unless the caller
            # explicitly opted in (defense in depth; the router also enforces
            # this synchronously for a clean 403).
            ensure_trust_ack(agent_id, manifest, trusted=trusted)

            # Deprecation is non-fatal but must be loud: a deprecated agent may
            # be unmaintained or superseded.
            if manifest.get("deprecated"):
                logger.warning(
                    "installer: '%s' is deprecated and may be unmaintained or "
                    "superseded; installing anyway",
                    agent_id,
                )

            resolved_version, artifact = _resolve_version(
                manifest, version, platform_key=platform_key
            )
            artifact_kind = artifact.get("artifact_kind", ARTIFACT_KIND_WHEEL)
            if artifact_kind == ARTIFACT_KIND_WHEEL and is_frozen():
                raise InstallError(
                    f"'{agent_id}' {resolved_version} ships as a Python package, "
                    "and this GAIA build can't install packages: it runs agents "
                    "that ship as binaries. A wheel agent needs GAIA installed "
                    "from PyPI or source; see "
                    "https://amd-gaia.ai/docs/guides/custom-agent."
                )
            effective_platform_key = platform_key or current_platform_key()

            # --- compatibility / disk gate ---
            _set_progress(
                agent_id,
                status="running",
                phase="checking",
                percent=10,
                version=resolved_version,
            )
            if not skip_compatibility_check:
                _machine_gate(manifest, artifact, root)

            # --- download + verify ---
            _set_progress(
                agent_id,
                status="running",
                phase="downloading",
                percent=30,
                version=resolved_version,
            )
            artifact_url = f"{base_url}/{artifact['path']}"
            artifact_bytes = _download_and_verify(
                artifact_url, artifact["sha256"], fetcher
            )

            _set_progress(
                agent_id,
                status="running",
                phase="installing",
                percent=60,
                version=resolved_version,
            )

            # --- backup before update ---
            # Binary installs skip the dir-level snapshot: a move would
            # relocate a live sidecar's own cache dir out from under it. The
            # replace happens in place instead (see _install_binary_artifact).
            updated = read_sentinel(agent_id, root) is not None
            if updated and artifact_kind != ARTIFACT_KIND_BINARY:
                _snapshot_backup(agent_id, root)

            install_dir = agent_install_dir(agent_id, root)
            generic_name = ""
            try:
                install_dir.mkdir(parents=True, exist_ok=True)
                if artifact_kind == ARTIFACT_KIND_BINARY:
                    generic_name = _generic_binary_name(
                        artifact["filename"], effective_platform_key
                    )
                    _install_binary_artifact(artifact_bytes, generic_name, install_dir)
                elif language == "python":
                    _install_context.agent_id = agent_id
                    try:
                        _install_python_artifact(
                            artifact_bytes, artifact["filename"], install_dir, run_pip
                        )
                    finally:
                        _install_context.agent_id = None
                else:
                    _install_cpp_artifact(
                        artifact_bytes, artifact["filename"], install_dir
                    )
                _write_agent_yaml(
                    agent_id,
                    resolved_version,
                    install_dir,
                    base_url,
                    fetcher,
                    url=rc_source.agent_yaml_url if rc_source else None,
                )
                # Prime the ACTIVE environment (not just this process) so a
                # later, unrelated `gaia` invocation using the same
                # interpreter/venv can import this wheel too (#2358) — closes
                # the gap for call sites that never touch AgentRegistry (e.g.
                # `gaia chat`'s hardcoded `import gaiapy`).
                if artifact_kind == ARTIFACT_KIND_WHEEL:
                    _add_wheel_agent_to_active_env_path(
                        install_dir / SITE_PACKAGES_DIRNAME,
                        active_env_site_packages,
                    )
                # LAST, after everything that can fail. The sentinel is what
                # every later command reads as "this agent is installed", so
                # writing it earlier left a first install that died on an
                # unwritable site-packages looking installed and importable
                # nowhere (#3549).
                _write_sentinel(
                    agent_id,
                    resolved_version,
                    language,
                    artifact["sha256"],
                    install_dir,
                    artifact_kind=artifact_kind,
                    executable=generic_name,
                )
            except Exception as failure:
                try:
                    # Install failed mid-write — restore the backup if we made
                    # one so the user is left with a working previous version,
                    # not a stub.
                    _restore_backup_if_present(agent_id, root)
                    # Only a FIRST install is cleared. "No backup" is not the
                    # same question: binary agents deliberately skip the
                    # snapshot (they are replaced in place so a running
                    # sidecar's data directory is not moved out from under it),
                    # so treating a missing backup as a first install would
                    # delete a working binary agent and its sidecar state on a
                    # failed UPDATE — most likely when the agent is running and
                    # its executable cannot be replaced.
                    if not updated:
                        _clear_failed_install(agent_id, root)
                except InstallError as cleanup:
                    # The rollback's own problem must not hide why it ran.
                    raise InstallError(f"{failure} Also: {cleanup}") from failure
                raise

            # --- hot-register ---
            _set_progress(
                agent_id,
                status="running",
                phase="registering",
                percent=90,
                version=resolved_version,
            )
            # Binary installs have no site-packages to scan (nothing for
            # _hot_register), regardless of the manifest's declared language —
            # bridge it into the registry directly instead, so a sidecar
            # agent's connector grants work without a server restart (#2408).
            if artifact_kind == ARTIFACT_KIND_BINARY:
                register_installed_sidecars(registry)
                hot = registry is not None and registry.get(agent_id) is not None
            else:
                hot = _hot_register(agent_id, install_dir, language, registry)

            # NOTE: the backup snapshot is intentionally retained after a
            # successful update so rollback() can restore the prior version. It
            # is overwritten by the next update's snapshot and cleared on
            # uninstall.

            _set_progress(
                agent_id,
                status="completed",
                phase="completed",
                percent=100,
                version=resolved_version,
            )
            return InstallResult(
                id=agent_id,
                version=resolved_version,
                language=language,
                path=install_dir,
                updated=updated,
                hot_registered=hot,
            )
        except InstallInProgressError:
            raise
        except Exception as exc:
            _set_progress(
                agent_id,
                status="failed",
                phase="failed",
                percent=0,
                version=version,
                error=str(exc),
            )
            raise


def _write_sentinel(
    agent_id: str,
    version: str,
    language: str,
    sha256: str,
    install_dir: Path,
    *,
    artifact_kind: str = ARTIFACT_KIND_WHEEL,
    executable: str = "",
) -> None:
    sentinel = InstalledAgent(
        id=agent_id,
        version=version,
        language=language,
        installed_at=datetime.now(timezone.utc).isoformat(),
        artifact_sha256=sha256,
        path=install_dir,
        artifact_kind=artifact_kind,
        executable=executable,
    )
    (install_dir / SENTINEL_NAME).write_text(
        json.dumps(sentinel.to_dict(), indent=2), encoding="utf-8"
    )


def _write_agent_yaml(
    agent_id: str,
    version: str,
    install_dir: Path,
    base_url: str,
    fetcher: catalog_mod.Fetcher,
    *,
    url: Optional[str] = None,
) -> None:
    """Fetch the version's ``gaia-agent.yaml`` into the install dir.

    Best-effort: the manifest already carries identity, so a missing yaml does
    not fail the install — but we log it so a broken hub object is visible.
    *url* overrides the hub path (a release candidate's pre-release asset).
    """
    url = url or f"{base_url}/agents/{agent_id}/{version}/gaia-agent.yaml"
    try:
        data = fetcher(url)
    except Exception as exc:  # noqa: BLE001 - optional asset
        logger.warning("installer: could not fetch %s: %s", url, exc)
        return
    (install_dir / "gaia-agent.yaml").write_bytes(data)


# ---------------------------------------------------------------------------
# Public: uninstall
# ---------------------------------------------------------------------------


def uninstall(
    agent_id: str,
    *,
    install_root: Optional[Path] = None,
    registry: Any = None,
    active_env_site_packages: Optional[Path] = None,
    slot: Optional[InstallSlot] = None,
) -> None:
    """Remove a hub-installed agent.

    Args:
        active_env_site_packages: Where the ``.pth`` entry added at install
            time lives; defaults to this interpreter's own site-packages.
            Injectable so tests don't touch the real active environment.
        slot: A slot the caller already claimed with :func:`claim_install_slot`;
            the caller still releases it.

    Raises:
        NotInstalledError: If the agent is not installed.
    """
    root = install_root or default_install_root()
    with _install_slot(agent_id, root, slot):
        _uninstall_locked(agent_id, root, registry, active_env_site_packages)


def _uninstall_locked(
    agent_id: str,
    root: Path,
    registry: Any,
    active_env_site_packages: Optional[Path],
) -> None:
    install_dir = agent_install_dir(agent_id, root)
    installed = read_sentinel(agent_id, root)
    if installed is None:
        raise NotInstalledError(
            f"'{agent_id}' is not installed (no {SENTINEL_NAME} at {install_dir})."
        )
    try:
        shutil.rmtree(install_dir)
    except PermissionError as exc:
        raise InstallError(
            f"Could not remove '{agent_id}': {exc}. It appears to be running — "
            f"close it and retry."
        ) from exc
    if installed.artifact_kind == ARTIFACT_KIND_WHEEL:
        _remove_wheel_agent_from_active_env_path(
            install_dir / SITE_PACKAGES_DIRNAME, active_env_site_packages
        )
    _discard_backup(agent_id, root)
    if registry is not None:
        _deregister(agent_id, registry)
    logger.info("installer: uninstalled %s", agent_id)


# ---------------------------------------------------------------------------
# Public: rollback
# ---------------------------------------------------------------------------


def rollback(
    agent_id: str,
    *,
    install_root: Optional[Path] = None,
    registry: Any = None,
) -> InstalledAgent:
    """Restore the pre-update snapshot from ``.backup/<id>/``.

    Raises:
        InstallError: If there is no backup to restore.
    """
    root = install_root or default_install_root()
    with _install_slot(agent_id, root):
        return _rollback_locked(agent_id, root, registry)


def _rollback_locked(agent_id: str, root: Path, registry: Any) -> InstalledAgent:
    current = read_sentinel(agent_id, root)
    if current is not None and current.artifact_kind == ARTIFACT_KIND_BINARY:
        raise InstallError(
            f"Rollback is not supported for '{agent_id}' (a binary install) — "
            f"no backup is kept, to avoid disturbing a running sidecar. "
            f"Re-install the version you want instead."
        )
    backup = _backup_dir(agent_id, root)
    if not backup.exists():
        raise InstallError(
            f"No backup to roll back to for '{agent_id}'. A backup is only "
            f"created when updating an already-installed agent."
        )
    install_dir = agent_install_dir(agent_id, root)
    if install_dir.exists():
        shutil.rmtree(install_dir)
    shutil.move(str(backup), str(install_dir))
    logger.info("installer: rolled back %s from backup", agent_id)

    restored = read_sentinel(agent_id, root)
    if restored is None:
        raise InstallError(
            f"Rollback for '{agent_id}' restored a directory with no "
            f"{SENTINEL_NAME} sentinel; the backup is corrupt."
        )
    if registry is not None:
        _hot_register(agent_id, install_dir, restored.language, registry)
    return restored


# ---------------------------------------------------------------------------
# Backup helpers
# ---------------------------------------------------------------------------


def _discard_backup(agent_id: str, install_root: Path) -> None:
    backup = _backup_dir(agent_id, install_root)
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)


def _remove_failed_dir(install_dir: Path, keep: Optional[Path] = None) -> None:
    """Delete a failed install's directory, or fail naming what is left.

    A process still holding a file (a pip child that outlived its kill) makes
    the delete partial. Restoring a backup into a directory that still exists
    would nest it inside (``demo/demo``), so that is refused, loudly.
    """
    if not install_dir.exists():
        return
    try:
        shutil.rmtree(install_dir)
    except OSError as e:
        kept = f" The previous version is kept at {keep}." if keep else ""
        raise InstallError(
            f"Could not remove the failed install at {install_dir}: {e}. A "
            f"process may still be using it; close it (or restart), delete "
            f"that directory, then retry.{kept}"
        ) from e
    if install_dir.exists():
        raise InstallError(
            f"{install_dir} still exists after removing the failed install. "
            f"Delete it, then retry."
            + (f" The previous version is kept at {keep}." if keep else "")
        )


def _restore_backup_if_present(agent_id: str, install_root: Path) -> bool:
    """Roll back to the previous version. True when a backup was restored.

    A binary agent has no backup even on an update — it is replaced in place —
    so ``False`` here does NOT mean "there was nothing installed before".
    """
    backup = _backup_dir(agent_id, install_root)
    if not backup.exists():
        return False
    install_dir = agent_install_dir(agent_id, install_root)
    _remove_failed_dir(install_dir, keep=backup)
    shutil.move(str(backup), str(install_dir))
    logger.info("installer: restored %s from backup after failed install", agent_id)
    return True


def _clear_failed_install(agent_id: str, install_root: Path) -> None:
    """Remove a first install that failed, so nothing reads it as present.

    There is no previous version to fall back to, and a sentinel left behind
    makes every later command believe the agent is installed while nothing can
    import it (#3549). Re-running the install would not clear it either — the
    record looks valid.
    """
    install_dir = agent_install_dir(agent_id, install_root)
    if not install_dir.exists():
        return
    _remove_failed_dir(install_dir)
    logger.info(
        "installer: removed the failed first install of %s so it is not "
        "reported as installed",
        agent_id,
    )


def _deregister(agent_id: str, registry: Any) -> None:
    """Remove an agent from the live registry (best-effort)."""
    try:
        # pylint: disable=protected-access
        with registry._lock:  # noqa: SLF001
            registry._agents.pop(agent_id, None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("installer: could not deregister %s: %s", agent_id, exc)


# ---------------------------------------------------------------------------
# Setup executor: progressive, resumable, parallel multi-agent install (#468)
# ---------------------------------------------------------------------------
#
# ``run_setup`` installs several agents in one pass with three properties the
# single-agent ``install`` does not provide on its own:
#
# * **Progressive** — steps run smallest-download-first so a minimal agent is
#   usable while larger ones keep downloading.
# * **Resumable** — every step transition is persisted to a JSON state file
#   (``~/.gaia/setup_state.json``). A crashed/interrupted run re-reads it and
#   skips already-``completed`` steps instead of re-downloading them.
# * **Parallel** — downloads run with *bounded* concurrency (independent agents
#   are safe to fetch at once); a failed step does not block the others.

# Step lifecycle states for the resumable setup state file.
STEP_PENDING = "pending"
STEP_RUNNING = "running"
STEP_COMPLETED = "completed"
STEP_FAILED = "failed"

# Default parallel-download bound. Conservative: enough to overlap a small fast
# download with a large slow one without saturating a typical home connection.
DEFAULT_MAX_PARALLEL = 2


def default_setup_state_path(install_root: Optional[Path] = None) -> Path:
    """Path of the resumable setup state file.

    Lives next to the install root's parent (``~/.gaia/setup_state.json``) so it
    survives across the per-agent install dirs it coordinates.
    """
    root = install_root or default_install_root()
    return root.parent / "setup_state.json"


@dataclass
class SetupStep:
    """One agent install within a :func:`run_setup` plan."""

    agent_id: str
    version: Optional[str] = None
    size_bytes: int = 0
    status: str = STEP_PENDING
    error: Optional[str] = None
    completed_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "version": self.version,
            "size_bytes": self.size_bytes,
            "status": self.status,
            "error": self.error,
            "completed_at": self.completed_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SetupStep":
        return cls(
            agent_id=data["agent_id"],
            version=data.get("version"),
            size_bytes=data.get("size_bytes", 0),
            status=data.get("status", STEP_PENDING),
            error=data.get("error"),
            completed_at=data.get("completed_at"),
        )


@dataclass
class SetupResult:
    """Outcome of :func:`run_setup`."""

    steps: List[SetupStep] = field(default_factory=list)

    @property
    def completed(self) -> List[str]:
        return [s.agent_id for s in self.steps if s.status == STEP_COMPLETED]

    @property
    def failed(self) -> List[str]:
        return [s.agent_id for s in self.steps if s.status == STEP_FAILED]

    @property
    def all_ok(self) -> bool:
        return all(s.status == STEP_COMPLETED for s in self.steps)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "steps": [s.to_dict() for s in self.steps],
            "completed": self.completed,
            "failed": self.failed,
            "all_ok": self.all_ok,
        }


def _artifact_size(manifest: Dict[str, Any], version: Optional[str]) -> int:
    """Best-effort download size for ordering (0 if it can't be resolved)."""
    try:
        _, artifact = _resolve_version(manifest, version)
        return int(artifact.get("size_bytes", 0) or 0)
    except InstallError:
        return 0


def read_setup_state(path: Path) -> Optional[Dict[str, Any]]:
    """Read the resumable setup state file, or ``None`` if absent/corrupt."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("installer: unreadable setup state %s: %s", path, exc)
        return None
    return data if isinstance(data, dict) else None


def _write_setup_state(path: Path, steps: List[SetupStep]) -> None:
    payload = {
        "status": (
            STEP_COMPLETED
            if all(s.status == STEP_COMPLETED for s in steps)
            else STEP_RUNNING
        ),
        "steps": [s.to_dict() for s in steps],
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError as exc:
        # A state-write failure must not abort an otherwise-fine install, but it
        # does break resume — so it is logged loudly, not swallowed silently.
        logger.warning("installer: could not write setup state %s: %s", path, exc)


def run_setup(
    manifests: Dict[str, Dict[str, Any]],
    *,
    versions: Optional[Dict[str, Optional[str]]] = None,
    max_parallel: int = DEFAULT_MAX_PARALLEL,
    resume: bool = True,
    state_path: Optional[Path] = None,
    install_root: Optional[Path] = None,
    fetcher: Optional[catalog_mod.Fetcher] = None,
    run_pip: Optional[PipRunner] = None,
    registry: Any = None,
    skip_compatibility_check: bool = False,
    installer_fn: Optional[Callable[..., InstallResult]] = None,
) -> SetupResult:
    """Install several agents progressively, resumably, and in parallel.

    Args:
        manifests: ``{agent_id: manifest}`` for every agent to install. Passing
            manifests in keeps this function offline-testable (no catalog fetch).
        versions: Optional ``{agent_id: version}`` overrides (default: latest).
        max_parallel: Bound on concurrent installs (must be >= 1).
        resume: When True, completed steps recorded in *state_path* are skipped.
        state_path: Resumable state file (default: ``~/.gaia/setup_state.json``).
        install_root: Install root passed through to each :func:`install`.
        fetcher / run_pip / registry / skip_compatibility_check: forwarded to
            :func:`install`.
        installer_fn: Injectable install callable (defaults to :func:`install`);
            tests use it to assert the concurrency bound without real downloads.

    Returns:
        A :class:`SetupResult` listing each step's final status. A failed step
        does not abort the others (independent agents stay independent).
    """
    if max_parallel < 1:
        raise InstallError("max_parallel must be >= 1.")
    versions = versions or {}
    install_fn = installer_fn or install
    state_path = state_path or default_setup_state_path(install_root)

    # Build the plan: smallest download first so a minimal agent is usable while
    # larger ones keep going (progressive capability unlock, #468).
    steps = [
        SetupStep(
            agent_id=aid,
            version=versions.get(aid),
            size_bytes=_artifact_size(manifest, versions.get(aid)),
        )
        for aid, manifest in manifests.items()
    ]
    steps.sort(key=lambda s: (s.size_bytes, s.agent_id))

    # Resume: mark steps already completed in a prior run so we skip them.
    if resume:
        prior = read_setup_state(state_path)
        if prior:
            done = {
                s["agent_id"]
                for s in prior.get("steps", [])
                if s.get("status") == STEP_COMPLETED
            }
            for step in steps:
                if step.agent_id in done:
                    step.status = STEP_COMPLETED

    _write_setup_state(state_path, steps)

    state_lock = threading.Lock()

    def _persist() -> None:
        with state_lock:
            _write_setup_state(state_path, steps)

    def _run_step(step: SetupStep) -> None:
        if step.status == STEP_COMPLETED:
            logger.info("installer: setup skipping completed step %s", step.agent_id)
            return
        with state_lock:
            step.status = STEP_RUNNING
        _persist()
        try:
            install_fn(
                step.agent_id,
                version=step.version,
                manifest=manifests[step.agent_id],
                fetcher=fetcher,
                run_pip=run_pip,
                install_root=install_root,
                registry=registry,
                skip_compatibility_check=skip_compatibility_check,
            )
        except Exception as exc:  # noqa: BLE001 - recorded per-step; others go on
            with state_lock:
                step.status = STEP_FAILED
                step.error = str(exc)
            _persist()
            logger.warning("installer: setup step %s failed: %s", step.agent_id, exc)
            return
        with state_lock:
            step.status = STEP_COMPLETED
            step.completed_at = datetime.now(timezone.utc).isoformat()
        _persist()

    pending = [s for s in steps if s.status != STEP_COMPLETED]
    if pending:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=max_parallel) as pool:
            list(pool.map(_run_step, pending))

    _persist()
    return SetupResult(steps=steps)
