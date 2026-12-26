# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""AgentSidecarManager — spawn / health / tree-kill a sidecar agent process,
spec-driven so the daemon can supervise more than one kind of sidecar.

Modes (``spec.mode_env_var``):
  user (default) — spawn the verified frozen binary: a Hub-installed one when
                   present (#2095), else lazy-fetched via binaries.lock.json.
  dev            — spawn ``uvicorn <spec.dev_module> --app-dir
                   <spec.dev_src_dir>/<spec.dev_app_dir>`` from source. Loaded
                   as a TOP-LEVEL module (NOT ``packaging.server:app``, which
                   would resolve to the PyPI ``packaging`` library — an
                   agent package's ``packaging/`` dir has no ``__init__.py``
                   by design).

Both serve the identical sidecar contract; the mode only swaps which process
answers. The manager binds an ephemeral per-instance port (NEVER the daemon's
reserved port) and tree-kills the whole process group on shutdown (a
PyInstaller one-file build spawns a uvicorn child that a plain kill would
orphan).

Threading note: ``start()`` (health-poll, lazy binary fetch) is **synchronous
and blocking**. Callers MUST invoke it off the event loop (``await
asyncio.to_thread(...)`` / ``run_in_executor``). Calling ``start()`` directly
from an async route would stall the caller for up to ``health_timeout``
seconds.

Layering: this module never imports ``gaia.ui``. Constructing a request proxy
against the running sidecar is UI-side work — the UI's daemon client owns it.
"""

from __future__ import annotations

import atexit
import os
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Tuple

from gaia.daemon.constants import (
    DAEMON_PID_ENV_VAR,
    DAEMON_SUPERVISION_ENABLED_VALUE,
    DAEMON_SUPERVISION_ENV_VAR,
    RESERVED_PORT,
)
from gaia.daemon.sidecars import fetch
from gaia.daemon.sidecars.errors import (
    KIND_HARNESS_UNAVAILABLE,
    HealthTimeoutError,
    IntegrityError,
    PlatformError,
    SidecarInhibitedError,
    SidecarNotRunningError,
    SidecarSpawnError,
    SidecarUnresponsiveError,
    VersionMismatchError,
)
from gaia.daemon.sidecars.spec import AgentSidecarSpec
from gaia.harnesses import HarnessUnavailableError, require_runnable
from gaia.logger import get_logger
from gaia.utils.process_tree import taskkill_exe
from gaia.utils.terminal import (
    background_popen_kwargs,
    windows_hidden_popen_kwargs,
)
from gaia.utils.win_acl import AclMessages, lock_down_to_current_user

logger = get_logger(__name__)

#: Names the ``gaia`` program gaiacpp starts its computer-use server with.
COMPUTER_USE_CLI_ENV = "GAIA_COMPUTER_USE_CLI"


def _own_gaia_cli() -> Optional[str]:
    """This install's ``gaia`` program, or None when it has no launcher of its own."""
    if getattr(sys, "frozen", False):
        return sys.executable
    name = "gaia.exe" if sys.platform == "win32" else "gaia"
    script = Path(sys.executable).with_name(name)
    return str(script) if script.is_file() else None


_HOST = "127.0.0.1"
_VALID_MODES = ("user", "dev")
# Keep only the most recent N per-port sidecar logs; ephemeral ports mean a new
# file per restart, which would otherwise accumulate without bound.
_MAX_SIDECAR_LOGS = 5
# Pre-relay readiness probe budget. /health touches nothing, so a healthy
# sidecar answers in milliseconds; this only has to be long enough to survive
# scheduling jitter, and short enough that a wedged sidecar is reported as such
# instead of stalling the caller behind the relay's own read timeout.
_READINESS_TIMEOUT = 2.0
# Shutdown-time survivor probe budget: short, because it runs on the stop path
# after a kill and only has to tell "port still served" from "port dead".
_PROBE_TIMEOUT = 1.5


def find_free_port(host: str = _HOST) -> int:
    """Bind to port 0 to get an OS-assigned free port. Never the daemon's reserved port."""
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((host, 0))
            port = s.getsockname()[1]
        if port != RESERVED_PORT:
            return port
    raise SidecarSpawnError("could not find a free ephemeral port for the sidecar")


def _version_tuple(version: str) -> tuple:
    """Parse a dotted version into a comparable int tuple; loud on garbage.

    SemVer build metadata is dropped: a release candidate's flagship installs
    as ``0.3.0+v0.25.0-rc3`` and has the precedence of ``0.3.0``.
    """
    parts = str(version).strip().lstrip("v").partition("+")[0].split(".")
    try:
        return tuple(int(p) for p in parts)
    except ValueError as e:
        raise SidecarSpawnError(
            f"cannot parse sidecar binary version '{version}' for secret-delivery "
            "negotiation. Expected a dotted numeric version (e.g. '0.6.0') — "
            "reinstall the agent if its install metadata is corrupt."
        ) from e


def _major(version: str) -> int:
    """Parse the MAJOR component of a dotted version ('1.3' -> 1)."""
    try:
        return int(str(version).split(".")[0])
    except (ValueError, IndexError) as e:
        raise VersionMismatchError(
            f"cannot parse a MAJOR version from '{version}'"
        ) from e


_SECRET_ACL_MESSAGES = AclMessages(
    missing_pywin32=(
        "cannot lock down {path} to the current user: pywin32 is not "
        "installed. There is no fallback — a launch secret without an "
        "owner-only ACL is readable by other local accounts on NTFS. "
        "Run `pip install pywin32` (it ships as a core amd-gaia "
        "dependency on Windows, so a plain `pip install --upgrade "
        "amd-gaia` also repairs this). See issue #2250."
    ),
    null_dacl=(
        "{path} has no DACL after lockdown (a null DACL grants "
        "everyone access on Windows) — refusing to spawn with an "
        "unprotected secret."
    ),
    foreign_sid=(
        "{path} DACL still grants access to a SID other than the "
        "current user after lockdown — refusing to spawn with a "
        "secret other local users could read."
    ),
    api_failure=(
        "could not lock down {path} to the current user via a Windows "
        "DACL: {error}. There is no fallback — fix the ACL/permissions on "
        "the temp directory and retry."
    ),
)


def _lock_down_windows_acl(path: Path) -> None:
    """Restrict *path*'s DACL to the current user only — the NTFS analog of
    ``chmod 0600`` (#2250: the POSIX mode bits below are a no-op on Windows).

    Raises :class:`SidecarSpawnError` on any failure; there is no fallback that
    leaves the secret readable by other local users.
    """
    lock_down_to_current_user(
        path, error_cls=SidecarSpawnError, messages=_SECRET_ACL_MESSAGES
    )


class AgentSidecarManager:
    def __init__(
        self,
        spec: AgentSidecarSpec,
        mode: Optional[str] = None,
        *,
        host: str = _HOST,
        lock_path: Optional[Path] = None,
        cache_dir: Optional[Path] = None,
        log_dir: Optional[Path] = None,
        health_timeout: Optional[float] = None,
        expected_api_version: Optional[str] = None,
    ):
        self.spec = spec
        self._mode_override = mode
        self.host = host
        self.lock_path = lock_path
        self.cache_dir = cache_dir
        self.log_dir = (
            Path(log_dir)
            if log_dir
            else fetch.default_cache_dir(spec.cache_dir_name) / "logs"
        )
        self.health_timeout = (
            health_timeout if health_timeout is not None else spec.health_timeout
        )
        self.expected_api_version = expected_api_version
        self._proc: Optional[subprocess.Popen] = None
        # Latch: set once our process group has been observed empty. A group
        # never comes back, so a later hit on that number is a recycled pgid.
        self._group_gone = False
        self._log_handle = None
        self._log_path: Optional[Path] = None
        self._atexit_registered = False
        # Serializes start()/shutdown() so a concurrent lazy "first use" from two
        # callers spawns exactly one sidecar, not two. Reentrant: start() calls
        # shutdown() on its own failure path.
        self._lock = threading.RLock()
        self.port: Optional[int] = None
        self.base_url: Optional[str] = None
        self.api_version: Optional[str] = None
        self.agent_version: Optional[str] = None
        self.started_at: Optional[float] = None
        # The argv the live process was spawned with — recorded so the daemon's
        # crash-reap ledger can later confirm a pid's identity before killing it.
        self.spawn_argv: Optional[list] = None
        # Lifecycle hooks (set by the registry). on_process_spawned fires the
        # moment Popen returns — before the health wait — so the crash-reap
        # ledger has an entry for the whole vulnerable window. on_process_reaped
        # fires only once the leader is confirmed exited.
        self.on_process_spawned: Optional[Callable] = None
        self.on_process_reaped: Optional[Callable] = None
        # The mode actually used at spawn time, captured once (NOT the live
        # `mode` property, which re-reads env on every access). A registry
        # comparing "is a re-ensure asking for a different mode than what's
        # already running" must compare against this, not a moving target.
        self.resolved_mode: Optional[str] = None
        # True while the spawned program has no dev/user variant (gaiacpp), so a
        # re-ensure's mode cannot conflict with it.
        self.mode_agnostic = False
        # The flagship program to start instead of the saved choice; set per ensure.
        self.requested_program: Optional[str] = None
        # The flagship program the running process is ("gaiapy"/"gaiacpp"); None for other agents.
        self.program: Optional[str] = None
        # Per-session caller-auth token handed to the sidecar on spawn (#1706).
        # Generated once per manager instance; the proxy replays it as a bearer
        # token on every request. Delivered via a 0600 file (#2149).
        self.auth_token: str = secrets.token_urlsafe(32)
        # Installed binary version captured by build_spawn_command (user mode) —
        # the pre-spawn key for secret-delivery negotiation (#2149).
        self.installed_binary_version: Optional[str] = None
        # "file" once the secret has been delivered at spawn.
        self.secret_delivery: Optional[str] = None
        self._secret_path: Optional[Path] = None
        # Delegated-custody wiring (#2153), set by the registry at mint before
        # start(). When both are present they are injected over the private env
        # channel so the sidecar's DelegatedCustodyProvider calls /host/v1 back
        # into the daemon; the secret is bound to this agent id at mint, so the
        # daemon resolves the caller's identity from it (never from the request).
        self.custody_url: Optional[str] = None
        self.custody_secret: Optional[str] = None
        # Mints the /host/v1/keychain credential, delivered as a file the sidecar
        # deletes. Per spawn: a reap revokes it, and this manager may start again.
        self.mint_keychain_secret: Optional[Callable[[], str]] = None
        self._keychain_secret_path: Optional[Path] = None
        # LEMONADE_BASE_URL and GAIA_LEMONADE_EMBEDDED as the sidecar got them.
        self._spawned_lemonade: Tuple[Optional[str], Optional[str]] = (None, None)
        # The user's own Lemonade whose saved key gaiacpp was handed, if any.
        self._handed_external_key_for: Optional[str] = None

    @property
    def mode(self) -> str:
        m = self._mode_override or os.environ.get(self.spec.mode_env_var) or "user"
        if m not in _VALID_MODES:
            raise SidecarSpawnError(
                f"{self.spec.mode_env_var}='{m}' is invalid; expected one of "
                f"{_VALID_MODES}. There is no fallback — set it explicitly."
            )
        return m

    @property
    def uses_ignored_lemonade(self) -> bool:
        """It was spawned with a ``LEMONADE_BASE_URL`` GAIA now ignores, or
        handed the key of a server that is no longer the one GAIA uses."""
        from gaia.llm.lemonade_choice import (
            LemonadeChoiceError,
            external_lemonade_url,
            is_ignored_env_value,
        )

        if is_ignored_env_value(*self._spawned_lemonade):
            return True
        if self._handed_external_key_for is None:
            return False
        try:
            return external_lemonade_url() != self._handed_external_key_for
        except LemonadeChoiceError:
            return True

    @property
    def is_running(self) -> bool:
        if self._proc is None:
            return False
        # A dead PyInstaller bootloader can leave its server child on the port.
        return self._proc.poll() is None or self._tree_survives(self._proc.pid)

    @property
    def exited_unexpectedly(self) -> bool:
        """Its process is gone though :meth:`shutdown` never ran: it crashed."""
        return self._proc is not None and not self.is_running

    @staticmethod
    def _group_alive(pgid: int) -> bool:
        """POSIX: True while any process remains in group *pgid*.

        ``start_new_session`` makes the leader's pid the group id, and the
        group outlives its leader. Windows has no surviving group to probe.
        """
        if os.name == "nt":
            return False
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def _group_survives(self, pgid: int) -> bool:
        """``_group_alive`` behind a monotonic latch.

        Once the leader is reaped the OS may hand its number to an unrelated
        process, so an unlatched probe would resurrect a dead sidecar and aim
        our SIGKILL at a stranger.
        """
        if self._group_gone:
            return False
        if self._group_alive(pgid):
            return True
        self._group_gone = True
        return False

    def _port_survivor(self) -> bool:
        """True only when our port answers /health as OUR service.

        Windows keeps no process group to probe, so after the bootloader exits
        the port is the only evidence its server child is still running.
        Positive identification is required: anything that is not a 200 naming
        our ``service_id`` means no survivor was confirmed, never "assume gone
        and hope" — the caller treats an unconfirmed survivor as a clean stop,
        so this must not report one it cannot prove.
        """
        if self.port is None or self.base_url is None:
            return False
        import requests

        try:
            r = self._http_get(f"{self.base_url}/health", timeout=_PROBE_TIMEOUT)
        except requests.exceptions.RequestException:
            return False
        if r is None or getattr(r, "status_code", None) != 200:
            return False
        try:
            body = r.json()
        except ValueError:
            return False
        return isinstance(body, dict) and body.get("service") == self.spec.service_id

    def _tree_survives(self, pid: int) -> bool:
        """True while anything our spawn started is still alive."""
        if os.name == "nt":
            return self._port_survivor()
        return self._group_survives(pid)

    @property
    def pid(self) -> Optional[int]:
        return self._proc.pid if self._proc is not None else None

    def __enter__(self) -> "AgentSidecarManager":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.shutdown()

    def _native_flagship_command(self, port: int):
        """The command for ``gaiacpp``, the agent the user chose in Settings."""
        try:
            binary = fetch.verified_native_flagship()
        except IntegrityError as e:
            raise SidecarSpawnError(
                f"Cannot start the GAIA agent: {e} Or switch back to the Python "
                f"agent in Settings › Models. Sidecar logs: {self.log_dir}."
            ) from e
        if binary is None:
            looked = ", ".join(str(p) for p in fetch.native_flagship_candidates())
            raise SidecarSpawnError(
                "Cannot start the GAIA agent: it is gaiacpp, which is not "
                f"installed on this PC (looked in: {looked}). Download it in "
                "Settings › Models or run `gaia init`, or switch to the "
                f"Python agent there. Sidecar logs: {self.log_dir}."
            )
        try:
            self.installed_binary_version = fetch.native_flagship_version(binary)
        except PlatformError as e:
            raise SidecarSpawnError(
                f"Cannot start the GAIA agent: {e}. Switch back to the Python "
                f"agent in Settings › Models. Sidecar logs: {self.log_dir}."
            ) from e
        # A binary of its own: the dev-mode source launch does not apply to it.
        self.resolved_mode = "user"
        self.mode_agnostic = True
        from gaia.agents.base.model_features import tier_override

        argv = [str(binary), "--host", self.host, "--port", str(port)]
        try:
            tier, locked = tier_override()
        except ValueError as e:
            raise SidecarSpawnError(
                f"Cannot start the GAIA agent: {e} Sidecar logs: {self.log_dir}."
            ) from e
        # Forward the saved developer setting; when GAIA_FEATURE_TIER is set
        # (locked), gaiacpp reads the env var directly so it keeps precedence.
        if tier and not locked:
            argv.extend(["--feature-tier", tier])
        from gaia import harness_modes
        from gaia.config import GaiaConfigError

        try:
            setup = harness_modes.current()
            flags, left_on = harness_modes.gaiacpp_flags(setup), ()
            if flags:
                flags, left_on = harness_modes.gaiacpp_flags_it_takes(
                    setup, fetch.native_flagship_flags(binary)
                )
            switches = harness_modes.current_switches()
            switch_flags, left_off = (), ()
            if any(switches.values()):
                switch_flags, left_off = harness_modes.gaiacpp_switch_flags(
                    switches, fetch.native_flagship_flags(binary)
                )
        except (GaiaConfigError, ValueError, PlatformError) as e:
            raise SidecarSpawnError(
                f"Cannot start the GAIA agent: {e} Sidecar logs: {self.log_dir}."
            ) from e
        argv.extend(flags)
        argv.extend(switch_flags)
        if left_off:
            logger.warning(
                "This gaiacpp (%s) is older than GAIA and cannot turn on: %s. "
                "Those stay off in the agent until it is updated (run `gaia init`).",
                self.installed_binary_version,
                ", ".join(left_off),
            )
        if left_on:
            logger.warning(
                "This gaiacpp (%s) is older than GAIA and cannot turn off: %s. "
                "Those stay on in the agent until it is updated (run `gaia init`).",
                self.installed_binary_version,
                ", ".join(left_on),
            )
        env = self._external_lemonade_key_env()
        # Interactive app access starts on demand, even without a saved switch.
        # Give gaiacpp the launcher from this install, independent of PATH.
        own = _own_gaia_cli()
        if own and not os.environ.get(COMPUTER_USE_CLI_ENV):
            env[COMPUTER_USE_CLI_ENV] = own
        return argv, ({"env": env} if env else {})

    def _external_lemonade_key_env(self) -> dict:
        """The saved key of the user's own Lemonade, for gaiacpp to send it.

        gaiacpp can't read GAIA's credential store, and sends
        ``LEMONADE_API_KEY`` only to a loopback server or the one
        ``LEMONADE_BASE_URL`` names, so the address goes with the key.
        """
        from gaia.llm.lemonade_choice import (
            LemonadeChoiceError,
            external_api_key,
            external_lemonade_url,
            external_mode_active,
        )

        self._handed_external_key_for = None
        own_export = os.environ.get("GAIA_LEMONADE_EMBEDDED", "").strip() == "1"
        if os.environ.get("LEMONADE_API_KEY", "").strip() and not own_export:
            return {}  # the user's own key wins, as in resolve_lemonade_api_key
        try:
            if not external_mode_active():
                return {}
            url = external_lemonade_url()
            key = external_api_key(url)
        except LemonadeChoiceError as e:
            raise SidecarSpawnError(
                f"Cannot start the GAIA agent: {e} Sidecar logs: {self.log_dir}."
            ) from e
        if not key:
            return {}
        self._handed_external_key_for = url
        return {
            "LEMONADE_BASE_URL": url,
            "LEMONADE_API_KEY": key,
            "GAIA_LEMONADE_EMBEDDED": "",
        }

    def build_spawn_command(self, *, port: int):
        if port == RESERVED_PORT:
            raise ValueError(f"port {RESERVED_PORT} is reserved and must never be used")
        if self.spec.agent_id == fetch.FLAGSHIP_AGENT_ID:
            try:
                harness = (
                    require_runnable(self.requested_program)
                    if self.requested_program
                    else fetch.chosen_flagship()
                )
            except HarnessUnavailableError as e:
                raise SidecarSpawnError(
                    f"Cannot start the GAIA agent: {e} Sidecar logs: {self.log_dir}.",
                    kind=KIND_HARNESS_UNAVAILABLE,
                ) from e
            self.program = harness
            if harness == fetch.NATIVE_FLAGSHIP:
                return self._native_flagship_command(port)
            if harness != fetch.PYTHON_FLAGSHIP:
                # Never let the Python agent answer for a harness with no launcher here.
                raise SidecarSpawnError(
                    f"Cannot start the GAIA agent: this version of GAIA has no way to "
                    f"start {harness} yet. Choose another agent program in Settings › "
                    f"Models. Sidecar logs: {self.log_dir}.",
                    kind=KIND_HARNESS_UNAVAILABLE,
                )
        if self.mode == "user":
            try:
                result = fetch.fetch_binary(
                    out_dir=self.cache_dir,
                    lock_path=self.lock_path,
                    agent_dir_name=self.spec.cache_dir_name,
                )
            except Exception as e:  # re-raise with the user-mode remedy
                docs = f" Docs: {self.spec.docs_url}." if self.spec.docs_url else ""
                unrecorded = ""
                placed = (
                    fetch.installer_placed_flagship()
                    if self.spec.agent_id == fetch.FLAGSHIP_AGENT_ID
                    and not isinstance(e, IntegrityError)
                    else None
                )
                if placed is not None:
                    unrecorded = (
                        f"The copy at {placed} has no install record to "
                        "verify it against, so it is not started.\n"
                    )
                command = fetch.install_command(self.spec.agent_id)
                from_source = (
                    f"from a GAIA source checkout, set {self.spec.mode_env_var}=dev "
                    "to run the agent from source.\n"
                )
                fix = (
                    "Fix it one of these ways:\n"
                    f"  * Install '{self.spec.agent_id}' — run `{command}` (or "
                    "click Install in the Agent UI). It downloads and verifies the "
                    "binary and records the install this resolver reads.\n"
                    f"  * Or, {from_source}"
                    if command
                    else f"GAIA publishes no '{self.spec.agent_id}' download, so "
                    f"{from_source}"
                )
                raise SidecarSpawnError(
                    f"Cannot start the {self.spec.display_name} agent: no verified "
                    f"sidecar binary is available in user mode. {e}\n"
                    f"{unrecorded}"
                    f"{fix}"
                    f"Sidecar logs: {self.log_dir}.{docs}"
                ) from e
            self.installed_binary_version = result.version
            argv = [str(result.binary_path), "--host", self.host, "--port", str(port)]
            return argv, {}
        # dev mode — load packaging/server.py as the top-level module `server`.
        self.installed_binary_version = None
        if self.spec.dev_src_dir is None:
            raise SidecarSpawnError(
                f"dev mode needs a source dir but {self.spec.agent_id}'s spec has "
                "none configured."
            )
        app_dir = self.spec.dev_src_dir / self.spec.dev_app_dir
        if not app_dir.is_dir():
            raise SidecarSpawnError(
                f"dev mode needs the {self.spec.agent_id} source at {app_dir} but "
                "it is missing. Run from a source checkout, or install it: "
                f"`uv pip install -e hub/agents/{self.spec.agent_id}/python`."
            )
        # No ``--reload``: it makes uvicorn run its own multiprocessing-spawn
        # reload supervisor on top of a sidecar the daemon already supervises,
        # and that spawn child's app re-import is what fails on macOS with
        # "Empty module name" (#2441). Without it uvicorn imports the app in the
        # same process that ``--app-dir`` prepends to ``sys.path`` — robust
        # cross-OS, and the daemon supervises the real ASGI process directly.
        argv = [
            sys.executable,
            "-m",
            "uvicorn",
            self.spec.dev_module,
            "--app-dir",
            str(app_dir),
            "--host",
            self.host,
            "--port",
            str(port),
        ]
        return argv, {"cwd": str(self.spec.dev_src_dir)}

    def _http_get(self, url: str, timeout: float):
        """Single seam for the readiness/version probes (monkeypatched in tests)."""
        import requests

        return requests.get(url, timeout=timeout)

    def check_responsive(self, timeout: float = _READINESS_TIMEOUT) -> None:
        """Raise unless the sidecar answers ``/health`` right now.

        ``is_running`` only proves the PROCESS exists. A sidecar whose event
        loop is blocked keeps that process alive forever while serving nothing,
        so the startup health check — which runs once and is never re-checked —
        goes on reporting it healthy. This is the re-check, and it is
        deliberately a single bounded probe: no retry loop, because a retry
        would convert a hard failure into a longer hang and hide it.

        Raises :class:`SidecarUnresponsiveError` (alive but not serving) or
        :class:`SidecarNotRunningError` (process gone).
        """
        import requests

        if not self.is_running:
            raise SidecarNotRunningError(
                f"{self.spec.agent_id} sidecar process is not running. Start it "
                f"with `gaia daemon start-agent {self.spec.agent_id}`."
            )
        url = f"{self.base_url}/health"
        try:
            r = self._http_get(url, timeout=timeout)
        except requests.exceptions.RequestException as e:
            raise SidecarUnresponsiveError(
                f"{self.spec.agent_id} sidecar (pid {self.pid}) is alive but did "
                f"not answer {url} within {timeout}s ({type(e).__name__}: {e}). "
                "It passed its startup health check, so it has stopped serving "
                "since — typically a blocked event loop or a hung dependency. "
                f"Restart it with `gaia daemon start-agent {self.spec.agent_id}` "
                f"and check the sidecar log at {self._log_path or self.log_dir}."
            ) from e
        if r.status_code != 200:
            raise SidecarUnresponsiveError(
                f"{self.spec.agent_id} sidecar (pid {self.pid}) answered {url} "
                f"with HTTP {r.status_code}, not 200. Restart it with "
                f"`gaia daemon start-agent {self.spec.agent_id}` and check the "
                f"sidecar log at {self._log_path or self.log_dir}."
            )

    def active_runs(self, timeout: float = _READINESS_TIMEOUT) -> Optional[int]:
        """Turns the sidecar is running or holding for an answer; ``None`` when it doesn't say.

        Read from ``/health``, so it counts every caller's turns, the Agent
        UI's direct ones too. Raises as :meth:`check_responsive` does.
        """
        self.check_responsive(timeout)
        r = self._http_get(f"{self.base_url}/health", timeout=timeout)
        try:
            count = r.json().get("active_runs")
        except ValueError:
            return None
        return count if isinstance(count, int) else None

    def _open_log(self, port: int):
        # Redirect the sidecar's stdout+stderr to a per-port file. A plain PIPE
        # that is never drained deadlocks the child once the OS buffer (~64KB)
        # fills — uvicorn logs an access line per request, so that WOULD happen
        # under normal use. A file has no such ceiling and stays debuggable.
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._prune_old_logs()
        self._log_path = self.log_dir / f"sidecar-{port}.log"
        self._log_handle = open(self._log_path, "wb")
        return self._log_handle

    def _prune_old_logs(self) -> None:
        # Keep the newest _MAX_SIDECAR_LOGS-1 so this run's new file lands within
        # the cap. Best-effort: a failed unlink never blocks a start.
        try:
            existing = sorted(
                self.log_dir.glob("sidecar-*.log"),
                key=lambda p: p.stat().st_mtime,
            )
        except OSError:
            return
        for stale in existing[: -(_MAX_SIDECAR_LOGS - 1) or None]:
            try:
                stale.unlink()
            except OSError:
                pass

    def _read_log_tail(self, limit: int = 2000) -> str:
        if not self._log_path:
            return ""
        try:
            data = self._log_path.read_bytes()
        except OSError:
            return ""
        return data[-limit:].decode("utf-8", "replace")

    def _spawn_process(self, argv, popen_kwargs, port: int) -> None:
        # Own process group for tree-kill; on Windows also a hidden console.
        group_kwargs = background_popen_kwargs()
        # Hand the sidecar its per-session caller-auth token (#1706). Merge over
        # the inherited env / any cwd already in popen_kwargs — never clobber
        # them. The secret-file check runs pre-spawn (#2149), before the log
        # opens so a refusal leaks nothing.
        # Not child_env(): a sidecar is GAIA itself and must receive its credentials.
        from gaia.env import expose_shipped_gaia, unfreeze_loader_paths
        from gaia.llm.lemonade_choice import child_lemonade_env

        # A frozen sidecar is another bundle: it must not record ours as the
        # user's library path and hand it to the commands it runs. Its skills
        # run `gaia`, which the desktop app ships beside us, not on PATH.
        spawn_env = child_lemonade_env(
            expose_shipped_gaia(
                unfreeze_loader_paths(
                    {**os.environ, **(popen_kwargs.pop("env", None) or {})}
                )
            )
        )
        self._spawned_lemonade = (
            spawn_env.get("LEMONADE_BASE_URL"),
            spawn_env.get("GAIA_LEMONADE_EMBEDDED"),
        )
        self._apply_secret_delivery(spawn_env)
        # OAuth forward-out (#2154): when the spec declares a forwarded-mode
        # channel, boot the sidecar reading DAEMON-forwarded access tokens
        # instead of the machine keyring/grants store. The daemon forwards the
        # first token once the sidecar is healthy (registry on_started hook); the
        # sidecar's credential resolver raises loudly until then rather than
        # silently reading a long-lived refresh token it must never hold.
        if self.spec.forwarded_mode_env_var:
            spawn_env[self.spec.forwarded_mode_env_var] = "1"
        # Delegated-custody channel (#2153): inject both together or neither —
        # a URL without its secret is an un-authenticable custody wire the
        # sidecar's selector rejects loudly. This is the reverse-contract
        # credential (sidecar → daemon), distinct from the caller-auth token
        # #2149 delivers; it rides the private env channel.
        if self.custody_url and self.custody_secret:
            from gaia.daemon.custody.constants import (
                CUSTODY_SECRET_ENV_VAR,
                CUSTODY_URL_ENV_VAR,
            )

            spawn_env[CUSTODY_URL_ENV_VAR] = self.custody_url
            spawn_env[CUSTODY_SECRET_ENV_VAR] = self.custody_secret
        from gaia.daemon.custody.constants import KEYCHAIN_SECRET_FILE_ENV_VAR

        spawn_env.pop(KEYCHAIN_SECRET_FILE_ENV_VAR, None)
        if (
            self.custody_url
            and self.mint_keychain_secret
            and self._binary_reads_keychain_file()
        ):
            self._cleanup_keychain_secret_file()
            self._keychain_secret_path = self._create_secret_file(
                self.mint_keychain_secret()
            )
            spawn_env[KEYCHAIN_SECRET_FILE_ENV_VAR] = str(self._keychain_secret_path)
        # Supervision handshake (V2-15, #2156): tell the sidecar the daemon owns
        # the clock so it gates its own embedded schedulers off — the daemon
        # drives them from the single reconciled clock. A sidecar spawned any
        # other way never sees this and keeps its embedded clocks (standalone
        # parity). Must land BEFORE the idle reaper flips on, or a reaped sidecar
        # drops a clock the daemon isn't yet driving.
        spawn_env[DAEMON_SUPERVISION_ENV_VAR] = DAEMON_SUPERVISION_ENABLED_VALUE
        spawn_env[DAEMON_PID_ENV_VAR] = str(os.getpid())
        log_handle = self._open_log(port)
        try:
            self._proc = subprocess.Popen(
                argv,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                env=spawn_env,
                **group_kwargs,
                **popen_kwargs,
            )
        except OSError as e:
            self._close_log()
            self._cleanup_secret_file()
            raise SidecarSpawnError(
                f"failed to launch the {self.spec.agent_id} sidecar ({argv[0]}): {e}"
            ) from e
        self._group_gone = False
        self.spawn_argv = list(argv)
        self.started_at = time.time()
        if self.on_process_spawned is not None:
            self.on_process_spawned(self._proc.pid, port, list(argv))
        # Reap the sidecar if the owner exits without calling shutdown() — a
        # detached child otherwise survives a crash/Ctrl-C and holds its port +
        # a loaded LLM. atexit covers normal exit + uncaught exceptions.
        if not self._atexit_registered:
            atexit.register(self.shutdown)
            self._atexit_registered = True

    def _binary_reads_keychain_file(self) -> bool:
        minimum = self.spec.keychain_file_min_version
        # Dev mode runs ``uvicorn server:app``, which never reaches entry.main()
        # to read and delete the file. Its interpreter doesn't change on update.
        if (self.resolved_mode or self.mode) == "dev":
            return False
        version = self.installed_binary_version
        return bool(
            minimum and version and _version_tuple(version) >= _version_tuple(minimum)
        )

    def _resolve_secret_delivery(self) -> str:
        """Check BEFORE spawn that the sidecar reads its secret from a file.

        Returns why it does. Keyed off what the parent already knows — the
        resolved mode and the installed binary's version from the install
        manifest / lock. NOT the runtime /version probe: that answers only
        after spawn, which is too late (#2149).
        """
        spec = self.spec
        if not spec.token_file_env_var or not spec.secret_file_min_version:
            raise SidecarSpawnError(
                f"the {spec.agent_id} sidecar spec declares no secret-file "
                "contract (token_file_env_var / secret_file_min_version), so "
                "its launch secret has no safe way in. Add both to its entry "
                "in gaia.daemon.sidecars.spec.builtin_specs()."
            )
        mode = self.resolved_mode or self.mode
        if mode == "dev":
            return "dev mode runs from source, which reads the secret file"
        version = self.installed_binary_version
        if not version:
            raise SidecarSpawnError(
                f"cannot negotiate secret delivery for the {spec.agent_id} "
                "sidecar: the installed binary's version is unknown (no version "
                "in the hub install sentinel or binaries.lock.json). Refusing to "
                "guess whether the binary reads the secret file — reinstall the agent "
                "so its install metadata records a version."
            )
        if _version_tuple(version) < _version_tuple(spec.secret_file_min_version):
            raise SidecarSpawnError(
                f"the installed {spec.agent_id} sidecar binary {version} predates "
                f"secret-file delivery (needs {spec.secret_file_min_version} or "
                "later). Update GAIA, or reinstall the agent, to get a current "
                "binary."
            )
        return f"installed binary {version} >= {spec.secret_file_min_version}"

    def _apply_secret_delivery(self, spawn_env: dict) -> None:
        """Hand the launch secret to the child through an owner-only file.

        The same secret doubles as the sidecar's model-slot broker credential
        (#2151 / V2-11): the sidecar presents ``self.auth_token`` to the host
        broker, and the registry authenticates it against this manager's token.
        It reuses the very same 0600 file, so file delivery (#2149) is never
        undermined by a bare-env copy.
        """
        from gaia.daemon.constants import (
            BROKER_TOKEN_ENV_VAR,
            BROKER_TOKEN_FILE_ENV_VAR,
        )

        reason = self._resolve_secret_delivery()
        self.secret_delivery = "file"
        secret_path = self._write_secret_file()
        spawn_env[self.spec.token_file_env_var] = str(secret_path)
        spawn_env[BROKER_TOKEN_FILE_ENV_VAR] = str(secret_path)
        # Never let a stale inherited token env var ride into the child.
        spawn_env.pop(self.spec.token_env_var, None)
        spawn_env.pop(BROKER_TOKEN_ENV_VAR, None)
        logger.info(
            "%s sidecar: delivering launch secret via 0600 file %s (%s)",
            self.spec.agent_id,
            secret_path,
            reason,
        )

    def _write_secret_file(self) -> Path:
        self._secret_path = self._create_secret_file(self.auth_token)
        return self._secret_path

    def _create_secret_file(self, secret: str) -> Path:
        """Create an owner-only secret file; loud error, no env fallback.

        A fresh ``mkdtemp`` dir (0700) + ``O_CREAT|O_EXCL`` at 0600 means the
        secret never exists on disk with looser permissions, even mid-write.
        On Windows the 0700/0600 mode bits are inert on NTFS, so the dir and
        file each get an explicit owner-only DACL instead (#2250).
        """
        secret_dir: Optional[Path] = None
        try:
            secret_dir = Path(
                tempfile.mkdtemp(prefix=f"gaia-{self.spec.agent_id}-secret-")
            )
            if os.name == "nt":
                # mkdtemp's 0700 mode is a no-op on NTFS too — lock the dir
                # down before anything is written into it.
                _lock_down_windows_acl(secret_dir)
            path = secret_dir / "launch-secret"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(fd, secret.encode("utf-8"))
            finally:
                os.close(fd)
            if os.name != "nt":
                mode = stat.S_IMODE(os.stat(path).st_mode)
                if mode != 0o600:
                    raise SidecarSpawnError(
                        f"launch-secret file {path} came out mode {oct(mode)}, "
                        "not 0600 — refusing to spawn with a secret other local "
                        "users could read. The temp filesystem is ignoring POSIX "
                        "permissions; point TMPDIR at one that honors them."
                    )
            else:
                _lock_down_windows_acl(path)
        except OSError as e:
            self._remove_secret_dir(secret_dir)
            raise SidecarSpawnError(
                f"could not create the {self.spec.agent_id} sidecar's 0600 "
                f"launch-secret file: {e}. There is no env fallback — fix the "
                "temp directory (TMPDIR) permissions/space and retry."
            ) from e
        except SidecarSpawnError:
            self._remove_secret_dir(secret_dir)
            raise
        return path

    @staticmethod
    def _remove_secret_dir(secret_dir: Optional[Path]) -> None:
        if secret_dir is None:
            return
        try:
            (secret_dir / "launch-secret").unlink(missing_ok=True)
            secret_dir.rmdir()
        except OSError:
            pass

    def _cleanup_secret_file(self) -> None:
        path = self._secret_path
        self._secret_path = None
        self._remove_secret_file(path)
        self._cleanup_keychain_secret_file()

    def _cleanup_keychain_secret_file(self) -> None:
        path = self._keychain_secret_path
        self._keychain_secret_path = None
        self._remove_secret_file(path)

    def _remove_secret_file(self, path: Optional[Path]) -> None:
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
            path.parent.rmdir()
        except OSError as e:
            logger.warning(
                "%s sidecar: could not remove launch-secret file %s: %s",
                self.spec.agent_id,
                path,
                e,
            )

    def start(self, max_attempts: int = 3) -> str:
        """Spawn + health-check + version-handshake the sidecar; return base_url.

        Retries only the FAST early-exit failure (e.g. the sidecar lost the
        ephemeral-port race and uvicorn failed to bind), picking a fresh port
        each time. A genuine hang (``HealthTimeoutError``) is NOT retried — that
        would just multiply the wait — and surfaces loudly on the first attempt.
        """
        try:
            with self._lock:
                return self._start_locked(max_attempts)
        except SidecarInhibitedError:
            raise
        except (SidecarSpawnError, HealthTimeoutError) as e:
            from gaia.llm.failure_record import record_note

            note = record_note(self._record_start_failure(e))
            if note:
                # In place: a per-raise ``kind`` lives on the instance.
                e.args = (f"{e}\n{note}",)
            raise

    def _record_start_failure(self, exc: BaseException) -> Optional[str]:
        """Save a local fault record for a sidecar that never came up."""
        from gaia.llm.failure_record import record_local_failure

        record_id = record_local_failure(
            exc,
            where="sidecar_start",
            kind="sidecar_start",
            agent=self.spec.agent_id,
            extra={"mode": self.resolved_mode, "sidecar_url": self.base_url},
        )
        if record_id:
            logger.error(
                "%s sidecar failed to start; problem report saved as %s",
                self.spec.agent_id,
                record_id,
            )
        return record_id

    def _start_locked(self, max_attempts: int) -> str:
        if self.is_running:
            return self.base_url
        # Captured once per spawn attempt sequence — NOT re-read from the live
        # (env-driven) `mode` property afterward.
        self.resolved_mode = self.mode
        self.mode_agnostic = False
        last_exit_err: Optional[SidecarSpawnError] = None
        for attempt in range(1, max_attempts + 1):
            self.port = find_free_port(self.host)
            argv, popen_kwargs = self.build_spawn_command(port=self.port)
            logger.info(
                "%s sidecar: spawning (%s mode, attempt %d/%d) %s",
                self.spec.agent_id,
                self.resolved_mode,
                attempt,
                max_attempts,
                " ".join(argv),
            )
            self._spawn_process(argv, popen_kwargs, self.port)
            self.base_url = f"http://{self.host}:{self.port}"
            try:
                self._wait_for_health()
                break
            except SidecarSpawnError as e:
                # Early exit — could be a port race; reap and retry on a new port.
                self.shutdown()
                last_exit_err = e
                logger.warning(
                    "%s sidecar attempt %d/%d exited early; retrying: %s",
                    self.spec.agent_id,
                    attempt,
                    max_attempts,
                    e,
                )
                continue
            except Exception:
                self.shutdown()
                raise
        else:
            raise SidecarSpawnError(
                f"{self.spec.agent_id} sidecar failed to start after "
                f"{max_attempts} attempts. Last failure: {last_exit_err}"
            )
        try:
            self._check_version()
        except Exception:
            self.shutdown()
            raise
        return self.base_url

    def _wait_for_health(self, interval: float = 0.25) -> None:
        import requests

        deadline = time.monotonic() + self.health_timeout
        url = f"{self.base_url}/health"
        last_err = ""
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise SidecarSpawnError(
                    f"{self.spec.agent_id} sidecar exited early (code "
                    f"{self._proc.returncode}) before becoming healthy. Last log "
                    f"output:\n{self._read_log_tail()}"
                )
            try:
                r = self._http_get(url, timeout=interval * 4)
                body = r.json() if r.status_code == 200 else {}
                # Require the service identity, not just status==ok: a foreign
                # process that happened to grab this ephemeral port must not be
                # mistaken for our sidecar.
                if (
                    r.status_code == 200
                    and body.get("status") == "ok"
                    and body.get("service") == self.spec.service_id
                ):
                    logger.info(
                        "%s sidecar healthy at %s", self.spec.agent_id, self.base_url
                    )
                    return
                if r.status_code == 200 and body.get("service") not in (
                    None,
                    self.spec.service_id,
                ):
                    last_err = (
                        f"a different service ('{body.get('service')}') is serving "
                        f"{self.base_url} — not the {self.spec.agent_id} sidecar"
                    )
                else:
                    last_err = f"status={r.status_code} body={r.text[:200]}"
            except requests.exceptions.RequestException as e:
                last_err = f"{type(e).__name__}: {e}"
            time.sleep(interval)
        raise HealthTimeoutError(
            f"{self.spec.agent_id} sidecar at {self.base_url} did not become "
            f"healthy within {self.health_timeout}s. Last probe error: {last_err}. "
            "Check the process launched and the port is free. Sidecar log:\n"
            f"{self._read_log_tail()}"
        )

    def _check_version(self) -> None:
        """Capture the sidecar's contract version; gate on a MAJOR mismatch.

        Always records ``api_version``/``agent_version`` for diagnostics. When an
        ``expected_api_version`` was provided, a differing MAJOR is a breaking
        contract change and fails loudly (no silent mismatch).
        """
        try:
            r = self._http_get(f"{self.base_url}/version", timeout=5.0)
            info = r.json()
        except Exception as e:  # noqa: BLE001 - surface as a loud spawn failure
            raise SidecarSpawnError(
                f"{self.spec.agent_id} sidecar did not answer /version at "
                f"{self.base_url}: {e}"
            ) from e
        self.api_version = info.get("apiVersion")
        self.agent_version = info.get("agentVersion")
        logger.info(
            "%s sidecar contract: apiVersion=%s agentVersion=%s",
            self.spec.agent_id,
            self.api_version,
            self.agent_version,
        )
        if self.expected_api_version:
            if not self.api_version:
                raise VersionMismatchError(
                    f"{self.spec.agent_id} sidecar /version omitted 'apiVersion' "
                    f"but the host pins '{self.expected_api_version}'. Cannot "
                    "confirm contract compatibility — refusing to proceed."
                )
            if _major(self.api_version) != _major(self.expected_api_version):
                raise VersionMismatchError(
                    f"{self.spec.agent_id} sidecar apiVersion '{self.api_version}' "
                    f"has a different MAJOR than expected "
                    f"'{self.expected_api_version}'. A major bump is a breaking "
                    "contract change — upgrade the sidecar binary or the host to "
                    "matching versions."
                )

    def _close_log(self) -> None:
        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except OSError:
                pass
            self._log_handle = None

    def shutdown(self, timeout: float = 5.0) -> None:
        with self._lock:
            self._shutdown_locked(timeout)

    def _shutdown_locked(self, timeout: float = 5.0) -> None:
        if self._atexit_registered:
            atexit.unregister(self.shutdown)
            self._atexit_registered = False
        proc = self._proc
        if proc is None:
            self._close_log()
            self._cleanup_secret_file()
            return
        pid = proc.pid
        # POSIX signals the group even when the leader is gone: pgid == pid.
        leader_alive = proc.poll() is None
        if leader_alive or self._tree_survives(pid):
            logger.info("%s sidecar: tree-killing pid=%s", self.spec.agent_id, pid)
            self._signal_tree(proc, 15)
            if not self._wait_tree_gone(proc, timeout):
                logger.warning(
                    "%s sidecar did not exit in %ss; SIGKILL",
                    self.spec.agent_id,
                    timeout,
                )
                self._signal_tree(proc, 9)
                self._wait_tree_gone(proc, timeout)
        self._close_log()
        self._cleanup_secret_file()
        if proc.poll() is None or self._tree_survives(pid):
            # Keep _proc (and so the ledger entry) — crash-reap needs it.
            if os.name == "nt" and proc.poll() is not None:
                # The bootloader is gone, so there is no tree left to taskkill —
                # the orphan is reachable only by the port it still serves.
                logger.warning(
                    "%s sidecar: pid=%s has exited but a child it left behind "
                    "is still serving %s -- not reporting it as shut down. "
                    "Windows keeps no process group to kill through. Stop the "
                    "listener manually (`netstat -ano | findstr :%s`, then "
                    "`taskkill /PID <pid> /F`), then run "
                    "`gaia daemon stop-agent %s`.",
                    self.spec.agent_id,
                    pid,
                    self.base_url,
                    self.port,
                    self.spec.agent_id,
                )
            else:
                logger.warning(
                    "%s sidecar: pid=%s or a child in its process group is still "
                    "alive after SIGKILL -- not reporting it as shut down. Kill "
                    "process group %s manually, then run "
                    "`gaia daemon stop-agent %s`.",
                    self.spec.agent_id,
                    pid,
                    pid,
                    self.spec.agent_id,
                )
            return
        # Fire before clearing _proc so the hook can name the reaped pid.
        self._fire_reaped()
        self._proc = None
        logger.info("%s sidecar: shut down", self.spec.agent_id)

    @staticmethod
    def _signal_tree(proc: subprocess.Popen, sig: int) -> None:
        try:
            if os.name == "nt":
                if proc.poll() is not None:
                    return
                if sig == 9:
                    proc.kill()
                else:
                    subprocess.run(
                        [taskkill_exe(), "/PID", str(proc.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                        **windows_hidden_popen_kwargs(),
                    )
            else:
                os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
        except OSError as e:
            logger.warning("Could not signal sidecar pid %s: %s", proc.pid, e)

    def _wait_tree_gone(self, proc: subprocess.Popen, timeout: float) -> bool:
        """Wait for the leader AND (POSIX) every group member to exit."""
        deadline = time.monotonic() + timeout
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return False
        while self._group_survives(proc.pid):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)
        return True

    def _fire_reaped(self) -> None:
        if self.on_process_reaped is not None:
            self.on_process_reaped()
