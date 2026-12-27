# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Private, per-install Lemonade Server for GAIA.

Upstream ships an "embeddable" Lemonade build: a ``lemond`` daemon plus a
``lemonade`` HTTP client, with no installer, no tray app and no machine-wide
state. This module takes that artifact from the copy the desktop app ships, or
downloads it, unpacks it under ``~/.gaia``, and runs it on a private port behind
a generated API key.

The point is a GAIA that carries its own inference server: ``gaia init``
installs and starts this one, and a system-wide Lemonade install is never
used unless ``LEMONADE_BASE_URL`` points at it.

Layout under ``$GAIA_HOME/lemonade`` (``~/.gaia/lemonade`` by default)::

    dist/<version>/     unpacked artifact (lemond, lemonade, resources/)
    cache/              lemond cache_dir -- downloaded backends live in bin/
    config/config.json  lemond config_dir
    state.json          the running instance: pid, port, API key, version, owner
    last_port.json      the port the last start used, preferred by the next one
    lemond.log          daemon stdout/stderr

``cache/`` and ``config/`` are deliberately *not* versioned: backends run from
141 MB (llama.cpp CPU + Vulkan) to 4.3 GB (ROCm, which also pulls a per-GPU
TheRock runtime), and re-downloading them on every Lemonade bump is not
acceptable. lemond invalidates stale binaries itself via the
``clear_bin_if_lemonade_below`` pin in its ``backend_versions.json``.
"""

import errno
import functools
import hashlib
import json
import math
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from gaia.env import child_env
from gaia.home import runtime_home as gaia_home
from gaia.llm.display_adapters import iter_display_adapters
from gaia.logger import get_logger
from gaia.this_pc import urlopen
from gaia.utils.archive import ArchiveError, safe_extract
from gaia.utils.file_lock import (
    read_bytes_retrying,
    replace_retrying,
    write_text_atomic,
)
from gaia.utils.process_tree import taskkill_exe
from gaia.utils.terminal import (
    background_popen_kwargs,
    popen_outliving_job,
    windows_hidden_popen_kwargs,
)
from gaia.version import LEMONADE_VERSION, parse_version

log = get_logger(__name__)

GITHUB_RELEASE_BASE = "https://github.com/lemonade-sdk/lemonade/releases/download"

#: Set by GAIA's credentials file: LEMONADE_BASE_URL/LEMONADE_API_KEY in this
#: environment describe GAIA's own server, not one the user runs.
EMBEDDED_ENV_MARKER = "GAIA_LEMONADE_EMBEDDED"
RELEASES_PAGE = "https://github.com/lemonade-sdk/lemonade/releases"

#: Directory holding the archive the desktop app ships, set by its main.cjs. The
#: filename carries the version, so a gaia upgraded past that copy finds nothing
#: there and downloads.
BUNDLED_ARCHIVE_DIR_ENV = "GAIA_BUNDLED_LEMONADE_DIR"

# (platform.system(), normalized machine) -> asset name template.
_ASSET_TEMPLATES: Dict[Tuple[str, str], str] = {
    ("Windows", "x86_64"): "lemonade-embeddable-{version}-windows-x64.zip",
    ("Linux", "x86_64"): "lemonade-embeddable-{version}-ubuntu-x64.tar.gz",
    ("Linux", "aarch64"): "lemonade-embeddable-{version}-ubuntu-arm64.tar.gz",
    ("Darwin", "aarch64"): "lemonade-embeddable-{version}-macos-arm64.tar.gz",
}

_MACHINE_ALIASES = {
    "amd64": "x86_64",
    "x86_64": "x86_64",
    "arm64": "aarch64",
    "aarch64": "aarch64",
}

# SHA-256 of every embeddable asset for LEMONADE_VERSION, as published by the
# GitHub release API. Bumping LEMONADE_VERSION without refreshing these makes
# install() fail loudly; tests/integration/test_lemonade_embeddable_assets.py
# checks them against the live release so CI catches the omission first.
EMBEDDABLE_SHA256: Dict[str, str] = {
    "lemonade-embeddable-2026.51.5-windows-x64.zip": "b5ed4b324870479b33ea0c0aeb0c1c8c96ed3f056c2ae32b2e88f60c33b2c889",
    "lemonade-embeddable-2026.51.5-ubuntu-x64.tar.gz": "aacdf5e1cc4e4ec963013eedc5525fdf762cf9f06ed5ee983c5831ecd8c50898",
    "lemonade-embeddable-2026.51.5-ubuntu-arm64.tar.gz": "33138464c784c8ed48a7903d7ccafe82fbeac59614e56e6adf63c0fc150b8e92",
    "lemonade-embeddable-2026.51.5-macos-arm64.tar.gz": "b4154c1c59279524b090e62abf42d0e24f71ebc1c8c6c1368369daf2e02826ec",
}

# lemond reads these from <config_dir>/config.json.
#
# broadcast=false keeps the private instance off the UDP discovery beacon, so a
# stray `lemonade` CLI on the machine does not attach to GAIA's server.
#
# Deliberately absent: no_fetch_executables. Setting it true collapses the
# advertised catalogue from 204 models to the 4 runnable by built-in backends,
# which would break `gaia download` for everything else. write_config() merges
# over the existing file, so it strips this key rather than merely not adding it.
# auto_evict=false is pinned rather than inherited. Lemonade v2026.39.1 added
# VRAM auto-eviction and defaults it off today, but it is a new knob and GAIA's
# residency model rests on which way it points.
#
# GAIA assumes a chat model and an embedder stay co-resident: RAGSDK scopes its
# embedder unload so a global /unload cannot take the chat model with it (#1544),
# and ModelSlotBroker serialises sidecar loads so they do not race the slot.
# Eviction under VRAM pressure is that same failure arriving from underneath.
# Under pressure the choice is a loud load failure or a silent eviction that
# resurfaces as a cold reload or a truncated answer; fail-loudly takes the loud
# one. Turning it on is a real option for VRAM-constrained machines, but it needs
# measurement on AMD GPU hardware first (#4170).
#
# auto_evict_threshold_pct is inert while this is false, so it is left unset
# rather than stated and ignored.
_LEMOND_CONFIG = {
    "config_version": 2,
    "host": "localhost",
    "broadcast": False,
    "auto_evict": False,
}
_LEMOND_STRIPPED_KEYS = ("no_fetch_executables",)


def _lemond_config(ctx_size: Optional[int] = None) -> Dict[str, object]:
    """The config GAIA writes for its private instance.

    ``global_timeout`` is the per-request budget. Lemonade 11.9.0 made it
    configurable, defaulting to 600s, which is short for the window GAIA pins: a
    long document is one large prefill, and 65536 tokens on a slow machine does
    not finish in ten minutes — the request dies and the answer is truncated.

    The value comes from ``request_budget_seconds`` so the server and the client
    that talks to it cannot be set to disagree.
    """
    from gaia.llm.lemonade_client import request_budget_seconds

    return {**_LEMOND_CONFIG, "global_timeout": request_budget_seconds(ctx_size)}


def _models_dir() -> str:
    """The models folder chosen in setup, else Lemonade's Hugging Face default."""
    from gaia.config import GaiaConfig
    from gaia.llm.models_folder import DEFAULT_MODELS_DIR

    return GaiaConfig.load().lemonade_models_dir or DEFAULT_MODELS_DIR


_HEALTH_PATH = "/api/v1/health"
# Long enough for a slow link to download and unpack the embeddable artifact.
_INSTALL_LOCK_TIMEOUT = 1800.0
# lemond's liveness route: no auth, and unlike /health it takes no router lock,
# so it still answers while a model load or eviction holds that lock.
_LIVE_PATH = "/live"
_HEALTH_TIMEOUT = 3.0
_START_TIMEOUT = 60.0
# Starts on a port GAIA chose; another program can take it before lemond binds.
_PORT_ATTEMPTS = 3
# A retry needs at least this long left to start and answer.
_MIN_RETRY_SECONDS = 5.0
# A busy server whose backends did nothing for this long is wedged.
_QUIET_SECONDS = 300
# Before a stuck verdict, sample again: after sleep or hibernate the counters
# were frozen while the clock ran, and they move again within seconds of waking.
_RESAMPLE_SECONDS = 3.0
_STOP_TIMEOUT = 20.0
_DOWNLOAD_TIMEOUT = 300


#: What :meth:`EmbeddedLemonade._identify` makes of a recorded pid.
OWN = "own"
OTHER = "other"
UNKNOWN = "unknown"


class EmbeddedLemonadeError(RuntimeError):
    """An embedded Lemonade operation failed. Message names the remedy."""


class EmbeddedLemonadeNotAnswering(EmbeddedLemonadeError):
    """The recorded server process is up but not answering. Nothing was started
    or stopped, so asking again later may find it back."""


class EmbeddedLemonadeOwnedElsewhere(EmbeddedLemonadeError):
    """Another running GAIA daemon owns the server, so it was left running."""


class EmbeddedLemonadeExitedError(EmbeddedLemonadeError):
    """lemond quit during start, not over its port: often damaged files."""


class FedoraOpenSSL3Missing(EmbeddedLemonadeError):
    """Reinstalling lemond cannot supply Fedora's missing system libraries."""

    def __init__(self, message: str, *, ostree: bool):
        self.ostree = ostree
        tool = "rpm-ostree" if ostree else "dnf"
        retry = "Restart your PC, then try again." if ostree else "Then try again."
        super().__init__(
            f"GAIA needs OpenSSL 3 on Fedora 45. Run `sudo {tool} install openssl3-libs`. "
            f"{retry}\n{message}"
        )


class _PortTaken(Exception):
    """lemond exited because another program holds the port it was given."""

    def __init__(self, port: int):
        super().__init__(f"port {port} is held by another program")
        self.port = port


class UnsupportedPlatformError(EmbeddedLemonadeError):
    """No embeddable artifact is published for this OS/architecture."""


@dataclass(frozen=True)
class EmbeddedStatus:
    """Snapshot of the embedded instance.

    Attributes:
        installed: Whether the artifact is unpacked and the daemon present.
        running: Whether the recorded instance answers its health endpoint.
        version: Version of the running instance, else the targeted version.
        port: TCP port of the running instance, if any.
        pid: Process id of the running instance, if any.
        base_url: OpenAI-compatible base URL, if running.
        dist_dir: Where the artifact is unpacked.
        unresponsive_pid: A daemon process that is alive but not answering:
            neither health nor liveness replies, or it is busy and its backends
            have done no work for :data:`_QUIET_SECONDS` (see
            :class:`QuietWatch`). Set only when ``running`` is False; the
            caller must stop it rather than start a second one.
        owner_pid: The GAIA daemon that owns the instance, if one claimed it.
            None for one ``gaia init`` or ``gaia lemonade embedded start``
            started that no daemon has taken over yet.
        owner_started: That daemon's process start time, so a recycled pid is
            not mistaken for it.
        busy: The instance is running and answers liveness, but its health
            endpoint is slow -- a model load or eviction holds the lock that
            endpoint needs. Requests sent now wait their turn, so callers reuse
            it rather than restart it. Once its backends stop doing any work it
            is reported through ``unresponsive_pid`` instead.
    """

    installed: bool
    running: bool
    version: str
    port: Optional[int] = None
    pid: Optional[int] = None
    base_url: Optional[str] = None
    dist_dir: Optional[Path] = None
    unresponsive_pid: Optional[int] = None
    owner_pid: Optional[int] = None
    owner_started: Optional[float] = None
    busy: bool = False


def answers_liveness(host: str, port: int, timeout: float = 1.0) -> bool:
    """Whether a Lemonade Server on *host*:*port* answers ``/live``.

    A server that answers this but not ``/health`` is up and busy, not stalled.

    Args:
        host: Host to probe.
        port: Port to probe.
        timeout: Per-request timeout in seconds.

    Returns:
        True when the route returns lemond's ``{"status": "ok"}``.
    """
    try:
        with urlopen(f"http://{host}:{port}{_LIVE_PATH}", timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8")) == {"status": "ok"}
    except (urllib.error.URLError, OSError, ValueError):
        return False


def backend_activity(pid: int) -> Optional[Dict[str, float]]:
    """CPU seconds plus MB of disk I/O for each backend process under *pid*.

    The backends (llama-server and friends) do the work a busy router waits
    on: generating the request an eviction drains, or reading the next model.
    lemond itself is left out, since it spends CPU answering the probes; a
    download it runs happens with the router lock released, so health answers.

    Returns:
        ``{"<pid>": activity}`` (string keys, as stored in JSON), or None when
        the OS will not show the tree.
    """
    import psutil

    try:
        children = psutil.Process(pid).children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None
    activity = {}
    for child in children:
        try:
            times = child.cpu_times()
            total = times.user + times.system
            if hasattr(child, "io_counters"):  # absent on macOS
                io = child.io_counters()
                total += (io.read_bytes + io.write_bytes) / 1e6
        except psutil.NoSuchProcess:
            continue  # exited: the changed pid set already counts as work
        except psutil.AccessDenied:
            return None
        activity[str(child.pid)] = total
    return activity


def resample_backends(pid: int) -> Optional[Dict[str, float]]:
    """:func:`backend_activity` again after :data:`_RESAMPLE_SECONDS`."""
    time.sleep(_RESAMPLE_SECONDS)
    return backend_activity(pid)


class QuietWatch:
    """Whether a busy server is wedged, from evidence rather than a clock.

    Each sighting records every backend's cumulative activity. The server is
    wedged only when a later sighting finds the same backends with exactly the
    same counters more than :data:`_QUIET_SECONDS` after that record: proof
    that none of them did any work since, however long nobody was looking. A
    backend that started, exited or did anything restarts the record.
    """

    @staticmethod
    def assess(
        seen: Optional[dict], activity: Optional[Dict[str, float]], now: float
    ) -> Tuple[Optional[dict], bool]:
        """Return the record to keep and whether the server is wedged.

        Args:
            seen: The previous record for this server, if any.
            activity: :func:`backend_activity`, or None without evidence, which
                never counts as wedged.
            now: The current time.
        """
        if activity is None:
            return seen, False
        quiet_since = (seen or {}).get("quiet_since")
        unchanged = (
            seen is not None
            and seen.get("activity") == activity
            and isinstance(quiet_since, (int, float))
            and math.isfinite(quiet_since)
            and quiet_since <= now
        )
        if not unchanged:
            return {"quiet_since": now, "activity": activity}, False
        return seen, now - quiet_since > _QUIET_SECONDS


def pid_exists(pid: int) -> bool:
    """Whether a process with *pid* is running. Standard library only.

    Cheap enough for every URL resolution, unlike the identity check in
    :meth:`EmbeddedLemonade._identify`, so it can be wrong only for a
    recycled pid -- which then fails to connect, as before.
    """
    if pid <= 0:
        return False
    # The real OS, not platform.system(): on Windows signal 0 is CTRL_C_EVENT,
    # so os.kill(pid, 0) Ctrl+Cs the process group or raises WinError 87.
    if sys.platform == "win32":
        import ctypes

        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


#: lemond processes this process spawned, by pid. Holding the handle is what
#: lets an unexpected exit be reported with its exit code (#5261).
_SPAWNED: Dict[int, subprocess.Popen] = {}

#: How much of lemond.log to scan for its last lines; the file grows unbounded.
_LOG_TAIL_BYTES = 64 * 1024

# Seconds between the Windows FILETIME epoch (1601) and the Unix one.
_FILETIME_EPOCH_OFFSET = 11644473600


def _windows_exit_info(pid: int) -> Optional[Tuple[int, float]]:
    """Exit code and exit time of a finished Windows process, by pid.

    Readable only while some process still holds a handle to it -- the daemon
    that spawned it does. None when it cannot be opened or is still running.
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    # A private WinDLL, so the restype set here leaves ctypes.windll alone.
    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return None
        if code.value == 259:  # STILL_ACTIVE
            return None
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        exited = times[1]
        ticks = (exited.dwHighDateTime << 32) | exited.dwLowDateTime
        return code.value, ticks / 1e7 - _FILETIME_EPOCH_OFFSET
    finally:
        kernel32.CloseHandle(handle)


def _exit_details(pid: int) -> Tuple[Optional[int], Optional[float]]:
    """``(exit code, exit time)`` of a lemond that is gone; either may be None."""
    info = _windows_exit_info(pid)
    if info is not None:
        return info
    process = _SPAWNED.get(pid)
    if process is not None and process.poll() is not None:
        return process.returncode, None
    return None, None


#: Lines of lemond's own output quoted when it exits during start.
_STARTUP_ERROR_LINES = 6
_STARTUP_TAIL_BYTES = 256 * 1024
_STARTUP_LINE_CHARS = 500
#: lemond's own error levels, and the dynamic loader's refusals.
_STARTUP_ERROR_RE = re.compile(
    r"\[(?:error|critical|fatal)\]|error while loading shared libraries"
    r"|version `[^']+' not found|cannot open shared object",
    re.IGNORECASE,
)
_STARTUP_WARNING_RE = re.compile(r"\b(?:error|failed|cannot|denied|abort)", re.I)
# Match the boot marker used for image-based systems in gpu_memory.SystemPaths.
_OSTREE_BOOTED = Path("/run/ostree-booted")


def _missing_fedora_openssl3(message: str) -> bool:
    if not re.search(
        r"error while loading shared libraries: lib(?:ssl|crypto)\.so\.3: "
        r"cannot open shared object file: No such file or directory",
        message,
    ):
        return False
    try:
        release = platform.freedesktop_os_release()
    except OSError as exc:
        log.warning("Could not identify the Linux distribution: %s", exc)
        return False
    return release.get("ID") == "fedora" and release.get("VERSION_ID") == "45"


def _startup_output(log_path: Path, offset: int, known: Tuple[str, ...]) -> str:
    """The end of what lemond wrote to *log_path* after *offset*, errors first."""
    with open(log_path, "rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        start = offset if offset <= size else 0
        fh.seek(max(start, size - _STARTUP_TAIL_BYTES))
        text = fh.read().decode("utf-8", errors="replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    errors = [line for line in lines if _STARTUP_ERROR_RE.search(line)]
    if not errors:
        errors = [line for line in lines if _STARTUP_WARNING_RE.search(line)]
    picked = [
        line[:_STARTUP_LINE_CHARS] for line in (errors or lines)[-_STARTUP_ERROR_LINES:]
    ]
    from gaia.llm.failure_record import redact

    return redact("\n".join(picked), known)


def _describe_exit_code(code: Optional[int]) -> str:
    if code is None:
        return "exit code unavailable"
    if code < 0:
        return f"killed by signal {-code}"
    if code > 0x7FFFFFFF:
        return f"exit code {code} (0x{code:08X})"
    return f"exit code {code}"


#: Display adapters whose Vulkan cooperative-matrix path fails under the
#: llama.cpp Lemonade bundles (b10825) on an old driver: Qwen3.6 crashed on its
#: first token and Gemma 4 generated at 14 tok/s, not 34. Strix Halo only — the
#: one GPU this was measured on.
_COOPMAT_OFF_ADAPTERS = re.compile(r"Radeon\(TM\) 80[4-6]0S", re.IGNORECASE)

#: The newest driver (registry ``DriverVersion``) measured crashing. Newer ones
#: run Qwen3.6 with coopmat on, and turning it off there halves prompt speed.
_COOPMAT_BROKEN_THROUGH = (32, 0, 12078, 30)


def _windows_display_adapters() -> List[Tuple[str, str]]:
    """``(DriverDesc, DriverVersion)`` of every display adapter Windows records."""
    return [
        (
            str(values["DriverDesc"]),
            str(values["DriverVersion"]) if "DriverVersion" in values else "",
        )
        for values in iter_display_adapters("DriverVersion")
    ]


def _driver_version(text: str) -> Optional[Tuple[int, ...]]:
    try:
        return tuple(int(part) for part in text.strip().split("."))
    except ValueError:
        return None


def vulkan_workarounds() -> Dict[str, str]:
    """Environment the embedded Lemonade needs for this machine's GPU.

    A value the user already set is left alone.
    """
    if sys.platform != "win32" or "GGML_VK_DISABLE_COOPMAT" in os.environ:
        return {}
    for name, version_text in _windows_display_adapters():
        if not _COOPMAT_OFF_ADAPTERS.search(name):
            continue
        version = _driver_version(version_text)
        if version is None:
            log.info(
                "%s reports no readable driver version (%r); leaving Vulkan coopmat "
                "on. If the chat model crashes on its first token, update the AMD driver "
                "or set GGML_VK_DISABLE_COOPMAT=1.",
                name,
                version_text,
            )
        elif version <= _COOPMAT_BROKEN_THROUGH:
            log.info(
                "%s driver %s is old enough to crash a Qwen model under Vulkan coopmat; "
                "turning coopmat off. Updating the AMD driver keeps it on and faster.",
                name,
                version_text,
            )
            return {"GGML_VK_DISABLE_COOPMAT": "1"}
    return {}


def is_gaias_to_start(embedded: "EmbeddedLemonade") -> bool:
    """Whether this machine was set up with GAIA's own server: installed, in
    need of repair, or on a version this GAIA replaces."""
    return bool(
        embedded.is_installed()
        or embedded.replaces_other_install()
        or embedded.is_incomplete()
    )


def _normalized_machine() -> str:
    """Return this host's architecture in the naming the asset table uses.

    Returns:
        ``x86_64`` or ``aarch64``.

    Raises:
        UnsupportedPlatformError: The architecture is not one GAIA maps.
    """
    raw = platform.machine().lower()
    normalized = _MACHINE_ALIASES.get(raw)
    if normalized is None:
        raise UnsupportedPlatformError(
            f"Unsupported CPU architecture '{platform.machine()}' for embedded "
            f"Lemonade. Run Lemonade Server on a supported machine and set "
            f"LEMONADE_BASE_URL to it, or see {RELEASES_PAGE} for the published "
            f"assets."
        )
    return normalized


def asset_name(version: str = LEMONADE_VERSION) -> str:
    """Return the embeddable asset filename for this platform.

    Args:
        version: Lemonade version to resolve.

    Returns:
        The release asset filename.

    Raises:
        UnsupportedPlatformError: No asset is published for this OS/arch.
    """
    key = (platform.system(), _normalized_machine())
    template = _ASSET_TEMPLATES.get(key)
    if template is None:
        supported = ", ".join(f"{s}/{m}" for s, m in sorted(_ASSET_TEMPLATES))
        raise UnsupportedPlatformError(
            f"Embedded Lemonade is not published for {key[0]}/{key[1]}. "
            f"Supported: {supported}. Run Lemonade Server on a supported "
            f"machine and set LEMONADE_BASE_URL to it, or check {RELEASES_PAGE}."
        )
    return template.format(version=version)


def asset_url(version: str = LEMONADE_VERSION) -> str:
    """Return the download URL for this platform's embeddable asset.

    Args:
        version: Lemonade version to resolve.

    Returns:
        Absolute GitHub release download URL.
    """
    return f"{GITHUB_RELEASE_BASE}/v{version}/{asset_name(version)}"


def bundled_archive(name: str) -> Optional[Path]:
    """Return the desktop app's copy of the asset *name*, if it ships one.

    Args:
        name: Asset filename from :func:`asset_name`.

    Returns:
        The archive's path, or None when nothing is bundled for this version.
    """
    directory = os.environ.get(BUNDLED_ARCHIVE_DIR_ENV)
    if not directory:
        return None
    candidate = Path(directory) / name
    if candidate.is_file():
        return candidate
    log.info("%s has no %s; downloading it", directory, name)
    return None


def _inside(path: str, root: str) -> bool:
    """Whether *path* is under *root* (both compared case-normalized)."""
    try:
        resolved = os.path.normcase(str(Path(path).resolve()))
        return os.path.commonpath([root, resolved]) == root
    except (OSError, ValueError):
        # ValueError: different drives on Windows -- not under root.
        return False


def _anchor_pid(proc, windows: bool = sys.platform == "win32") -> int:
    """The process whose death orphans *proc*.

    Windows never reparents, so it is the recorded parent. POSIX reparents an
    orphan to init or a subreaper, so it is the session leader instead: lemond
    starts its own session, and its backends stay in it.
    """
    if windows:
        return proc.ppid()
    return os.getsid(proc.pid)  # pylint: disable=no-member


def _outlived(anchor: int, born: float) -> bool:
    """Whether the process *anchor* is gone, or its pid now names a process
    younger than one created at *born*. One the OS hides counts as alive."""
    import psutil

    try:
        return psutil.Process(anchor).create_time() > born
    except psutil.NoSuchProcess:
        return True
    except psutil.AccessDenied as e:
        log.debug("Treating pid %s as alive: cannot inspect it (%s)", anchor, e)
        return False


# What secrets.token_urlsafe(32) produces; anything else in last_key is not ours.
_API_KEY_RE = re.compile(r"[A-Za-z0-9_-]{43}")


def _free_port() -> int:
    """Return a TCP port the OS reports as free on loopback.

    Returns:
        A port number nothing is currently bound to.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


_LOOPBACKS = ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1"))
# The machine has no IPv6 stack: nothing can hold a port on ::1.
_NO_FAMILY = (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT)


def _binds(family: int, host: str, port: int, reuseport: bool) -> bool:
    """Whether a socket of *family* can bind *host*:*port* right now."""
    try:
        sock = socket.socket(family, socket.SOCK_STREAM)
    except OSError as e:
        if family == socket.AF_INET6 and e.errno in _NO_FAMILY:
            return True
        raise
    with sock:
        if reuseport:
            # Only the POSIX path passes reuseport; Windows has no SO_REUSEPORT.
            sock.setsockopt(
                socket.SOL_SOCKET, socket.SO_REUSEPORT, 1  # pylint: disable=no-member
            )
        try:
            sock.bind((host, port))
        except OSError as e:
            return family == socket.AF_INET6 and e.errno in _NO_FAMILY
    return True


def _answers(family: int, host: str, port: int) -> bool:
    """Whether something accepts TCP connections on *host*:*port*."""
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except ConnectionRefusedError:
        return False
    except (TimeoutError, ConnectionResetError):
        return True  # a full backlog: Linux leaves the connect hanging, macOS resets it
    except OSError as e:
        if family == socket.AF_INET6 and e.errno in _NO_FAMILY + (errno.ENETUNREACH,):
            return False
        raise


def _listening_on(port: int) -> bool:
    """Whether any local socket, on any address, listens on *port*."""
    import psutil

    return any(
        c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port
        for c in psutil.net_connections(kind="tcp")
    )


def _port_free(port: int) -> bool:
    """Whether lemond could bind *port* on loopback with nothing listening there.

    lemond (cpp-httplib) binds 127.0.0.1 and ::1 with SO_REUSEPORT on POSIX,
    which is what lets it reuse a port its last run left in TIME_WAIT; a bind
    without it fails there for up to a minute. So the POSIX probe binds the
    same way. SO_REUSEPORT also binds through a live same-user listener -- the
    user's own lemond, say -- so a connect must find nobody answering first.

    Windows has no SO_REUSEPORT and TIME_WAIT never blocks a plain bind. But a
    bind there only conflicts with the exact same address (127.0.0.1 ignores
    0.0.0.0 and ::), and a refused connect takes ~2 s, so the OS's listener
    table decides instead.
    """
    if sys.platform == "win32":
        if _listening_on(port):
            return False
        return all(
            _binds(family, host, port, reuseport=False) for family, host in _LOOPBACKS
        )
    # Connect before binding: a connect that lands on its own ephemeral port
    # leaves a TIME_WAIT on *port*, which the bind then reports as taken.
    if any(_answers(family, host, port) for family, host in _LOOPBACKS):
        return False
    return all(
        _binds(family, host, port, reuseport=True) for family, host in _LOOPBACKS
    )


def _extract(archive: Path, dest: Path) -> None:
    """Unpack *archive* into *dest*, validating every member.

    Args:
        archive: ``.zip`` or ``.tar.gz`` file.
        dest: Empty directory to unpack into.

    Raises:
        EmbeddedLemonadeError: Unknown suffix or an unsafe member.
    """
    if archive.name.endswith(".zip"):
        kind = "zip"
    elif archive.name.endswith((".tar.gz", ".tgz")):
        kind = "tar"
    else:
        raise EmbeddedLemonadeError(
            f"Cannot unpack '{archive.name}': expected a .zip or .tar.gz "
            f"embedded Lemonade asset. Delete {archive} and retry."
        )
    try:
        # Links only on tar: the Windows .zip asset has none, and os.symlink
        # needs Developer Mode or admin there.
        safe_extract(archive, dest, allow_links=(kind == "tar"), kind=kind)
    except ArchiveError as e:
        raise EmbeddedLemonadeError(
            f"Refusing to unpack embedded Lemonade: {e}. The download is corrupt "
            f"or tampered with -- delete it and retry, and report it at "
            f"{RELEASES_PAGE}."
        ) from e


def _flatten_single_root(unpacked: Path) -> Path:
    """Return the directory actually holding the payload.

    The published archives wrap their contents in a single
    ``lemonade-embeddable-<version>-<platform>/`` directory. Strip it so the
    on-disk layout does not depend on that packaging choice.

    Args:
        unpacked: Directory the archive was extracted into.

    Returns:
        *unpacked*, or its sole subdirectory when that is all it contains.
    """
    entries = list(unpacked.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return unpacked


class EmbeddedLemonade:
    """Manages GAIA's private Lemonade Server: install, start, stop, uninstall, status.

    Args:
        version: Lemonade version to install and run.
        home: GAIA state directory. Defaults to :func:`gaia_home`.
        progress_callback: Called as ``(bytes_done, total_bytes)`` while
            downloading. ``total_bytes`` is 0 when the server sends no length.
    """

    def __init__(
        self,
        version: str = LEMONADE_VERSION,
        home: Optional[Path] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ):
        self.version = version
        self.root = (home or gaia_home()) / "lemonade"
        self.progress_callback = progress_callback
        # Where this start's output begins in lemond.log, to quote its error.
        self._spawn_log_offset = 0
        # Whether the last spawn showed lemond a CA file the host lacks (#7226).
        self._ca_supplied = False

    # -- paths ------------------------------------------------------------

    @property
    def dist_dir(self) -> Path:
        """Directory holding the unpacked artifact for this version."""
        return self.root / "dist" / self.version

    @property
    def cache_dir(self) -> Path:
        """lemond ``cache_dir`` -- shared across versions, holds ``bin/``."""
        return self.root / "cache"

    @property
    def config_dir(self) -> Path:
        """lemond ``config_dir`` -- shared across versions."""
        return self.root / "config"

    @property
    def env_path(self) -> Path:
        """Shell-sourceable credentials for the running instance.

        The API key is written here instead of printed, so it never reaches
        terminal scrollback, shell history or a CI log.
        """
        name = "env.ps1" if platform.system() == "Windows" else "env.sh"
        return self.root / name

    @property
    def state_path(self) -> Path:
        """JSON file recording the running instance."""
        return self.root / "state.json"

    @property
    def last_port_path(self) -> Path:
        """The port the last start used. Survives ``stop`` so the next start
        lands on the same port."""
        return self.root / "last_port.json"

    @property
    def last_key_path(self) -> Path:
        """The API key the last start used. Survives ``stop`` and a crash so a
        restart on the same port keeps the key running agents already hold."""
        return self.root / "last_key"

    @property
    def busy_since_path(self) -> Path:
        """Since when the busy instance's backends have been quiet."""
        return self.root / "busy_since.json"

    @property
    def log_path(self) -> Path:
        """File the daemon's stdout and stderr are appended to."""
        return self.root / "lemond.log"

    @property
    def daemon_path(self) -> Path:
        """Path to the ``lemond`` executable for this version."""
        suffix = ".exe" if platform.system() == "Windows" else ""
        return self.dist_dir / f"lemond{suffix}"

    @property
    def client_path(self) -> Path:
        """Path to the bundled ``lemonade`` HTTP client for this version."""
        suffix = ".exe" if platform.system() == "Windows" else ""
        return self.dist_dir / f"lemonade{suffix}"

    def is_installed(self) -> bool:
        """Whether the artifact is unpacked and the daemon is present.

        Returns:
            True if :attr:`daemon_path` exists.
        """
        return self.daemon_path.is_file()

    def is_incomplete(self) -> bool:
        """Whether this version was unpacked but its ``lemond`` is gone.

        Still GAIA's server to start: setup repairs it, and a system install
        on the default port is not the one this machine was set up with.
        """
        return self.dist_dir.is_dir() and not self.daemon_path.is_file()

    def replaces_other_install(self) -> bool:
        """Whether another parseable version is unpacked for replacement.

        GAIA keeps its private server on the pinned version. A newer build may
        be incompatible with the current GAIA release too, so both upgrades and
        downgrades repair it without making the user reinstall manually.
        """
        target = parse_version(self.version)
        dist = self.root / "dist"
        if target is None or not dist.is_dir():
            return False
        return any(
            (found := parse_version(entry.name)) is not None and found != target
            for entry in dist.iterdir()
            if entry.is_dir()
        )

    def other_installed_version(self) -> Optional[str]:
        """The newest parseable version other than the pinned one, or None.

        A GAIA update can move the pinned version in either direction. Any
        complete, different install means this machine needs repair rather than
        first-run setup.
        """
        dist = self.root / "dist"
        if not dist.is_dir():
            return None
        name = self.daemon_path.name
        found = [
            d.name
            for d in dist.iterdir()
            if d.name != self.version
            and parse_version(d.name) is not None
            and (d / name).is_file()
        ]
        return max(found, key=lambda v: parse_version(v) or (), default=None)

    # -- install ----------------------------------------------------------

    def install(self, force: bool = False) -> Path:
        """Verify and unpack the embeddable artifact.

        Uses the copy the desktop app ships for this version, else downloads it.

        Args:
            force: Reinstall even when the version is already unpacked.

        Returns:
            The directory the artifact was unpacked into.

        Raises:
            UnsupportedPlatformError: No asset for this OS/architecture.
            EmbeddedLemonadeError: Download, checksum or unpack failed. A bundled
                archive that fails its checksum never falls back to a download.
        """
        if self.is_installed() and not force:
            log.debug("Embedded Lemonade %s already installed", self.version)
            return self.dist_dir
        with self._install_lock():
            # Another GAIA process may have finished it while this one waited.
            if self.is_installed() and not force:
                return self.dist_dir
            return self._install_locked(force)

    @contextmanager
    def _install_lock(self, timeout: float = _INSTALL_LOCK_TIMEOUT):
        """Hold the cross-process lock over unpacking this version.

        Two installs at once (setup in the Agent UI and in a terminal) both
        unpack into ``dist_dir``; on Windows one then fails on a locked
        ``lemond.exe`` and the folder is left half-filled.

        Raises:
            EmbeddedLemonadeError: Another GAIA process held it past *timeout*.
        """
        from gaia.daemon.lock import try_lock, unlock

        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / "install.lock"
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            deadline = time.monotonic() + timeout
            if not try_lock(fd):
                log.info("Waiting for another GAIA process installing Lemonade")
                while not try_lock(fd):
                    if time.monotonic() >= deadline:
                        raise EmbeddedLemonadeError(
                            f"Another GAIA process has been installing Lemonade "
                            f"Server for {timeout:.0f}s and holds {path}. Wait "
                            "for it to finish, then run `gaia init` again."
                        )
                    time.sleep(0.5)
            try:
                yield
            finally:
                unlock(fd)
        finally:
            os.close(fd)

    def _install_locked(self, force: bool) -> Path:
        """:meth:`install`, under :meth:`_install_lock`."""
        if force and self.is_installed():
            running = self.status()
            if running.running or running.unresponsive_pid:
                raise EmbeddedLemonadeError(
                    f"Refusing to reinstall embedded Lemonade while it is "
                    f"running (pid {running.pid or running.unresponsive_pid}). "
                    f"Run `gaia lemonade embedded stop` first."
                )

        name = asset_name(self.version)
        expected = EMBEDDABLE_SHA256.get(name)
        if expected is None:
            raise EmbeddedLemonadeError(
                f"No pinned SHA-256 for '{name}'. GAIA verifies the embeddable "
                f"download against a checksum pinned in "
                f"gaia/llm/lemonade_embedded.py (EMBEDDABLE_SHA256); the pins "
                f"cover Lemonade {LEMONADE_VERSION}. Add the digest from "
                f"{RELEASES_PAGE}/tag/v{self.version} before installing "
                f"version {self.version}."
            )

        self.root.mkdir(parents=True, exist_ok=True)
        bundled = bundled_archive(name)
        with tempfile.TemporaryDirectory(prefix="gaia-lemonade-") as tmp:
            archive = Path(tmp) / name
            if bundled is None:
                self._download(asset_url(self.version), archive)
                self._verify(archive, expected)
            else:
                self._copy_bundled(bundled, archive, expected)

            unpacked = Path(tmp) / "unpacked"
            _extract(archive, unpacked)
            payload = _flatten_single_root(unpacked)
            self._install_payload(payload)

        if not self.is_installed():
            raise EmbeddedLemonadeError(
                f"Unpacked embedded Lemonade {self.version} but "
                f"{self.daemon_path.name} is missing from {self.dist_dir}. The "
                f"release layout changed -- check "
                f"{RELEASES_PAGE}/tag/v{self.version}."
            )
        log.info("Installed embedded Lemonade %s to %s", self.version, self.dist_dir)
        return self.dist_dir

    def _download(self, url: str, dest: Path) -> None:
        """Stream *url* to *dest*, reporting progress.

        Args:
            url: Asset download URL.
            dest: File to write.

        Raises:
            EmbeddedLemonadeError: The asset is missing or the transfer failed.
        """
        log.info("Downloading %s", url)
        request = urllib.request.Request(url, headers={"User-Agent": "GAIA/1.0"})
        try:
            with urlopen(request, timeout=_DOWNLOAD_TIMEOUT) as response:
                total = int(response.headers.get("content-length", 0))
                done = 0
                with open(dest, "wb") as handle:
                    while True:
                        chunk = response.read(64 * 1024)
                        if not chunk:
                            break
                        handle.write(chunk)
                        done += len(chunk)
                        if self.progress_callback:
                            self.progress_callback(done, total)
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                raise EmbeddedLemonadeError(
                    f"Embedded Lemonade asset not found: {url} (HTTP {e.code}). "
                    f"Either LEMONADE_VERSION points at a release without an "
                    f"embeddable build, or the asset was renamed. Check "
                    f"{RELEASES_PAGE}/tag/v{self.version}."
                ) from e
            raise EmbeddedLemonadeError(
                f"Failed to download {url}: HTTP {e.code} {e.reason}. Retry, or "
                f"download it by hand from {RELEASES_PAGE}/tag/v{self.version}."
            ) from e
        except urllib.error.URLError as e:
            raise EmbeddedLemonadeError(
                f"Failed to download {url}: {e.reason}. Check network access to "
                f"github.com (proxy? offline?) and retry."
            ) from e
        except (ConnectionError, TimeoutError) as e:
            # http.client.RemoteDisconnected escapes URLError - see do_open().
            raise EmbeddedLemonadeError(
                f"Download of {url} dropped mid-transfer: {e}. This is usually a "
                f"transient network failure - retry, or download the asset by hand "
                f"from {RELEASES_PAGE}/tag/v{self.version}."
            ) from e

    def _copy_bundled(self, bundled: Path, dest: Path, expected_sha256: str) -> None:
        """Copy the desktop app's archive to *dest* and verify it.

        Args:
            bundled: The archive inside the installed app.
            dest: File to write.
            expected_sha256: Hex digest the release publishes.

        Raises:
            EmbeddedLemonadeError: It cannot be read or fails its checksum.
        """
        log.info("Installing Lemonade from the app's copy at %s", bundled)
        try:
            shutil.copyfile(bundled, dest)
        except OSError as e:
            raise EmbeddedLemonadeError(
                f"Could not read the Lemonade Server archive shipped with GAIA "
                f"at {bundled}: {e}. Reinstall the GAIA desktop app."
            ) from e
        self._verify(
            dest,
            expected_sha256,
            remedy=(
                f"The copy shipped with GAIA at {bundled} is damaged or was "
                f"altered. Reinstall the GAIA desktop app."
            ),
        )

    def _verify(
        self, archive: Path, expected_sha256: str, remedy: Optional[str] = None
    ) -> None:
        """Check *archive* against its pinned digest.

        Args:
            archive: The file to check.
            expected_sha256: Hex digest the release publishes.
            remedy: What the error tells the user to do. Defaults to retrying
                the download.

        Raises:
            EmbeddedLemonadeError: The digest does not match.
        """
        digest = hashlib.sha256()
        with open(archive, "rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        actual = digest.hexdigest()
        if actual != expected_sha256:
            remedy = remedy or (
                f"The download is corrupt or the release asset was replaced. "
                f"Retry; if it persists, compare against "
                f"{RELEASES_PAGE}/tag/v{self.version}."
            )
            raise EmbeddedLemonadeError(
                f"Checksum mismatch for {archive.name}: expected "
                f"{expected_sha256}, got {actual}. {remedy}"
            )
        log.debug("Verified %s (sha256 %s)", archive.name, actual)

    def _install_payload(self, payload: Path) -> None:
        """Move an unpacked payload into :attr:`dist_dir`.

        Replaces any previous unpack of the same version, so a half-written
        directory from an interrupted install cannot survive.

        Args:
            payload: Directory holding ``lemond``, ``resources/`` and friends.
        """
        self.dist_dir.parent.mkdir(parents=True, exist_ok=True)
        if self.dist_dir.exists():
            shutil.rmtree(self.dist_dir)
        shutil.move(str(payload), str(self.dist_dir))

        if platform.system() != "Windows":
            for name in ("lemond", "lemonade"):
                binary = self.dist_dir / name
                if binary.is_file():
                    binary.chmod(binary.stat().st_mode | 0o111)

    def write_config(self) -> Path:
        """Write ``config.json`` into the lemond config directory.

        Returns:
            Path to the written file.
        """
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self.config_dir / "config.json"
        # Lemonade persists its own keys here (e.g. cloud_providers), so only
        # the keys GAIA owns are overwritten; the rest must survive a restart.
        existing: Dict[str, object] = {}
        if path.is_file():
            problem = None
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                problem = str(e)
            else:
                if isinstance(loaded, dict):
                    existing = loaded
                else:
                    problem = f"expected a JSON object, found {type(loaded).__name__}"
            if problem:
                log.warning(
                    "Replacing unusable %s (%s); reinstall any cloud provider "
                    "that was connected to embedded Lemonade",
                    path,
                    problem,
                )
        # Rewritten on every start(), so a device-profile or GAIA_CTX_SIZE change
        # moves the request budget with it rather than leaving a stale number.
        merged = {**existing, **_lemond_config(), "models_dir": _models_dir()}
        for key in _LEMOND_STRIPPED_KEYS:
            if key in merged:
                log.warning(
                    "Removing %s=%r from %s: GAIA's embedded Lemonade needs it "
                    "unset to list its full model catalogue and install backends",
                    key,
                    merged.pop(key),
                    path,
                )
        # Atomic: a torn write would lose settings only Lemonade can recreate.
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(merged, indent=2), encoding="utf-8")
            replace_retrying(tmp, path)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise
        self._pin_llamacpp_backends()
        return path

    def _pin_llamacpp_backends(self) -> None:
        """Record per-model load options Lemonade applies even when it auto-loads.

        The embedder is loaded on demand by ``/embeddings`` as well as by GAIA's
        explicit loads, so its ubatch has to live in Lemonade's saved options.
        A saved CPU backend is dropped so each start tries the GPU again; the
        client saves the CPU back only if the GPU load fails. On macOS, where
        Lemonade picks the backend, only the ubatch is written.
        """
        from gaia.llm.lemonade_client import (
            DEFAULT_EMBEDDING_MODEL,
            EMBEDDER_LLAMACPP_ARGS,
            manages_embedder_backend,
            without_gpu_token_embd,
        )

        path = self.config_dir / "recipe_options.json"
        options: Dict[str, object] = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                raise EmbeddedLemonadeError(
                    f"{path} is not valid JSON ({e}); fix or delete it, then "
                    "start again."
                ) from e
            if not isinstance(loaded, dict):
                raise EmbeddedLemonadeError(
                    f"{path} holds {type(loaded).__name__}, not a JSON object; "
                    "fix or delete it, then start again."
                )
            options = loaded
        # Lemonade keys saved options by the registered (``user.``) name.
        for model in (DEFAULT_EMBEDDING_MODEL,):
            entry = options.get(model)
            entry = dict(entry) if isinstance(entry, dict) else {}
            if (
                manages_embedder_backend(model)
                and entry.get("llamacpp_backend") == "cpu"
            ):
                log.info(
                    "Clearing the saved CPU backend for %s in %s so it tries the "
                    "GPU again",
                    model,
                    path,
                )
                del entry["llamacpp_backend"]
            # Always strip GAIA's Vulkan token-table override from saved embedder
            # options: embedders no longer use it, and an older RC may have saved it.
            args = without_gpu_token_embd(str(entry.get("llamacpp_args") or ""))
            if "--ubatch-size" not in args:
                args = f"{args} {EMBEDDER_LLAMACPP_ARGS}".strip()
            entry["llamacpp_args"] = args
            options[model] = entry
        path.write_text(json.dumps(options, indent=2), encoding="utf-8")

    # -- state ------------------------------------------------------------

    def _read_state(self) -> Optional[dict]:
        """Return the recorded instance, or None when there is none.

        Returns:
            The parsed state file, or None if absent or unreadable.
        """
        if not self.state_path.is_file():
            return None
        try:
            return json.loads(read_bytes_retrying(self.state_path))
        except (OSError, ValueError) as e:
            log.warning("Discarding unreadable %s: %s", self.state_path, e)
            return None

    def _write_state(self, state: dict) -> None:
        """Persist the running instance.

        The file holds the API key that is the server's only protection, so on
        POSIX it is created 0600 rather than chmod-ed afterwards -- a chmod
        leaves the key world-readable in between.

        Windows ignores the mode bits; there the file is protected by the ACL
        it inherits from the user's profile directory.

        Args:
            state: pid, port, api_key and version of the live daemon.
        """
        self._write_private(self.state_path, json.dumps(state, indent=2))

    def _write_private(self, path: Path, text: str) -> None:
        """Write *text* to a file created owner-only (0600 on POSIX).

        Swapped in whole: a client that finds no key here sends its request without one.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, text, mode=stat.S_IRUSR | stat.S_IWUSR)

    def _clear_state(self) -> None:
        """Remove the state and credentials files if present.

        Both go together: credentials naming a dead port are worse than none,
        because the next process to grab that port inherits the trust.
        ``last_key`` stays: :meth:`_reusable_key` hands it back only on the same port.
        """
        self.state_path.unlink(missing_ok=True)
        self.env_path.unlink(missing_ok=True)
        self.busy_since_path.unlink(missing_ok=True)

    # -- lifecycle --------------------------------------------------------

    def _health(
        self, port: int, api_key: str, timeout: Optional[float] = None
    ) -> Optional[dict]:
        """Probe the health endpoint of a candidate instance.

        The API key doubles as an identity check: only the daemon GAIA started
        accepts the key GAIA generated, so a successful probe proves the port
        is ours and not a recycled pid or an unrelated server.

        Args:
            port: Port to probe.
            api_key: Bearer token the instance was started with.
            timeout: Per-request timeout in seconds; defaults to
                :data:`_HEALTH_TIMEOUT`.

        Returns:
            The decoded health payload, or None if it did not answer.
        """
        if timeout is None:
            timeout = _HEALTH_TIMEOUT
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{_HEALTH_PATH}",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def _identify(self, pid: int, port: int, api_key: str) -> str:
        """Whether *pid* is the lemond GAIA started for this state record.

        A recycled pid must never be mistaken for GAIA's server, because the
        caller kills what this approves. :data:`OWN` needs all three:

        - the executable is a ``lemond`` under this install's ``dist/`` tree;
        - its command line carries ``--port <port>`` from the record;
        - its ``LEMONADE_API_KEY`` is the recorded key. When the OS will not
          show another process's environment, the first two decide: nothing
          else runs a binary out of GAIA's private directory.

        A user's own lemond, another app's server, or any process that took
        over the pid is :data:`OTHER` and is left alone. A ``lemond`` whose
        command line the OS will not show -- one started from an elevated
        terminal, say -- is :data:`UNKNOWN`: neither killed nor forgotten.

        Args:
            pid: Process id from the state file.
            port: Port from the state file.
            api_key: API key from the state file.

        Returns:
            :data:`OWN`, :data:`OTHER` or :data:`UNKNOWN`.
        """
        import psutil

        try:
            proc = psutil.Process(pid)
            cmdline = proc.cmdline()
            # The kernel's path for the running binary, not argv[0]: argv[0]
            # is whatever path the launcher typed, and through a symlinked
            # GAIA home that later changed it no longer leads into dist/.
            exe = proc.exe() or (cmdline[0] if cmdline else "")
        except psutil.NoSuchProcess:
            return OTHER
        except psutil.AccessDenied:
            try:
                name = proc.name()
            except psutil.NoSuchProcess:
                return OTHER
            except psutil.AccessDenied:
                return UNKNOWN
            return UNKNOWN if Path(name).stem.lower() == "lemond" else OTHER
        if not self._is_own_cmdline(exe, cmdline, port):
            return OTHER
        try:
            env = proc.environ()
        except psutil.AccessDenied:
            return OWN
        except psutil.NoSuchProcess:
            return OTHER
        return OWN if env.get("LEMONADE_API_KEY") == api_key else OTHER

    def _is_own_cmdline(self, exe: str, cmdline: List[str], port: int) -> bool:
        """Whether *exe*, run as *cmdline*, is this install's lemond on *port*."""
        if not exe or Path(exe).stem.lower() != "lemond":
            return False
        if not _inside(exe, os.path.normcase(str((self.root / "dist").resolve()))):
            return False
        args = cmdline[1:]
        return any(
            arg == "--port" and i + 1 < len(args) and args[i + 1] == str(port)
            for i, arg in enumerate(args)
        )

    def status(self) -> EmbeddedStatus:
        """Report whether the embedded instance is installed and running.

        The state file is only discarded once the recorded process is gone.
        A daemon whose health endpoint is slow but that still answers
        liveness -- one evicting a model, say -- is running and ``busy``. One
        that answers neither is reported through ``unresponsive_pid`` and keeps
        its state, so ``stop`` can still reach it. The first busy sighting is
        recorded in :attr:`busy_since_path`, so this is not read-only. Finding
        the daemon gone also stops the backends it left
        (:meth:`_reap_orphaned_backends`).

        Returns:
            The current :class:`EmbeddedStatus`.
        """
        return self._status(reap=True)

    def _status(self, reap: bool) -> EmbeddedStatus:
        installed = self.is_installed()
        stopped = EmbeddedStatus(
            installed=installed,
            running=False,
            version=self.version,
            dist_dir=self.dist_dir if installed else None,
        )

        state = self._read_state()
        if not state:
            return stopped

        port = state.get("port")
        api_key = state.get("api_key")
        pid = state.get("pid")
        if not (port and api_key and pid):
            log.warning("Discarding incomplete state in %s", self.state_path)
            self._clear_state()
            return stopped

        owner_pid = state.get("owner_pid")
        owner_pid = int(owner_pid) if owner_pid else None
        owner_started = state.get("owner_started")
        owner_started = float(owner_started) if owner_started else None
        if self._health(int(port), api_key) is not None:
            self.busy_since_path.unlink(missing_ok=True)
            return EmbeddedStatus(
                installed=installed,
                running=True,
                version=state.get("version", self.version),
                port=int(port),
                pid=int(pid),
                base_url=self.base_url_for(int(port)),
                dist_dir=self.dist_dir if installed else None,
                owner_pid=owner_pid,
                owner_started=owner_started,
            )

        spawned = _SPAWNED.get(int(pid))
        if spawned is not None and spawned.poll() is not None:
            identity = OTHER
        else:
            identity = self._identify(int(pid), int(port), api_key)
        wedged = None
        if identity == OWN and answers_liveness("127.0.0.1", int(port)):
            wedged = self._wedged(int(pid))
        if wedged:
            log.warning(
                "Embedded Lemonade (pid %s) answers liveness but not health, and "
                "its backends have done no work for over %ss; treating it as "
                "stalled",
                pid,
                _QUIET_SECONDS,
            )
        elif wedged is not None:
            log.info(
                "Embedded Lemonade (pid %s) is busy: it answers liveness on port "
                "%s but not health within %.0fs, so a model load or eviction is "
                "under way; requests will wait for it",
                pid,
                port,
                _HEALTH_TIMEOUT,
            )
            return EmbeddedStatus(
                installed=installed,
                running=True,
                version=state.get("version", self.version),
                port=int(port),
                pid=int(pid),
                base_url=self.base_url_for(int(port)),
                dist_dir=self.dist_dir if installed else None,
                owner_pid=owner_pid,
                owner_started=owner_started,
                busy=True,
            )
        if identity != OTHER:
            log.warning(
                "Embedded Lemonade (pid %s) is not answering on port %s%s",
                pid,
                port,
                (
                    ""
                    if identity == OWN
                    else ", and GAIA may not inspect it to confirm it is its own"
                ),
            )
            return EmbeddedStatus(
                installed=installed,
                running=False,
                version=state.get("version", self.version),
                port=int(port),
                dist_dir=self.dist_dir if installed else None,
                unresponsive_pid=int(pid),
                owner_pid=owner_pid,
                owner_started=owner_started,
            )

        self._report_gone(state)
        recorded = self._read_state()
        if recorded is not None and recorded.get("pid") == pid:
            self._clear_state()  # unless a start recorded a new server since
        if reap:
            # Safe without the lock: a concurrent start's backends have a live anchor.
            self._reap_orphaned_backends()
        return stopped

    def _reap_orphaned_backends(self) -> List[int]:
        """Kill backends a dead lemond of this install left running.

        lemond's llama-server children each hold gigabytes of memory. Killed
        without its tree, or crashed, lemond leaves them running, and the next
        start loads the same models again beside them. A process is reaped only
        when its executable is under this install's ``cache/bin`` and the
        process that anchored it (:func:`_anchor_pid`) is gone or was replaced
        by a younger one on the same pid. A tool the user runs from that
        directory has a live anchor -- their shell -- and is left alone, as are
        a live lemond's backends and anything outside the install.

        Returns:
            The pids killed.
        """
        import psutil

        bin_dir = self.cache_dir / "bin"
        # Names first: reading every process's path or parent takes seconds.
        names = {name.lower() for _, _, files in os.walk(bin_dir) for name in files}
        if not names:
            return []
        bin_root = os.path.normcase(str(bin_dir.resolve()))
        killed = []
        # Not process_iter: its per-pid cache keeps a reused pid's old name.
        for pid in psutil.pids():
            try:
                proc = psutil.Process(pid)
                if proc.name().lower() not in names:
                    continue
            # SystemError: macOS psutil reading a process as it exits.
            except (psutil.NoSuchProcess, psutil.AccessDenied, SystemError):
                continue
            try:
                exe = proc.exe()
                if not _inside(exe, bin_root):
                    continue
                anchor, born = _anchor_pid(proc), proc.create_time()
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError) as e:
                log.debug("Not reaping pid %s: cannot inspect it (%s)", proc.pid, e)
                continue
            if not _outlived(anchor, born):
                continue
            try:
                proc.kill()
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied as e:
                log.warning(
                    "Backend %s (pid %s) outlived the server that started it, "
                    "but GAIA may not stop it (%s). End it by hand: Task "
                    "Manager on Windows, `kill %s` elsewhere.",
                    exe,
                    proc.pid,
                    e,
                    proc.pid,
                )
                continue
            log.warning(
                "Stopped backend %s (pid %s): the server that started it is gone",
                exe,
                proc.pid,
            )
            killed.append(proc)
        # The next lemond loads models into the memory these release.
        _, alive = psutil.wait_procs(killed, timeout=5)
        for proc in alive:
            log.warning("Backend pid %s is still exiting after 5s", proc.pid)
        return [proc.pid for proc in killed]

    def _wedged(self, pid: int) -> bool:
        """Whether busy *pid* is wedged (see :class:`QuietWatch`).

        The record lives in :attr:`busy_since_path` so separate GAIA processes
        share it, and is replaced atomically so a reader never sees half of it.
        """
        seen = None
        try:
            raw = json.loads(self.busy_since_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("pid") == pid:
                seen = raw
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            log.warning("Resetting unreadable %s (%s)", self.busy_since_path, e)
        activity = backend_activity(pid)
        if activity is None:
            log.warning(
                "Could not inspect the backends of Embedded Lemonade (pid %s), so "
                "GAIA cannot tell a slow server from a stuck one; treating it as "
                "busy",
                pid,
            )
        record, wedged = QuietWatch.assess(seen, activity, time.time())
        if wedged:
            again = resample_backends(pid)
            if again != activity:
                record, wedged = QuietWatch.assess(None, again, time.time())
        if record is None or record is seen:
            return wedged
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.busy_since_path.with_name(
            f"{self.busy_since_path.name}.{os.getpid()}.{threading.get_ident()}"
        )
        try:
            tmp.write_text(json.dumps({"pid": pid, **record}), encoding="utf-8")
            os.replace(tmp, self.busy_since_path)
        except OSError as e:
            # Windows refuses a replace while another process reads the file.
            tmp.unlink(missing_ok=True)
            log.warning(
                "Could not record the backend activity of pid %s in %s (%s); "
                "the next check compares against the previous record",
                pid,
                self.busy_since_path,
                e,
            )
        return wedged

    def _log_tail(self, lines: int = 3) -> str:
        """The last *lines* non-health lines of lemond's log, `` | ``-joined."""
        try:
            with open(self.log_path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - _LOG_TAIL_BYTES))
                text = handle.read().decode("utf-8", errors="replace")
        except OSError as e:
            return f"<{self.log_path} unreadable: {e}>"
        kept = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and "health" not in line.lower()
        ]
        return " | ".join(kept[-lines:]) or f"<{self.log_path} is empty>"

    def _report_gone(self, state: dict) -> None:
        """Log how a recorded lemond ended, unless GAIA stopped it on purpose."""
        pid = int(state["pid"])
        spawned = _SPAWNED.get(pid)
        if state.get("stop_requested_by"):
            log.debug("Recorded instance (pid %s) is gone; GAIA stopped it", pid)
            _SPAWNED.pop(pid, None)
            return
        code, exited_at = _exit_details(pid)
        started_at = state.get("started_at")
        if started_at:
            end = exited_at if exited_at is not None else time.time()
            when = (
                f"started {time.strftime('%H:%M:%S', time.localtime(started_at))}, "
                f"{'exited' if exited_at is not None else 'found gone'} "
                f"{end - float(started_at):.0f}s later"
            )
        else:
            when = "start time not recorded"
        log.warning(
            "Embedded Lemonade exited without GAIA stopping it: pid %s, port %s, "
            "%s, %s%s. Last lines of %s: %s",
            pid,
            state.get("port"),
            when,
            _describe_exit_code(code),
            "" if spawned is not None else " (not started by this process)",
            self.log_path,
            self._log_tail(),
        )
        _SPAWNED.pop(pid, None)

    def recorded_health(self) -> Tuple[bool, Optional[dict]]:
        """Ask the recorded instance for its ``/health`` payload.

        Returns:
            ``(recorded, health)``: whether a recorded instance is still
            running, and its health payload, or None when it did not answer.
            A record whose process has exited counts as no instance.
        """
        state = self._read_state()
        port = state.get("port") if state else None
        api_key = state.get("api_key") if state else None
        if not (port and api_key):
            return False, None
        health = self._health(int(port), api_key)
        if health is not None:
            return True, health
        pid = state.get("pid")
        if not pid:
            return False, None
        spawned = _SPAWNED.get(int(pid))
        if spawned is not None and spawned.poll() is not None:
            return False, None
        if self._identify(int(pid), int(port), api_key) == OTHER:
            return False, None
        return True, None

    def current_api_key(self) -> Optional[str]:
        """Return the API key of the recorded instance, if there is one.

        Every request to the private server needs this as a bearer token.
        Callers that only need to hand it to a shell should point the user at
        :attr:`env_path` rather than printing it.

        Returns:
            The bearer token, or None when no instance is recorded.
        """
        state = self._read_state()
        return state.get("api_key") if state else None

    def claim(self, owner_pid: int, owner_started: Optional[float] = None) -> None:
        """Record the GAIA daemon that owns the running instance.

        Args:
            owner_pid: The daemon's pid.
            owner_started: Its process start time.

        Raises:
            EmbeddedLemonadeError: No instance is recorded to claim.
        """
        with self._instance_lock():
            state = self._read_state()
            if not state:
                raise EmbeddedLemonadeError(
                    f"No embedded Lemonade is recorded in {self.state_path}, so "
                    "there is nothing to take ownership of. Start it with "
                    "`gaia daemon start`."
                )
            owner = {"owner_pid": owner_pid, "owner_started": owner_started}
            if any(state.get(k) != v for k, v in owner.items()):
                self._write_state({**state, **owner})

    @contextmanager
    def _instance_lock(self, timeout: float = _START_TIMEOUT + 30.0):
        """Hold the cross-process lock over starting, stopping or claiming.

        ``gaia init``, ``gaia lemonade embedded start`` and the daemon can each
        start the server. Without this, two that start at once both spawn, and
        the one that loses the port clears the state file the winner wrote,
        leaving a server nothing can find to stop.

        Raises:
            EmbeddedLemonadeError: Another GAIA process held it past *timeout*.
        """
        from gaia.daemon.lock import try_lock, unlock

        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / "instance.lock"
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            deadline = time.monotonic() + timeout
            while not try_lock(fd):
                if time.monotonic() >= deadline:
                    raise EmbeddedLemonadeError(
                        f"Another GAIA process has been starting or stopping "
                        f"Lemonade Server for {timeout:.0f}s and holds {path}. "
                        f"Wait for it, or check {self.log_path}, then retry."
                    )
                time.sleep(0.1)
            try:
                yield
            finally:
                unlock(fd)
        finally:
            os.close(fd)

    def _read_last_port(self) -> Optional[int]:
        """The port the last start used, or None when there is no usable record."""
        try:
            raw = json.loads(self.last_port_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            log.warning(
                "Ignoring unreadable %s (%s); choosing a new port",
                self.last_port_path,
                e,
            )
            return None
        port = raw.get("port") if isinstance(raw, dict) else None
        if isinstance(port, bool) or not isinstance(port, int):
            log.warning(
                "Ignoring %s: it holds no port number; choosing a new port",
                self.last_port_path,
            )
            return None
        return port if 1024 <= port <= 65535 else None

    def last_port(self) -> Optional[int]:
        """The port the last start used: where a stopped server comes back."""
        return self._read_last_port()

    def _choose_port(self) -> int:
        """Reuse the last start's port while it is free, else take a new one."""
        last = self._read_last_port()
        if last is not None:
            if _port_free(last):
                return last
            log.info(
                "Port %s from the last start is in use by another program; "
                "starting on a new port",
                last,
            )
        return _free_port()

    def _record_port(self, port: int) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.last_port_path.write_text(json.dumps({"port": port}), encoding="utf-8")

    def _record_key(self, api_key: str) -> None:
        self._write_private(self.last_key_path, api_key)

    def _reusable_key(self, port: int) -> Optional[str]:
        """The last start's key when this start lands on the same port, else None.

        A new port means running agents cannot reach the server anyway, and the
        old port may now belong to a stranger they sent the key to, so it rotates.
        """
        if port != self._read_last_port():
            return None
        path = self.last_key_path
        try:
            mode = path.stat().st_mode
            key = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as e:
            log.warning("Ignoring unreadable %s (%s); starting with a new key", path, e)
            return None
        if platform.system() != "Windows" and mode & 0o077:
            log.warning(
                "Ignoring %s: other users can read it; starting with a new key",
                path,
            )
            return None
        if not _API_KEY_RE.fullmatch(key):
            log.warning(
                "Ignoring %s: it holds no valid key; starting with a new key", path
            )
            return None
        return key

    def _write_env_file(self, port: int, api_key: str) -> Path:
        """Write the sourceable credentials file for the running instance.

        Created owner-only, and removed first so the mode applies: ``open``
        honours its mode argument only when it creates the file, so rewriting
        one left behind by an earlier build would keep that file's permissions.

        Windows ignores the mode bits; there the file is protected by the ACL
        it inherits from the user's profile directory.

        Args:
            port: Port the instance listens on.
            api_key: Bearer token the instance requires.

        Returns:
            Path to the written file.
        """
        base_url = self.base_url_for(port)
        # The marker lets GAIA recognise these values as its own server's and
        # follow the live state file once this port and key go stale.
        if platform.system() == "Windows":
            body = (
                f'$env:LEMONADE_BASE_URL = "{base_url}"\n'
                f'$env:LEMONADE_API_KEY = "{api_key}"\n'
                f'$env:{EMBEDDED_ENV_MARKER} = "1"\n'
            )
        else:
            body = (
                f'export LEMONADE_BASE_URL="{base_url}"\n'
                f'export LEMONADE_API_KEY="{api_key}"\n'
                f'export {EMBEDDED_ENV_MARKER}="1"\n'
            )

        self.root.mkdir(parents=True, exist_ok=True)
        self.env_path.unlink(missing_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        descriptor = os.open(self.env_path, flags, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(body)
        return self.env_path

    def env_load_command(self) -> str:
        """Return the shell command that loads the credentials file.

        Returns:
            A command the user can paste to set both environment variables.
        """
        if platform.system() == "Windows":
            return f". {self.env_path}"
        return f"source {self.env_path}"

    @staticmethod
    def base_url_for(port: int) -> str:
        """Return the OpenAI-compatible base URL for *port*.

        Args:
            port: Port the instance listens on.

        Returns:
            A URL suitable for ``LEMONADE_BASE_URL``.
        """
        return f"http://localhost:{port}/api/v1"

    def start(
        self,
        port: Optional[int] = None,
        timeout: float = _START_TIMEOUT,
        install_if_missing: bool = True,
        owner_pid: Optional[int] = None,
        owner_started: Optional[float] = None,
        upgrade_mismatch: bool = False,
    ) -> EmbeddedStatus:
        """Start the private daemon and wait for it to answer.

        Args:
            port: Port to bind. When omitted, the last start's port is reused
                if it is free, else a free one is chosen; either way it is
                recorded for the next start.
            timeout: Seconds to wait for the health endpoint.
            install_if_missing: Download the artifact when it is not unpacked.
            owner_pid: The GAIA daemon starting it, recorded as its owner.
            owner_started: That daemon's process start time.
            upgrade_mismatch: Download this version, even when
                *install_if_missing* is false, if it replaces another
                parseable version that is installed or running.

        Returns:
            Status of the running instance.

        Raises:
            EmbeddedLemonadeError: Not installed, the daemon exited, or it
                never became healthy.
        """
        with self._instance_lock():
            return self._start_locked(
                port,
                timeout,
                install_if_missing,
                owner_pid,
                owner_started,
                upgrade_mismatch,
            )

    def is_version_mismatch(self, version: Optional[str]) -> bool:
        """Whether a parseable *version* differs from this instance's target."""
        found, target = parse_version(version), parse_version(self.version)
        return found is not None and target is not None and found != target

    def _ensure_installed(
        self, install_if_missing: bool, upgrade_mismatch: bool, upgrading: bool
    ) -> None:
        if self.is_installed():
            return
        replaces = upgrading or self.replaces_other_install()
        if not install_if_missing and not (upgrade_mismatch and replaces):
            raise EmbeddedLemonadeError(
                f"Embedded Lemonade {self.version} is not installed at "
                f"{self.dist_dir}. Run `gaia lemonade embedded start` "
                f"without --no-install to download it."
            )
        self.install()

    def _start_locked(
        self,
        port: Optional[int],
        timeout: float,
        install_if_missing: bool,
        owner_pid: Optional[int],
        owner_started: Optional[float],
        upgrade_mismatch: bool,
    ) -> EmbeddedStatus:
        existing = self._status(reap=False)
        if existing.running and self.is_version_mismatch(existing.version):
            # Download first, so a failed repair leaves the running server up.
            try:
                self._ensure_installed(
                    install_if_missing, upgrade_mismatch, upgrading=True
                )
            except EmbeddedLemonadeError as e:
                raise EmbeddedLemonadeError(
                    f"Could not upgrade embedded Lemonade {existing.version} to "
                    f"{self.version}, so {existing.version} is still running on "
                    f"port {existing.port}. {e}"
                ) from e
            log.warning(
                "Embedded Lemonade %s is running; replacing it with %s",
                existing.version,
                self.version,
            )
            self._stop_locked(_STOP_TIMEOUT)
            existing = self._status(reap=False)
        if existing.running:
            if existing.version != self.version:
                raise EmbeddedLemonadeError(
                    f"Embedded Lemonade {existing.version} is already running on "
                    f"port {existing.port}, but GAIA now targets "
                    f"{self.version}. Run `gaia lemonade embedded stop` first, "
                    f"then start again to pick up the new version."
                )
            log.info(
                "Embedded Lemonade already running on port %s%s",
                existing.port,
                " (busy loading or swapping a model)" if existing.busy else "",
            )
            return existing

        if existing.unresponsive_pid:
            raise EmbeddedLemonadeError(
                f"Embedded Lemonade (pid {existing.unresponsive_pid}) is running "
                f"but not answering on port {existing.port}: it answers neither "
                f"health nor liveness, or its backends have done no work for "
                f"over {_QUIET_SECONDS // 60} minutes. "
                f"Starting another would leave two servers behind. Check "
                f"{self.log_path} for why it stalled; if it shows no progress, run "
                f"`gaia lemonade embedded stop`, then start again."
            )

        self._ensure_installed(install_if_missing, upgrade_mismatch, upgrading=False)

        self._reap_orphaned_backends()
        self.write_config()
        chosen = port is None
        port = port or self._choose_port()
        deadline = time.monotonic() + timeout
        attempt = 1
        while True:
            process, api_key, started_at = self._spawn(port, owner_pid, owner_started)
            try:
                self._wait_healthy(process, port, api_key, timeout, deadline)
                break
            except _PortTaken as taken:
                self._discard(process)
                out_of_time = deadline - time.monotonic() < _MIN_RETRY_SECONDS
                if not chosen or attempt >= _PORT_ATTEMPTS or out_of_time:
                    what = (
                        "is in use by another program"
                        if not chosen
                        else f"was taken by another program first (tried "
                        f"{attempt} port{'s' if attempt > 1 else ''})"
                    )
                    raise EmbeddedLemonadeError(
                        f"Embedded Lemonade could not bind port {port}: it "
                        f"{what}. Run "
                        f"`gaia lemonade embedded start --port <free port>`, or "
                        f"free the port; {self.log_path} has the daemon's own "
                        f"error."
                    ) from taken
                previous, port = port, _free_port()
                attempt += 1
                log.warning(
                    "Port %s was taken by another program before Lemonade could "
                    "bind it; retrying on port %s (attempt %s of %s)",
                    previous,
                    port,
                    attempt,
                    _PORT_ATTEMPTS,
                )
            except BaseException:
                self._discard(process)
                raise

        self._write_state(
            {
                "pid": process.pid,
                "port": port,
                "api_key": api_key,
                "version": self.version,
                "owner_pid": owner_pid,
                "owner_started": owner_started,
                "started_at": started_at,
                "ca_supplied": self._ca_supplied,
            }
        )
        self._write_env_file(port, api_key)
        self._record_port(port)
        self._record_key(api_key)
        log.info("Embedded Lemonade %s ready on port %s", self.version, port)
        return EmbeddedStatus(
            installed=True,
            running=True,
            version=self.version,
            port=port,
            pid=process.pid,
            base_url=self.base_url_for(port),
            dist_dir=self.dist_dir,
            owner_pid=owner_pid,
            owner_started=owner_started,
        )

    def _spawn(
        self, port: int, owner_pid: Optional[int], owner_started: Optional[float]
    ) -> Tuple[subprocess.Popen, str, float]:
        """Launch lemond on *port* and record it before it is healthy.

        Returns:
            The process, the API key it was started with, and when it started.
        """
        # Running agents hold the last key; a new one would 401 them.
        api_key = self._reusable_key(port) or secrets.token_urlsafe(32)

        from gaia.llm.fireworks_known_models import start_env

        env = child_env(
            {
                "LEMONADE_API_KEY": api_key,
                **vulkan_workarounds(),
                **start_env(self.config_dir),
            }
        )

        argv = [
            str(self.daemon_path),
            str(self.cache_dir),
            str(self.config_dir),
            "--port",
            str(port),
        ]
        log.info("Starting embedded Lemonade: %s", " ".join(argv))
        self.root.mkdir(parents=True, exist_ok=True)
        overlay = None
        if sys.platform.startswith("linux"):
            from gaia.llm.npu_linux import raise_memlock_soft_limit

            overlay = self._ca_overlay()
            # FastFlowLM pins the model in locked memory, and inherits lemond's limit.
            raise_memlock_soft_limit()

        # Own group/session so the server outlives the CLI process that spawned
        # it. A hidden console, not none: lemond's llama/whisper/kokoro children
        # inherit it instead of each opening a blank window.
        kwargs = background_popen_kwargs()

        with open(self.log_path, "ab") as logfile:
            self._spawn_log_offset = logfile.tell()
            popen = functools.partial(
                popen_outliving_job,
                argv,
                env=env,
                stdout=logfile,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                cwd=str(self.dist_dir),
                **kwargs,
            )
            self._ca_supplied = False
            if overlay is None:
                process = popen()
            else:
                from gaia.llm.lemonade_tls import (
                    CaOverlayError,
                    ca_store_problem,
                    enter_ca_overlay,
                )

                try:
                    process = popen(preexec_fn=enter_ca_overlay(overlay))
                    self._ca_supplied = True
                    log.info(
                        "lemond sees %s at the CA path it reads, in its own "
                        "mount namespace",
                        overlay.bundle,
                    )
                except (CaOverlayError, subprocess.SubprocessError) as e:
                    # Local models still run without it, so warn rather than refuse.
                    log.warning(
                        "GAIA could not start the model server in its own mount "
                        "namespace (%s; %s has the reason). %s",
                        e,
                        self.log_path,
                        ca_store_problem(),
                    )
                    process = popen()
        _SPAWNED[process.pid] = process
        started_at = time.time()

        # Record the instance before waiting: an interrupt during the wait must
        # still leave `stop` able to find and kill what we just spawned.
        self._write_state(
            {
                "pid": process.pid,
                "port": port,
                "api_key": api_key,
                "version": self.version,
                "owner_pid": owner_pid,
                "owner_started": owner_started,
                "started_at": started_at,
                "ca_supplied": self._ca_supplied,
            }
        )
        return process, api_key, started_at

    def _ca_overlay(self):
        """The CA mirror lemond needs on this host, or None when it needs none.

        Logs the remedy when no mirror can be built: local models still run
        without one, so that is a warning, not a refusal.
        """
        from gaia.llm.lemonade_tls import (
            CaOverlayError,
            ca_store_problem,
            plan_ca_overlay,
        )

        try:
            overlay = plan_ca_overlay(self.root)
        except CaOverlayError as e:
            log.warning("%s %s", e, ca_store_problem())
            return None
        if overlay is None:
            problem = ca_store_problem()
            if problem:
                log.warning(problem)
        return overlay

    def ca_problem(self) -> Optional[str]:
        """Why the running lemond cannot verify HTTPS, or None when it can.

        None when the last start showed lemond a CA file the host lacks.
        """
        from gaia.llm.lemonade_tls import ca_store_problem

        state = self._read_state() or {}
        if state.get("ca_supplied"):
            return None
        return ca_store_problem()

    def _wait_healthy(
        self,
        process: subprocess.Popen,
        port: int,
        api_key: str,
        timeout: float,
        deadline: float,
    ) -> None:
        """Wait for a freshly spawned lemond to answer health.

        Raises:
            _PortTaken: It exited because another program holds *port*.
            EmbeddedLemonadeError: It exited for another reason, or did not
                answer by *deadline*.
        """
        while time.monotonic() < deadline:
            if process.poll() is not None:
                # lemond exits when either loopback address is already bound.
                try:
                    taken = not _port_free(port)
                except OSError as e:
                    log.warning("Could not check whether port %s is free: %s", port, e)
                    taken = False
                if taken:
                    raise _PortTaken(port)
                message = self._exit_message(process, port, api_key)
                if _missing_fedora_openssl3(message):
                    raise FedoraOpenSSL3Missing(message, ostree=_OSTREE_BOOTED.exists())
                raise EmbeddedLemonadeExitedError(message)
            if self._health(port, api_key) is not None:
                return
            time.sleep(0.25)
        raise EmbeddedLemonadeError(
            f"Embedded Lemonade did not answer {_HEALTH_PATH} on port "
            f"{port} within {timeout:.0f}s. Read {self.log_path} for what "
            f"it was doing, then retry."
        )

    def _exit_message(self, process: subprocess.Popen, port: int, api_key: str) -> str:
        """Why lemond quit during start, quoting its own last errors."""
        head = (
            f"Embedded Lemonade exited immediately "
            f"({_describe_exit_code(process.returncode)}) on port {port}."
        )
        try:
            said = _startup_output(self.log_path, self._spawn_log_offset, (api_key,))
        except OSError as e:
            return f"{head} Its log {self.log_path} could not be read ({e})."
        if not said:
            return f"{head} It wrote nothing before exiting. Full log: {self.log_path}"
        return f"{head} Lemonade said:\n{said}\nFull log: {self.log_path}"

    def _discard(self, process: subprocess.Popen) -> None:
        """Kill a start that failed and forget it, unless another took over."""
        _SPAWNED.pop(process.pid, None)
        if process.poll() is None:
            self._terminate(process)
        recorded = self._read_state()
        if recorded is None or recorded.get("pid") == process.pid:
            self._clear_state()

    def stop(
        self,
        timeout: float = _STOP_TIMEOUT,
        allow_live_owner: bool = False,
        *,
        still_wanted: Optional[Callable[[], bool]] = None,
    ) -> bool:
        """Stop the recorded instance and its inference backends.

        Reaches a daemon that has stopped answering as well as a healthy one,
        so a stalled server can still be cleaned up. The pid is only signalled
        after :meth:`_identify` confirms it is GAIA's lemond, so a recycled
        pid -- or a user's own Lemonade -- is never killed by mistake. Nor is
        one another running GAIA daemon owns, or one in a GAIA home whose
        daemon lock another process holds.

        Args:
            timeout: Seconds to wait for the daemon to exit.
            allow_live_owner: Stop it even while its owner daemon runs; only
                for a restart that hands it straight back to that owner.
            still_wanted: A conditional stop may be withdrawn after identification.

        Returns:
            True if an instance was stopped, False if none was running or the
            caller withdrew the stop.

        Raises:
            EmbeddedLemonadeOwnedElsewhere: Another running daemon owns it.
            EmbeddedLemonadeError: The process would not terminate, or the
                recorded pid could not be confirmed as GAIA's server.
        """
        with self._instance_lock():
            return self._stop_locked(timeout, allow_live_owner, still_wanted)

    def _stop_locked(
        self,
        timeout: float,
        allow_live_owner: bool = False,
        still_wanted: Optional[Callable[[], bool]] = None,
    ) -> bool:
        current = self.status()
        state = self._read_state()
        if state is None or not (current.running or current.unresponsive_pid):
            self._clear_state()
            return False

        pid = int(state["pid"])
        if not allow_live_owner:
            from gaia.daemon.singleton import stop_refusal

            refusal = stop_refusal(
                self.root.parent, pid, current.owner_pid, current.owner_started
            )
            if refusal is not None:
                log.warning("Not stopping embedded Lemonade: %s", refusal)
                raise EmbeddedLemonadeOwnedElsewhere(refusal)
        port = int(state["port"])
        api_key = state["api_key"]
        identity = self._identify(pid, port, api_key)
        if identity == UNKNOWN:
            raise EmbeddedLemonadeError(
                f"GAIA may not inspect pid {pid}, the Lemonade Server recorded in "
                f"{self.state_path}, so it did not stop it. It was probably "
                "started from an administrator terminal: run "
                "`gaia lemonade embedded stop` from one."
            )
        if identity == OTHER:
            # Something answers with GAIA's key, but the recorded pid now runs
            # another program: never signal it.
            raise EmbeddedLemonadeError(
                f"GAIA's Lemonade Server answers on port {port}, but pid {pid} "
                f"recorded in {self.state_path} is not it, so GAIA killed "
                f"nothing. Stop the server by hand (`gaia kill --port {port}`), "
                f"then delete {self.state_path}."
            )
        # A caller can connect while we wait for the instance lock or identify
        # lemond. Let it keep the server before recording a deliberate stop.
        if still_wanted is not None and not still_wanted():
            return False
        log.info("Stopping embedded Lemonade (pid %s, port %s)", pid, port)

        # Any process that finds it gone now knows the exit was deliberate.
        self._write_state({**state, "stop_requested_by": os.getpid()})
        try:
            self._kill_tree(pid)
        except EmbeddedLemonadeError:
            self._write_state(state)
            raise
        spawned = _SPAWNED.pop(pid, None)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            gone = self._health(port, api_key, timeout=1.0) is None
            # Reap our own child, or a zombie keeps its pid alive until we exit.
            reaped = spawned is None or spawned.poll() is not None
            if gone and reaped and self._identify(pid, port, api_key) != OWN:
                self._clear_state()
                log.info("Embedded Lemonade stopped")
                return True
            time.sleep(0.25)

        raise EmbeddedLemonadeError(
            f"Embedded Lemonade (pid {pid}) is still alive {timeout:.0f}s after "
            f"being asked to stop. Kill it with `gaia kill --port {port}`, then "
            f"delete {self.state_path}."
        )

    def uninstall(self) -> bool:
        """Remove the embedded Lemonade runtime and its private state.

        The runtime owns the whole ``<GAIA_HOME>/lemonade`` tree, including
        downloaded backends and credentials. Refuse to remove it while the
        daemon is reachable (or alive but unresponsive), so callers cannot
        leave a running process with deleted files beneath it.

        Returns:
            True when a runtime was removed, or False when none existed.

        Raises:
            EmbeddedLemonadeError: The daemon is still running or the runtime
                could not be removed.
        """
        status = self.status()
        if status.running or status.unresponsive_pid:
            raise EmbeddedLemonadeError(
                "Cannot uninstall embedded Lemonade while it is running. "
                "Run `gaia lemonade embedded stop` first."
            )
        if not self.root.exists():
            return False
        try:
            shutil.rmtree(self.root)
        except OSError as e:
            raise EmbeddedLemonadeError(
                f"Could not remove embedded Lemonade from {self.root}: {e}. "
                "Check that its files are writable, then retry."
            ) from e
        return True

    @staticmethod
    def _kill_tree(pid: int) -> None:
        """Terminate a daemon and the backend processes it spawned.

        llama-server children hold gigabytes of GPU memory, so killing only the
        daemon would leak them.

        Args:
            pid: Process id of the daemon, confirmed to be lemond.

        Raises:
            EmbeddedLemonadeError: The signal could not be delivered.
        """
        try:
            if platform.system() == "Windows":
                subprocess.run(
                    [taskkill_exe(), "/PID", str(pid), "/T", "/F"],
                    check=True,
                    capture_output=True,
                    timeout=30,
                    **windows_hidden_popen_kwargs(),
                )
            else:
                # start() makes the daemon a session leader, so its backends
                # share its process group. killpg/getpgid are POSIX-only, so
                # the no-member warning is a false positive on Windows.
                pgid = os.getpgid(pid)  # pylint: disable=no-member
                if pgid == pid:
                    os.killpg(pgid, signal.SIGTERM)  # pylint: disable=no-member
                else:
                    # Not a group leader, so the group is someone else's:
                    # signal lemond and its own descendants only.
                    EmbeddedLemonade._kill_descendants_then(pid)
        except ProcessLookupError:
            log.debug("Process %s already gone", pid)
        except (OSError, subprocess.SubprocessError) as e:
            raise EmbeddedLemonadeError(
                f"Could not terminate embedded Lemonade (pid {pid}): {e}. Kill "
                f"it by hand and delete the state file, then retry."
            ) from e

    @staticmethod
    def _kill_descendants_then(pid: int) -> None:
        """SIGTERM *pid*'s descendants, then *pid* itself."""
        import psutil

        try:
            children = psutil.Process(pid).children(recursive=True)
        except psutil.NoSuchProcess as e:
            raise ProcessLookupError(pid) from e
        for child in children:
            try:
                os.kill(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                log.debug("Backend pid %s already gone", child.pid)
        os.kill(pid, signal.SIGTERM)

    def unload_models(self, name: Optional[str] = None, timeout: float = 30.0) -> bool:
        """Unload *name*, or every model, from the running instance.

        Returns:
            True if the instance unloaded, False if none is running or *name*
            is not loaded.

        Raises:
            EmbeddedLemonadeError: The instance refused or did not answer.
        """
        current = self.status()
        api_key = self.current_api_key()
        if not current.running or not api_key:
            return False
        request = urllib.request.Request(
            f"http://127.0.0.1:{current.port}/api/v1/unload",
            method="POST",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        if name is not None:
            request.data = json.dumps({"model_name": name}).encode()
            request.add_header("Content-Type", "application/json")
        what = name or "its models"
        try:
            with urlopen(request, timeout=timeout) as response:
                response.read()
        except (urllib.error.URLError, OSError) as e:
            if name and getattr(e, "code", None) == 404:
                return False
            raise EmbeddedLemonadeError(
                f"GAIA's Lemonade Server on port {current.port} did not unload "
                f"{what}: {e}. Read {self.log_path}; `gaia lemonade embedded stop` "
                "frees the memory by stopping it."
            ) from e
        log.info(
            "Unloaded %s from embedded Lemonade (port %s)",
            name or "every model",
            current.port,
        )
        return True

    def still_loading(self, settle: float = 3.0) -> bool:
        """Whether a model is still loading just after :meth:`unload_models`.

        lemond answers an unload without touching a load in progress, and
        ``/health`` doesn't list one, so its backend process is the evidence.

        Args:
            settle: Seconds given to the backends the unload stopped to exit.
        """
        import psutil

        pid = self.status().pid
        if not pid:
            return False
        bin_root = os.path.normcase(str((self.cache_dir / "bin").resolve()))
        loading = []
        try:
            for child in psutil.Process(pid).children(recursive=True):
                try:
                    if _inside(child.exe(), bin_root):
                        loading.append(child)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except psutil.NoSuchProcess:
            return False
        return bool(psutil.wait_procs(loading, timeout=settle)[1])

    def awaited(self) -> bool:
        """Whether another program holds a connection open to the running instance.

        ``/health`` doesn't count a request that waits for a model to load.
        """
        import psutil

        current = self.status()
        if not current.pid or not current.port:
            return False

        def connected(pid: int) -> list:
            process = psutil.Process(pid)
            # net_connections is psutil 6+; setup.py allows 5.9.
            read = getattr(process, "net_connections", None) or process.connections
            return [c for c in read(kind="tcp") if c.status == psutil.CONN_ESTABLISHED]

        try:
            mine = {c.laddr.port for c in connected(os.getpid())}
            return any(
                c.laddr.port == current.port and c.raddr.port not in mine
                for c in connected(current.pid)
            )
        except psutil.NoSuchProcess:
            return False
        except psutil.AccessDenied:
            return True  # can't tell, so nothing is stopped

    def _terminate(self, process: subprocess.Popen) -> None:
        """Kill a daemon that never became healthy, and anything it spawned.

        Args:
            process: The spawned daemon.
        """
        try:
            self._kill_tree(process.pid)
        except EmbeddedLemonadeError as e:
            log.warning("Could not clean up failed start: %s", e)
            process.kill()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            log.warning("Embedded Lemonade pid %s ignored kill", process.pid)

    # -- backends ---------------------------------------------------------

    def install_backend(self, spec: str, timeout: float = 1800.0) -> Dict:
        """Download an inference backend into the private cache.

        Backends are not part of the embeddable artifact. ``llamacpp:cpu`` and
        ``llamacpp:vulkan`` together are ~141 MB and cover GAIA's default
        models; ``llamacpp:rocm`` pulls a ~4.3 GB per-GPU ROCm runtime.
        Lemonade can report success yet keep an older build, so one still
        short of ``installed`` is installed once more with ``--force``.

        Args:
            spec: ``recipe:backend``, e.g. ``llamacpp:vulkan``.
            timeout: Seconds to allow the download.

        Returns:
            The backend's ``/system-info`` entry after installing, or ``{}``
            when Lemonade doesn't report it.

        Raises:
            EmbeddedLemonadeError: No instance is running, or the install
                failed.
        """
        status = self.status()
        if not status.running:
            raise EmbeddedLemonadeError(
                "Cannot install a backend: no embedded Lemonade is running. "
                "Start it first with `gaia lemonade embedded start`."
            )
        api_key = self.current_api_key()
        if not api_key:
            raise EmbeddedLemonadeError(
                f"The embedded instance answered but {self.state_path} has no "
                f"API key. Run `gaia lemonade embedded stop` then `start` to "
                f"re-record it."
            )
        self._run_backend_install(spec, status.port, api_key, timeout, force=False)
        entry = self._backend_entry(spec, status.port, api_key)
        if entry.get("state") in ("installable", "update_required", "update_available"):
            log.warning(
                "Lemonade kept %s at %s (%s); installing again with --force",
                spec,
                entry.get("version") or "no version",
                entry.get("state"),
            )
            self._run_backend_install(spec, status.port, api_key, timeout, force=True)
            entry = self._backend_entry(spec, status.port, api_key)
        log.info("Installed backend %s: %s", spec, entry.get("state"))
        return entry

    def _backend_entry(self, spec: str, port: int, api_key: str) -> Dict:
        """``recipes.<recipe>.backends.<backend>`` from ``/system-info``, or ``{}``."""
        recipe, _, backend = spec.partition(":")
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/system-info",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        try:
            with urlopen(request, timeout=30) as response:
                info = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise EmbeddedLemonadeError(
                f"Installed backend '{spec}', but GAIA's Lemonade Server on port "
                f"{port} didn't report it afterwards: {e}. Read {self.log_path}."
            ) from e
        recipes = info.get("recipes") if isinstance(info, dict) else None
        entry = recipes.get(recipe) if isinstance(recipes, dict) else None
        backends = entry.get("backends") if isinstance(entry, dict) else None
        found = backends.get(backend) if isinstance(backends, dict) else None
        return found if isinstance(found, dict) else {}

    def _run_backend_install(
        self, spec: str, port: int, api_key: str, timeout: float, force: bool
    ) -> None:
        """Run ``lemonade backends install`` for *spec* against *port*."""
        argv = [str(self.client_path), "--port", str(port), "backends", "install"]
        if force:
            argv.append("--force")
        argv.append(spec)
        env = child_env({"LEMONADE_API_KEY": api_key})
        try:
            result = subprocess.run(
                argv,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                **windows_hidden_popen_kwargs(),
            )
        except subprocess.TimeoutExpired as e:
            raise EmbeddedLemonadeError(
                f"Installing backend '{spec}' timed out after {timeout:.0f}s. "
                f"Large backends (ROCm is ~4.3 GB) need a longer timeout or a "
                f"faster link; retry, or check {self.log_path}."
            ) from e

        if result.returncode != 0:
            raise EmbeddedLemonadeError(
                f"Installing backend '{spec}' failed (exit "
                f"{result.returncode}): {(result.stderr or result.stdout).strip()}. "
                f"Run `{self.client_path} --port {port} backends` to see "
                f"which specs this machine supports."
            )
