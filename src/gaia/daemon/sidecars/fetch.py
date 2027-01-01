# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Verified binary fetch (port of fetch.ts) — the security boundary.

Three verified sources, checked in order; there is NO 'use it anyway' path:

1. **Agent Hub install** — a binary the Hub installer already verified against
   the hub manifest's server-computed SHA-256 and recorded in its ``.installed``
   sentinel (#2086). Re-checked against that sentinel here before every spawn.
2. **Installer-placed flagship** — the ``gaia-agent`` install.sh/install.ps1
   or a terminal package verified and recorded beside itself in
   ``gaia-agent.install.json``.
   Re-checked against that record before every spawn, like source 1.
3. **Lock fetch** — resolve the host platform -> look up the artifact in
   binaries.lock.json -> download -> **verify its SHA-256 against the lock and
   raise loudly on any mismatch** -> write to a temp file -> chmod +x on POSIX ->
   move atomically into the cache. Source 3 is a repo-checkout/npm-package convenience: the lock is
   NOT wheel package data, so on a pip install the Hub install (source 1, which
   verifies against the hub manifest) is the only path — an absent lock reports
   "not installed" with an install remedy, never a broken-install error.

A tampered/truncated binary is rejected before it can ever be spawned.

Relocated from ``gaia.ui.sidecar.fetch`` (issue #2142, T1). Generalization
capped to relocation: ``default_cache_dir`` now takes the agent's cache dir
name (from its spec) instead of hardcoding "email" — everything else is
unchanged.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from gaia.config import gaia_agents_dir
from gaia.daemon.paths import _replace_file
from gaia.daemon.sidecars import platform as plat
from gaia.daemon.sidecars.errors import (
    BinaryNotFoundError,
    IntegrityError,
    PlatformError,
    SidecarError,
)
from gaia.env import child_env
from gaia.logger import get_logger
from gaia.this_pc import proxies_for

logger = get_logger(__name__)

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

# Metadata probes never authenticate to the API listener or a model server.
_PROBE_DENY = (
    "GAIA_API_KEY",
    "LEMONADE_API_KEY",
    "FIREWORKS_API_KEY",
    "ANTHROPIC_API_KEY",
)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: Path) -> Optional[str]:
    # Streamed: `gaia init --check` hashes a ~160 MB agent on every call.
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def verify_sha256(data: bytes, expected: str, source_label: str) -> str:
    """Raise ``IntegrityError`` loudly on mismatch — the no-silent-fallback gate."""
    actual = sha256_hex(data)
    if actual.lower() != expected.lower():
        raise IntegrityError(
            f"SHA-256 mismatch for {source_label}:\n"
            f"  expected {expected}\n  actual   {actual}\n"
            "Refusing to use a binary that does not match binaries.lock.json. The "
            "download may be corrupt, truncated, or tampered with. Re-run the fetch; "
            "if it persists, the lock may be stale relative to the published artifact."
        )
    return actual


def default_cache_dir(agent_dir_name: str = "gaia") -> Path:
    return gaia_agents_dir() / agent_dir_name


@dataclass(frozen=True)
class FetchResult:
    binary_path: Path
    platform_key: str
    sha256: str
    url: str
    cached: bool
    # Installed binary version (hub sentinel / lock agentVersion). The manager
    # negotiates secret delivery off this BEFORE spawn (#2149).
    version: Optional[str] = None


def _join_url(base: str, name: str) -> str:
    return f"{base.rstrip('/')}/{name.lstrip('/')}"


FLAGSHIP_AGENT_ID = "gaia"


def install_command(agent_id: str) -> Optional[str]:
    """The command that installs *agent_id*, or None when nothing publishes it.

    `gaia init` installs the flagship whenever no install sentinel says it is
    there. GAIA publishes no other agent, so no command installs one.
    """
    if agent_id == FLAGSHIP_AGENT_ID:
        return "gaia init"
    return None


def _install_remedy(agent_dir_name: str) -> str:
    command = install_command(agent_dir_name)
    if command is None:
        return (
            f"GAIA publishes only its flagship agent, so there is no "
            f"'{agent_dir_name}' download to install. To run it from source, "
            "use dev mode."
        )
    return (
        f"Install it with `{command}` (or Install in the Agent UI), which "
        "downloads the published binary and verifies its SHA-256 against the "
        "published manifest — independent of this lock. The background service "
        "reads the install from disk on the agent's next start. To run from "
        "source instead, use dev mode."
    )


def _load_lock_or_install_hint(
    lock_path: Optional[Path], agent_dir_name: str
) -> "plat.BinaryLock":
    """Load the binary lock, mapping "no lock at all" to an install remedy.

    binaries.lock.json is a repo-checkout/npm-package asset, not wheel package
    data — a pip-installed ``amd-gaia`` has no such file, and the hub manifest
    (which the Agent Hub installer verifies against) is the real source of
    truth for published artifacts. So an absent default lock means "this agent
    is not installed yet", not "your install is broken": say so.
    """
    try:
        return plat.load_lock(lock_path, agent_dir_name)
    except PlatformError as e:
        if lock_path is not None:
            # An explicitly-supplied lock that cannot be read is a caller
            # contract violation, not a missing install — surface it as-is.
            raise
        # The lock path means nothing to a user of an installed GAIA.
        logger.debug("sidecar fetch: no binary lock: %s", e)
        raise BinaryNotFoundError(
            f"no verified '{agent_dir_name}' agent binary is installed. "
            f"{_install_remedy(agent_dir_name)}"
        ) from e


def _hub_installed_binary(cache: Path, platform_key: str) -> Optional[FetchResult]:
    """Return the Hub-installed binary in *cache* if its sentinel verifies it.

    The Agent Hub installer verifies every artifact against the hub manifest's
    server-computed SHA-256 and records it in a ``.installed`` sentinel next to
    the binary (#2086) — an equivalent integrity guarantee to the lock's, so it
    must not be re-gated on binaries.lock.json (whose SHAs may still be
    placeholders, #2095). Returns ``None`` when no verified install exists;
    raises :class:`IntegrityError` if the installed file no longer matches its
    recorded SHA.
    """
    from gaia.hub import installer

    sentinel = installer.read_sentinel(cache.name, cache.parent)
    if (
        sentinel is None
        or sentinel.artifact_kind != installer.ARTIFACT_KIND_BINARY
        or not sentinel.executable
        or not sentinel.artifact_sha256
    ):
        return None
    binary_path = cache / sentinel.executable
    actual = file_sha256(binary_path)
    if actual is None:
        return None
    if actual.lower() != sentinel.artifact_sha256.lower():
        raise IntegrityError(
            f"hub-installed agent binary at {binary_path} does not match the "
            f"SHA-256 its install sentinel recorded:\n"
            f"  expected {sentinel.artifact_sha256}\n  actual   {actual}\n"
            "The install is corrupt or was tampered with — reinstall the agent."
        )
    _ensure_executable(binary_path)
    logger.info(
        "sidecar fetch: using hub-installed verified binary %s (v%s)",
        binary_path,
        sentinel.version,
    )
    return FetchResult(
        binary_path,
        platform_key,
        actual,
        url="",
        cached=True,
        version=sentinel.version or None,
    )


INSTALL_RECORD_NAME = "gaia-agent.install.json"

#: ``flagship_agent`` values in ``~/.gaia/config.json``.
PYTHON_FLAGSHIP = "gaiapy"
NATIVE_FLAGSHIP = "gaiacpp"


def saved_flagship() -> str:
    """Resolve old launcher names even when reading a pre-upgrade file."""
    from gaia.config import GaiaConfig
    from gaia.harnesses import canonical_harness, default_harness

    return canonical_harness(GaiaConfig.load().flagship_agent or default_harness())


def chosen_flagship() -> str:
    """The program to start as the GAIA agent.

    Raises ``HarnessUnavailableError`` when the saved one can't run here, so it is
    never quietly replaced by another.
    """
    from gaia.harnesses import require_runnable

    return require_runnable(saved_flagship())


def _flagship_pin_path() -> Path:
    from gaia.daemon import paths

    return paths.host_dir() / "flagship_program.json"


def pinned_flagship() -> Optional[str]:
    """The program a terminal session moved the GAIA agent onto, while it still applies; else ``None``.

    The pin outlives a stop, a crash and a daemon restart, so the agent comes
    back on that program. It lapses once ``flagship_agent`` changes, and an
    explicit switch (:func:`pin_flagship`) replaces it.
    """
    path = _flagship_pin_path()
    try:
        pin = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise SidecarError(
            f"Cannot read which program the GAIA agent was moved onto ({path}): {e}. "
            "Delete that file; the agent then starts on the saved choice."
        ) from e
    program, over = (
        (pin.get("program"), pin.get("over")) if isinstance(pin, dict) else (None, None)
    )
    if program not in (PYTHON_FLAGSHIP, NATIVE_FLAGSHIP) or not isinstance(over, str):
        raise SidecarError(
            f"{path} does not name a GAIA agent program. Delete that file; the "
            "agent then starts on the saved choice."
        )
    from gaia.harnesses import canonical_harness

    return (
        canonical_harness(program)
        if canonical_harness(over) == saved_flagship()
        else None
    )


def pin_flagship(program: str) -> None:
    """Start the GAIA agent on *program* from now on, until ``flagship_agent`` changes."""
    from gaia.daemon import paths
    from gaia.harnesses import canonical_harness

    program = canonical_harness(program)
    saved = saved_flagship()
    if program == saved:
        _flagship_pin_path().unlink(missing_ok=True)
        return
    paths.ensure_host_dir()
    paths.atomic_write_json(_flagship_pin_path(), {"program": program, "over": saved})


def native_flagship_executable_name() -> str:
    return "gaiacpp.exe" if sys.platform == "win32" else "gaiacpp"


#: A build of your own to run as the agent; a file path.
NATIVE_FLAGSHIP_PATH_ENV = "GAIA_GAIACPP_PATH"
NATIVE_INSTALL_RECORD_NAME = "gaiacpp.install.json"


#: Where ``cmake --build build --target gaiacpp`` in ``cpp/`` leaves it: a
#: single-config generator in ``build/``, Visual Studio under the config's name.
_CHECKOUT_BUILD_DIRS = ("", "Release", "RelWithDebInfo", "MinSizeRel", "Debug")


def checkout_native_flagships() -> "list[Path]":
    """Where a gaiacpp built from this checkout's ``cpp/`` would be; empty unless GAIA runs from a checkout."""
    from gaia.version import checkout_root

    root = checkout_root()
    if root is None:
        return []
    build = root / "cpp" / "build"
    name = native_flagship_executable_name()
    return [build / sub / name if sub else build / name for sub in _CHECKOUT_BUILD_DIRS]


def _is_runnable(path: Path) -> bool:
    return path.is_file() and (sys.platform == "win32" or os.access(path, os.X_OK))


def own_build_problem() -> Optional[str]:
    """Why the build ``GAIA_GAIACPP_PATH`` names can't run; ``None`` when it can or is unset."""
    explicit = os.environ.get(NATIVE_FLAGSHIP_PATH_ENV, "").strip()
    if not explicit or _is_runnable(Path(explicit)):
        return None
    return (
        f"{NATIVE_FLAGSHIP_PATH_ENV} names {explicit}, which is not an executable "
        "file. Correct the path or build gaiacpp there, or unset "
        f"{NATIVE_FLAGSHIP_PATH_ENV} to use the gaiacpp GAIA installed."
    )


def native_flagship_candidates() -> "list[Path]":
    """Where ``gaiacpp`` is looked for, in order.

    Only the file ``GAIA_GAIACPP_PATH`` names when it is set. Otherwise a build
    from this checkout's ``cpp/`` when GAIA runs from source, GAIA's bin dir,
    then beside a packaged gaia and its PATH. A pip install's PATH is not
    trusted for it.
    """
    from gaia.frozen import is_frozen
    from gaia.home import gaia_home

    explicit = os.environ.get(NATIVE_FLAGSHIP_PATH_ENV, "").strip()
    if explicit:
        return [Path(explicit)]
    name = native_flagship_executable_name()
    # A source build's own gaiacpp matches its code; a downloaded one may not.
    candidates = checkout_native_flagships()
    candidates.append(gaia_home() / "bin" / name)
    if is_frozen():
        candidates.append(Path(sys.executable).parent / name)
        on_path = shutil.which("gaiacpp")
        if on_path:
            candidates.append(Path(on_path))
    return candidates


def native_flagship() -> Optional[Path]:
    """The installed ``gaiacpp``, else ``None``. Says nothing about whether it is verified."""
    for path in native_flagship_candidates():
        if _is_runnable(path):
            return path
    return None


def native_install_record(binary: Path) -> Optional[dict]:
    """The record the download or installer wrote beside *binary*, else ``None``."""
    record = binary.parent / NATIVE_INSTALL_RECORD_NAME
    # On Windows shutil.which can return gaiacpp.EXE from PATHEXT.
    # Use the platform's path comparison so this still enforces the record.
    if (
        binary != binary.parent / native_flagship_executable_name()
        or not record.is_file()
    ):
        return None
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as e:
        raise IntegrityError(
            f"the gaiacpp install record at {record} cannot be read: {e}. "
            "Download gaiacpp again in Settings."
        ) from e
    if not isinstance(data, dict) or not isinstance(data.get("sha256"), str):
        raise IntegrityError(
            f"the gaiacpp install record at {record} has no checksum. "
            "Download gaiacpp again in Settings."
        )
    if not isinstance(data.get("version"), str) or not data["version"].strip():
        raise IntegrityError(
            f"the gaiacpp install record at {record} has no version. "
            "Download gaiacpp again in Settings."
        )
    return data


def verified_native_flagship() -> Optional[Path]:
    """The ``gaiacpp`` to run, checked against its download record when it has one.

    Raises:
        IntegrityError: the file no longer matches what was downloaded, or
            ``GAIA_GAIACPP_PATH`` names something that can't run.
    """
    binary = native_flagship()
    if binary is None:
        problem = own_build_problem()
        if problem:
            raise IntegrityError(problem)
        return None
    record = native_install_record(binary)
    if record is not None:
        actual = file_sha256(binary)
        if actual != record["sha256"].lower():
            raise IntegrityError(
                f"{binary} does not match the gaiacpp that was downloaded:\n"
                f"  expected {record['sha256']}\n  actual   {actual}\n"
                "Refusing to run it. Download gaiacpp again in Settings."
            )
    return binary


def native_flagship_stamp(binary: Path) -> str:
    """The whole version ``gaiacpp --version`` prints, e.g. ``0.26.0-rc.3``."""
    import subprocess

    from gaia.utils.terminal import windows_hidden_popen_kwargs

    try:
        done = subprocess.run(
            [str(binary), "--version"],
            env=child_env(deny=_PROBE_DENY),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            **windows_hidden_popen_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PlatformError(
            f"could not run {binary} --version to read its version: {e}"
        ) from e
    match = re.match(r"^gaiacpp (\d+\.\d+\.\d+(?:-rc\.\d+)?)\s*$", done.stdout or "")
    if done.returncode != 0 or not match:
        raise PlatformError(
            f"{binary} --version did not print a version (exit {done.returncode}): "
            f"{(done.stdout or done.stderr or '').strip()[:200]!r}"
        )
    return match.group(1)


_HELP_FLAGS: dict = {}


def native_flagship_flags(binary: Path) -> frozenset:
    """Every ``--flag`` this gaiacpp's ``--help`` lists; read once per build."""
    import subprocess

    from gaia.utils.terminal import windows_hidden_popen_kwargs

    try:
        stat = binary.stat()
    except OSError as e:
        raise PlatformError(f"could not read {binary}: {e}") from e
    key = (str(binary), stat.st_mtime_ns, stat.st_size)
    if key not in _HELP_FLAGS:
        try:
            done = subprocess.run(
                [str(binary), "--help"],
                env=child_env(deny=_PROBE_DENY),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
                **windows_hidden_popen_kwargs(),
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise PlatformError(
                f"could not run {binary} --help to read its options: {e}"
            ) from e
        flags = frozenset(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", done.stdout or ""))
        if done.returncode != 0 or not flags:
            raise PlatformError(
                f"{binary} --help listed no options (exit {done.returncode}): "
                f"{(done.stdout or done.stderr or '').strip()[:200]!r}"
            )
        _HELP_FLAGS[key] = flags
    return _HELP_FLAGS[key]


def native_flagship_version(binary: Path) -> str:
    """Its ``major.minor.patch``, e.g. ``0.26.0`` for ``0.26.0-rc.3``."""
    return native_flagship_stamp(binary).split("-", 1)[0]


def flagship_executable_name() -> str:
    return "gaia-agent.exe" if sys.platform == "win32" else "gaia-agent"


def installer_placed_flagship() -> Optional[Path]:
    """The flagship an installer put outside the hub, else ``None``.

    install.sh / install.ps1 put it in GAIA's bin dir; the terminal packages
    ship it beside the frozen gaia (Windows setup) or on PATH (.deb, .rpm,
    .pkg). A pip install's PATH is not trusted for it. Says nothing about
    whether the copy is verified -- see :func:`installer_verified_binary`.
    """
    from gaia.frozen import is_frozen
    from gaia.home import gaia_home

    name = flagship_executable_name()
    candidates = [gaia_home() / "bin" / name]
    if is_frozen():
        candidates.append(Path(sys.executable).parent / name)
        on_path = shutil.which("gaia-agent")
        if on_path:
            candidates.append(Path(on_path))
    for path in candidates:
        if not path.is_file():
            continue
        if sys.platform != "win32" and not os.access(path, os.X_OK):
            continue
        return path
    return None


def _read_install_record(record: Path) -> "tuple[str, str]":
    """``(version, sha256)`` from an installer's record; raises when unusable."""
    reinstall = (
        "Re-run the GAIA installer, or install the agent with "
        f"`{install_command(FLAGSHIP_AGENT_ID)}`."
    )
    try:
        data = json.loads(record.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise IntegrityError(
            f"cannot read the GAIA agent's install record at {record}: {e}. "
            f"{reinstall}"
        ) from e
    version = data.get("version") if isinstance(data, dict) else None
    sha = data.get("sha256") if isinstance(data, dict) else None
    if (
        not isinstance(version, str)
        or not version
        or not isinstance(sha, str)
        or not _SHA256_RE.match(sha)
    ):
        raise IntegrityError(
            f"the GAIA agent's install record at {record} names no version and "
            f"SHA-256. {reinstall}"
        )
    return version, sha.lower()


def installer_verified_binary(
    agent_dir_name: str, platform_key: Optional[str] = None
) -> Optional[FetchResult]:
    """The installer-placed flagship, verified against its install record.

    The installers check the download against the published SHA-256, then
    record that digest and the version beside the binary
    (``gaia-agent.install.json``). Returns ``None`` when there is no copy or
    no record; raises :class:`IntegrityError` when the copy no longer matches
    its record. This checks only the optional compatibility launcher.
    Flagship chat and setup verify the native engine independently.
    """
    if agent_dir_name != FLAGSHIP_AGENT_ID:
        return None
    path = installer_placed_flagship()
    if path is None:
        return None
    record = path.parent / INSTALL_RECORD_NAME
    if not record.is_file():
        return None
    version, expected = _read_install_record(record)
    actual = file_sha256(path)
    if actual is None or actual != expected:
        raise IntegrityError(
            f"the GAIA agent at {path} does not match the SHA-256 its installer "
            f"recorded:\n  expected {expected}\n  actual   {actual}\n"
            "It was replaced or corrupted after install. Re-run the GAIA "
            "installer, or install the agent with "
            f"`{install_command(FLAGSHIP_AGENT_ID)}`."
        )
    logger.info(
        "sidecar fetch: using installer-placed verified binary %s (v%s)",
        path,
        version,
    )
    return FetchResult(
        path,
        platform_key or plat.current_platform_key(),
        actual,
        url="",
        cached=True,
        version=version,
    )


def hub_installed_binary(agent_dir_name: str) -> Optional[Path]:
    """The verified Hub-installed binary for *agent_dir_name*, or ``None``.

    Never downloads. Raises :class:`IntegrityError` when an install exists but
    no longer matches its sentinel.
    """
    installed = _hub_installed_binary(
        default_cache_dir(agent_dir_name), plat.current_platform_key()
    )
    return installed.binary_path if installed is not None else None


def _ensure_executable(path: Path) -> None:
    if os.name == "nt":
        return
    mode = path.stat().st_mode
    exec_mode = mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    if exec_mode != mode:
        path.chmod(exec_mode)


def fetch_binary(
    *,
    out_dir: Optional[Path] = None,
    base_url: Optional[str] = None,
    platform_key: Optional[str] = None,
    lock_path: Optional[Path] = None,
    force: bool = False,
    timeout: float = 120.0,
    session=None,
    agent_dir_name: str = "gaia",
) -> FetchResult:
    """Fetch + verify + cache a sidecar agent's binary for the current platform.

    A Hub-installed, sentinel-verified binary short-circuits BEFORE the lock is
    consulted (#2095) — unless ``force`` explicitly asks for a lock re-fetch.

    Raises:
        PlatformError: unsupported platform / incomplete or placeholder lock entry.
        IntegrityError: SHA-256 mismatch (tampered install or download).
        RuntimeError: download/network failure (HTTP status surfaced).
    """
    key = platform_key or plat.current_platform_key()
    cache = Path(out_dir) if out_dir is not None else default_cache_dir(agent_dir_name)

    if not force:
        installed = _hub_installed_binary(cache, key)
        if installed is not None:
            return installed
        installed = installer_verified_binary(agent_dir_name, key)
        if installed is not None:
            return installed

    lock = _load_lock_or_install_hint(lock_path, agent_dir_name)
    entry = plat.resolve_entry(lock, key)
    resolved_base = base_url or os.environ.get("ASSETS_BASE_URL") or lock.base_url
    if not resolved_base:
        raise PlatformError(
            "no download base URL: binaries.lock.json has no baseUrl, ASSETS_BASE_URL "
            "is unset, and none was passed. Set ASSETS_BASE_URL or pass base_url."
        )
    if plat.is_placeholder_sha(entry.sha256):
        raise PlatformError(
            f"the binary lock has a placeholder sha256 for '{key}' "
            f"({entry.sha256}); this lock publishes no verifiable binary for it. "
            "Fetch is blocked so an unverifiable binary can never be trusted. "
            f"{_install_remedy(agent_dir_name)}"
        )

    cache.mkdir(parents=True, exist_ok=True)
    binary_path = cache / entry.executable
    url = _join_url(resolved_base, entry.filename)

    if not force:
        existing = file_sha256(binary_path)
        if existing and existing.lower() == entry.sha256.lower():
            _ensure_executable(binary_path)
            logger.info("sidecar fetch: cache hit %s matches lock sha256", binary_path)
            return FetchResult(
                binary_path,
                key,
                existing,
                url,
                cached=True,
                version=lock.agent_version or None,
            )

    if session is None:
        import requests

        session = requests.Session()
    logger.info("sidecar fetch: downloading %s binary from %s", key, url)
    resp = session.get(
        url,
        timeout=timeout,
        headers={"accept": "application/octet-stream"},
        proxies=proxies_for(url),
    )
    if not getattr(resp, "ok", resp.status_code == 200):
        raise RuntimeError(
            f"download failed: HTTP {resp.status_code} {getattr(resp, 'reason', '')} "
            f"for {url}. Check ASSETS_BASE_URL and that the artifact is published "
            f"for {key}."
        )
    data = resp.content
    sha = verify_sha256(data, entry.sha256, f"{key} ({url})")

    # Write to a unique temp then rename so a crash mid-write never leaves a
    # half-written "verified" binary. Avoid tempfile.mkstemp: on Windows Python
    # <= 3.12 it retries a refused create up to 10,000 times (#5469).
    tmp = binary_path.with_suffix(binary_path.suffix + f".download.{uuid.uuid4().hex}")
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        _ensure_executable(tmp)
        _replace_file(tmp, binary_path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError as cleanup_error:
            logger.warning(
                "sidecar fetch: could not delete partial download %s: %s",
                tmp,
                cleanup_error,
            )
        raise
    logger.info("sidecar fetch: installed verified binary -> %s", binary_path)
    return FetchResult(
        binary_path,
        key,
        sha,
        url,
        cached=False,
        version=lock.agent_version or None,
    )
