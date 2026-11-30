# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The UI backend's client onto the daemon's sidecar control plane (#2142 T3).

The UI no longer spawns sidecars in-process: :func:`acquire_handle` asks the
always-on GAIA daemon to spawn-or-attach the agent's sidecar
(``POST /daemon/v1/agents/{id}/ensure``) and returns a :class:`SidecarHandle`
the caller builds a request proxy from. Acquisition is per-call — no client
cache, no health state machine; the daemon's fast is_running path keeps the
cost profile of the old idempotent ``manager.start()``.

Names are deliberately generic (``acquire_handle``/``stop_sidecar`` keyed by
``agent_id``) so the V2-7 data-plane relocation does not have to rename them.

Every daemon-side failure is re-raised as :class:`SidecarError` with the
actionable remedy — WITHOUT this seam, daemon-start failures would fall
through the routers' ``except SidecarError`` blocks to a bare 500.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import requests

from gaia.daemon import paths
from gaia.daemon.client import (
    UPGRADE_CORE_GUIDANCE,
    attach,
    error_detail,
    start_or_attach,
)
from gaia.daemon.errors import DaemonError, DaemonVersionError
from gaia.daemon.instance import DaemonInstance
from gaia.daemon.sidecars.errors import (
    ERROR_KIND_HEADER,
    KIND_SERVICE_OUTDATED,
    KIND_SERVICE_UNREACHABLE,
    SidecarError,
)
from gaia.daemon.sidecars.spec import (
    dev_mode_applies,
    resolve_caller_dev_src_dir,
    resolve_caller_mode,
)
from gaia.llm.surface_hints import APP_RESTART_HINT
from gaia.logger import get_logger

logger = get_logger(__name__)

# Connect fast; read generously — a first-run ensure may lazily fetch the
# sidecar binary before answering.
_ENSURE_TIMEOUT = (5.0, 900.0)
_STOP_TIMEOUT = (5.0, 30.0)

# The daemon MINOR that introduced the /daemon/v1/agents control plane. An
# already-running pre-#2142 daemon passes the MAJOR gate but would 404 every
# agents route with a bare Starlette body — fail loudly instead. A stale
# daemon surviving an app auto-update is the EXPECTED path, not an edge case.
_REQUIRED_DAEMON_MINOR = 1


@dataclass(frozen=True)
class SidecarHandle:
    """One acquisition's view of a running sidecar."""

    base_url: str
    token: str
    api_version: Optional[str]
    agent_version: Optional[str]
    mode: Optional[str]
    pid: Optional[int]
    #: Which sidecar this handle is for.
    agent_id: str
    #: The sidecar runs as an agent program other than the one now chosen.
    stale_harness: bool = False
    #: The agent program it runs as; None from a daemon that doesn't say.
    harness: Optional[str] = None

    def proxy(self, **kwargs):
        """Build the request proxy for THIS handle's agent."""
        from gaia.ui.sidecar.proxy import SidecarProxy

        kwargs.setdefault("auth_token", self.token)
        return SidecarProxy(self.base_url, agent_id=self.agent_id, **kwargs)


def _wrap_daemon_error(e: DaemonError) -> SidecarError:
    kind = (
        KIND_SERVICE_OUTDATED
        if isinstance(e, DaemonVersionError)
        else KIND_SERVICE_UNREACHABLE
    )
    return SidecarError(
        f"cannot use the GAIA daemon for the sidecar: {e} "
        f"{APP_RESTART_HINT} The daemon log is at {paths.log_path()}.",
        kind=kind,
    )


def _check_agents_floor(inst: DaemonInstance) -> None:
    parts = str(inst.api_version).split(".")
    try:
        minor = int(parts[1]) if len(parts) > 1 else 0
    except ValueError:
        minor = 0
    if minor < _REQUIRED_DAEMON_MINOR:
        raise SidecarError(
            f"the running daemon (host API v{inst.api_version}) predates the "
            "sidecar control plane (needs v1.1+) — it would 404 every agents "
            f"route. {UPGRADE_CORE_GUIDANCE}",
            kind=KIND_SERVICE_OUTDATED,
        )


def acquire_handle(agent_id: str) -> SidecarHandle:
    """Spawn-or-attach *agent_id*'s sidecar via the daemon; return a handle.

    Blocking (daemon start + sidecar spawn + possible first-run binary fetch)
    — call it off the event loop.
    """
    try:
        inst = start_or_attach()
    except DaemonError as e:
        raise _wrap_daemon_error(e) from e
    _check_agents_floor(inst)
    return _ensure(inst, agent_id)


def running_handle(agent_id: str) -> Optional[SidecarHandle]:
    """A handle routed through the daemon's relay if it lists *agent_id* running.

    For work that only matters to a sidecar already up (ending one of its
    sessions). It never starts, stops or restarts anything: no ``ensure``, which
    would start a stopped agent or restart one on the wrong Lemonade under
    other chats' turns. The relay answers 503 if the agent exits meanwhile.
    Blocking.
    """
    try:
        inst = attach()
    except DaemonError as e:
        raise _wrap_daemon_error(e) from e
    if inst is None:
        return None
    _check_agents_floor(inst)
    try:
        r = requests.get(
            f"{inst.base_url}/daemon/v1/agents",
            headers={"Authorization": f"Bearer {inst.token}"},
            timeout=_STOP_TIMEOUT,
        )
    except requests.exceptions.RequestException as e:
        raise SidecarError(
            f"could not reach the daemon at {inst.base_url} to list its agents: "
            f"{e}. {APP_RESTART_HINT} The daemon log is at {paths.log_path()}.",
            kind=KIND_SERVICE_UNREACHABLE,
        ) from e
    if r.status_code != 200:
        raise SidecarError(
            f"the daemon could not list its agents: {error_detail(r)}",
            kind=r.headers.get(ERROR_KIND_HEADER, ""),
        )
    entry = _running_entry(r, agent_id, inst.base_url)
    if entry is None:
        return None
    # The daemon token, not the sidecar's: the relay swaps in the sidecar bearer.
    return SidecarHandle(
        agent_id=agent_id,
        base_url=inst.base_url,
        token=inst.token,
        api_version=entry.get("api_version"),
        agent_version=entry.get("agent_version"),
        mode=entry.get("mode"),
        pid=entry.get("pid"),
    )


def _running_entry(response, agent_id: str, base_url: str) -> Optional[dict]:
    """*agent_id*'s entry in a ``GET /daemon/v1/agents`` reply if it is running."""
    try:
        body = response.json()
    except ValueError as e:
        raise SidecarError(
            f"the daemon at {base_url} listed its agents in a reply that is not "
            f"JSON: {e}. The daemon log is at {paths.log_path()}."
        ) from e
    agents = body.get("agents") if isinstance(body, dict) else None
    if not isinstance(agents, list) or not all(isinstance(a, dict) for a in agents):
        raise SidecarError(
            f"the daemon at {base_url} listed its agents in an unexpected shape "
            f"(expected an 'agents' list of objects). The daemon log is at "
            f"{paths.log_path()}."
        )
    for a in agents:
        if a.get("agent_id") == agent_id and a.get("state") == "running":
            return a
    return None


def _ensure(inst: DaemonInstance, agent_id: str) -> SidecarHandle:
    url = f"{inst.base_url}/daemon/v1/agents/{agent_id}/ensure"
    mode = resolve_caller_mode(agent_id)
    payload = {"mode": mode}
    if mode == "dev" and dev_mode_applies(agent_id):
        # This process's own checkout (issue #2588) — compared, never
        # executed, against the daemon's own configured source.
        payload["dev_src_dir"] = str(resolve_caller_dev_src_dir(agent_id))
    try:
        r = requests.post(
            url,
            headers={"Authorization": f"Bearer {inst.token}"},
            json=payload,
            timeout=_ENSURE_TIMEOUT,
        )
    except requests.exceptions.RequestException as e:
        raise SidecarError(
            f"could not reach the daemon at {inst.base_url} to ensure the "
            f"'{agent_id}' sidecar: {e}. {APP_RESTART_HINT} The daemon log is at "
            f"{paths.log_path()}.",
            kind=KIND_SERVICE_UNREACHABLE,
        ) from e
    if r.status_code != 200:
        raise SidecarError(
            f"the daemon refused to ensure the '{agent_id}' sidecar: "
            f"{error_detail(r)}",
            kind=r.headers.get(ERROR_KIND_HEADER, ""),
        )
    # Never log this body — it carries the sidecar bearer token.
    body = r.json()
    return SidecarHandle(
        agent_id=agent_id,
        base_url=body["base_url"],
        token=body["token"],
        api_version=body.get("api_version"),
        agent_version=body.get("agent_version"),
        mode=body.get("mode"),
        pid=body.get("pid"),
        stale_harness=bool(body.get("stale_harness", False)),
        harness=body.get("harness"),
    )


def active_runs(handle: "SidecarHandle") -> int:
    """The answers *handle*'s sidecar is running now, from every app that uses it.

    Raises :class:`SidecarError` when the sidecar can't say (unreachable, or a
    build from before the route), so a caller never restarts on a guess.
    """
    url = f"{handle.base_url}/v1/{handle.agent_id}/activity"
    try:
        r = requests.get(
            url, headers={"Authorization": f"Bearer {handle.token}"}, timeout=5
        )
    except requests.exceptions.RequestException as e:
        raise SidecarError(
            f"could not ask the '{handle.agent_id}' sidecar whether it is answering: {e}"
        ) from e
    if r.status_code != 200:
        raise SidecarError(
            f"the '{handle.agent_id}' sidecar can't say whether it is answering "
            f"(HTTP {r.status_code} from {url})."
        )
    try:
        return int(r.json()["active_runs"])
    except (ValueError, KeyError, TypeError) as e:
        raise SidecarError(
            f"the '{handle.agent_id}' sidecar sent an unreadable activity reply: {e}"
        ) from e


def lists_capability(handle: "SidecarHandle", name: str) -> bool:
    """Whether *handle*'s sidecar lists *name* under ``capabilities`` in ``/version``.

    A native agent program reports an older contract than the routes it serves,
    so it names them there. Raises :class:`SidecarError` when it can't be asked.
    """
    url = f"{handle.base_url}/v1/{handle.agent_id}/version"
    try:
        r = requests.get(
            url, headers={"Authorization": f"Bearer {handle.token}"}, timeout=5
        )
        r.raise_for_status()
        capabilities = r.json().get("capabilities")
    except (requests.exceptions.RequestException, ValueError, AttributeError) as e:
        raise SidecarError(
            f"could not read what the '{handle.agent_id}' sidecar supports from {url}: {e}"
        ) from e
    return isinstance(capabilities, dict) and bool(capabilities.get(name))


def stop_sidecar(agent_id: str) -> None:
    """Stop *agent_id*'s sidecar via the daemon. Attach-only.

    No live daemon → genuine no-op (never auto-starts a daemon just to stop
    nothing). A stop-route 500 (the sidecar survived the tree-kill, D-4b)
    raises so callers about to mutate the install dir can abort.
    """
    try:
        inst = attach()
    except DaemonError as e:
        raise _wrap_daemon_error(e) from e
    if inst is None:
        return
    _check_agents_floor(inst)
    url = f"{inst.base_url}/daemon/v1/agents/{agent_id}/stop"
    try:
        r = requests.post(
            url,
            headers={"Authorization": f"Bearer {inst.token}"},
            timeout=_STOP_TIMEOUT,
        )
    except requests.exceptions.RequestException as e:
        raise SidecarError(
            f"could not reach the daemon at {inst.base_url} to stop the "
            f"'{agent_id}' sidecar: {e}. {APP_RESTART_HINT} The daemon log is at "
            f"{paths.log_path()}."
        ) from e
    if r.status_code != 200:
        raise SidecarError(
            f"the daemon failed to stop the '{agent_id}' sidecar: {error_detail(r)}"
        )
