# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Daemon-side agent install / uninstall / catalog.

The daemon owns install so the TUI, the CLI (``gaia hub *``) and the Agent UI
share ONE implementation, one integrity check and one install lock instead of
three forks. All of the heavy lifting already exists and is daemon-safe:

* :mod:`gaia.hub.catalog` — hub ``index.json`` fetch + the offline cache.
* :mod:`gaia.hub.installer` — download, **SHA-256 verify against the hub
  manifest**, atomic write, the ``.installed`` sentinel, and the
  one-install-per-id ``_install_slot`` guard.

What this module adds is the two things only the daemon can do:

1. **Stop the sidecar before mutating its directory.** An agent's install dir
   *is* the sidecar's binary cache; replacing or deleting a file a live process
   holds open corrupts it (or fails outright on Windows). Every mutating entry
   point stops the sidecar through the registry first, and the registry's
   post-kill liveness check turns a surviving pid into a loud
   :class:`StopFailedError` that **aborts the mutation**. Because that check
   only covers the pid the manager still tracks, the directory is ALSO scanned
   for any live process running out of it (:func:`assert_no_live_process_in`) —
   a sidecar the daemon lost track of must not get its binary swapped either.
2. **Refuse agents the daemon could not run.** ``builtin_specs()`` is a static
   table (see the module docstring of :mod:`gaia.daemon.sidecars.spec`), so the
   hub can advertise agents the daemon has no spec for. Rather than install
   something that can never start, the catalog filters those ids out (visibly —
   the response reports what was filtered) and install refuses them.

There is no "install it anyway" path and no silent degradation: a checksum
mismatch, an unreachable hub, or a surviving sidecar pid each fail loudly with
a remedy.
"""

from __future__ import annotations

import json
import os
import re
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from gaia.daemon.sidecars.errors import (
    AgentNeedsNewerCoreError,
    AgentNotInstalledError,
    AgentTrustRequiredError,
    HubUnavailableError,
    InstallBusyError,
    InstallFailedError,
    StopFailedError,
    UnknownAgentError,
)
from gaia.logger import get_logger
from gaia.retired_agents import RETIRED_AGENT_IDS
from gaia.utils.process_tree import taskkill_exe

logger = get_logger(__name__)

# Ids with an install or uninstall in flight on this daemon, from the request
# until its worker finishes. A second POST for one of them is refused at once.
_QUEUE_LOCK = threading.Lock()
_QUEUED: set = set()


def _spawn_thread(work: Callable[[], None]) -> None:
    """Default install runner: a detached worker thread."""
    threading.Thread(target=work, name="gaia-daemon-install", daemon=True).start()


def _installer():
    # Deferred: gaia.hub pulls in the agent registry; the daemon must not pay
    # that at import time (it only matters once someone installs something).
    from gaia.hub import installer as installer_mod

    return installer_mod


def _catalog():
    from gaia.hub import catalog as catalog_mod

    return catalog_mod


def supervised_ids(registry) -> "set[str]":
    """Agent ids the daemon has a sidecar spec for (i.e. can actually start)."""
    return {entry["agent_id"] for entry in registry.list_agents()}


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


def build_catalog(
    *,
    registry,
    refresh: bool = False,
    include_unsupervised: bool = False,
    installed_only: bool = False,
    base_url: Optional[str] = None,
    fetcher=None,
    cache_path: Optional[Path] = None,
    install_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """The hub catalog merged with local install state.

    One call answers "what can I install, and what do I already have" — the
    installed flags come from the ``~/.gaia/agents/*/.installed`` sentinels, so
    a client never has to make a second call. ``installed_only`` answers the
    purely local question ("what do I have") without touching the network at
    all, so `gaia hub list --installed` works offline.

    Not :func:`gaia.hub.catalog.build_catalog`: that one merges against a live
    :class:`AgentRegistry` of in-process Python agents, which the daemon has no
    business constructing. Deprecated-but-not-installed agents are hidden here
    too, matching what the Agent UI shows.

    Raises:
        HubUnavailableError: hub unreachable AND no usable offline cache.
    """
    catalog_mod = _catalog()
    installer_mod = _installer()
    if installed_only:
        return _installed_catalog(registry, cache_path, install_root)
    try:
        result = catalog_mod.load_index(
            base_url=base_url,
            fetcher=fetcher,
            cache_path=cache_path,
            force=refresh,
        )
    except catalog_mod.CatalogError as exc:
        raise HubUnavailableError(str(exc)) from exc

    known = supervised_ids(registry)
    installed = installer_mod.installed_versions(install_root)

    agents: List[Dict[str, Any]] = []
    filtered: List[str] = []
    for entry in result.agents:
        agent_id = entry.get("id")
        installed_version = installed.get(agent_id)
        # A deprecated agent nobody has installed is not offered (same rule the
        # Agent UI applies); a deprecated one you DO have stays visible so you
        # can see it and remove it.
        if entry.get("deprecated") and installed_version is None:
            continue
        can_supervise = agent_id in known
        if not can_supervise and not include_unsupervised:
            filtered.append(agent_id)
            continue
        agents.append(
            _merge_entry(catalog_mod, entry, installed_version, can_supervise)
        )

    return {
        "agents": agents,
        "offline": result.offline,
        "source": result.source,
        "generated_at": result.generated_at,
        "hub_url": (base_url or catalog_mod.get_hub_base_url()),
        # Never silently hidden: the ids dropped for lack of a sidecar spec are
        # reported so a client can say WHY an agent it expected is missing.
        "unsupervised_filtered": sorted(filtered),
    }


def _merge_entry(
    catalog_mod,
    entry: Dict[str, Any],
    installed_version: Optional[str],
    can_supervise: bool,
) -> Dict[str, Any]:
    gate, gate_error = catalog_mod.listing_core_gate(entry)
    installable = gate.installable_version
    item = dict(entry)
    if gate_error:
        item["core_gate_error"] = gate_error
    item["installed"] = installed_version is not None
    item["installed_version"] = installed_version
    item["installable_version"] = installable
    item["requires_gaia_version"] = gate.requires_gaia_version
    # Only an update this core can run counts as one.
    item["update_available"] = bool(
        installed_version
        and installable
        and catalog_mod.compare_versions(installable, installed_version) > 0
    )
    item["supervised"] = can_supervise
    return item


def _installed_catalog(
    registry, cache_path: Optional[Path], install_root: Optional[Path]
) -> Dict[str, Any]:
    """Installed agents only, from the sentinels — no network at all.

    Names/sizes are enriched from the last cached hub index when there is one;
    an agent missing from it still shows up with its id and version rather than
    disappearing.
    """
    catalog_mod = _catalog()
    installer_mod = _installer()
    cached = {
        e["id"]: e for e in catalog_mod.cached_index_agents(cache_path) if e.get("id")
    }
    known = supervised_ids(registry)
    agents = [
        _merge_entry(
            catalog_mod,
            cached.get(agent_id, {"id": agent_id, "name": agent_id}),
            record.version,
            agent_id in known,
        )
        for agent_id, record in sorted(
            installer_mod.list_installed(install_root).items()
        )
    ]
    return {
        "agents": agents,
        "offline": False,
        "source": "local",
        "generated_at": None,
        "hub_url": catalog_mod.get_hub_base_url(),
        "unsupervised_filtered": [],
    }


# ---------------------------------------------------------------------------
# Guards shared by install + uninstall
# ---------------------------------------------------------------------------


# Hub agent-id slug, identical to gaia.hub.manifest._ID_RE. Every mutating
# entry point re-validates it: the id becomes a path segment under
# ~/.gaia/agents/, so a URL-encoded "../" must never reach shutil.rmtree.
_ID_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,50}[a-z0-9])?$")


def _validate_agent_id(agent_id: str) -> None:
    if not isinstance(agent_id, str) or not _ID_RE.match(agent_id):
        raise UnknownAgentError(
            f"'{agent_id}' is not a valid agent id. Ids are 1-52 lowercase "
            "alphanumeric characters with internal hyphens (e.g. 'gaia')."
        )


# What a not-installable id turned out to be, best-effort. Only used to make
# the refusal say something truer than "unknown" — never to change behaviour.
_KNOWN_INSTALLED = "installed"
_KNOWN_HUB = "hub"
_KNOWN_AGENT = "agent"


def _entry_point_agent_ids() -> "set[str]":
    """Agent ids this Python environment advertises, from dist metadata only.

    Reads entry-point NAMES; it never imports an agent package, so a broken
    third-party agent cannot turn an error message into a second error.
    """
    import importlib.metadata

    from gaia.agents.registry import AGENT_ENTRY_POINT_GROUPS

    return {
        ep.name
        for group in AGENT_ENTRY_POINT_GROUPS
        for ep in importlib.metadata.entry_points(group=group)
    }


def _identify_unsupervised(
    agent_id: str, install_root: Optional[Path]
) -> Optional[str]:
    """Best-effort: what IS this id, if not an installable sidecar?

    Three cheap, local, network-free probes so a real agent id is not reported
    the same way as a typo. Each is independently guarded: this only enriches
    an error message, and failing to classify must never mask the refusal the
    caller actually needs to see (the degradation is logged, not silent).
    """
    probes = (
        (
            _KNOWN_INSTALLED,
            lambda: agent_id in _installer().list_installed(install_root),
        ),
        (
            _KNOWN_HUB,
            lambda: agent_id in {e.get("id") for e in _catalog().cached_index_agents()},
        ),
        (_KNOWN_AGENT, lambda: agent_id in _entry_point_agent_ids()),
    )
    for label, probe in probes:
        try:
            if probe():
                return label
        except Exception as exc:  # noqa: BLE001 - advisory only; never mask the refusal
            logger.warning(
                "install: could not check whether '%s' is a known %s id (%s); "
                "the refusal message will be less specific",
                agent_id,
                label,
                exc,
            )
    return None


def _require_supervised(
    agent_id: str, known: Iterable[str], install_root: Optional[Path] = None
) -> None:
    """Refuse an id the daemon could not run, actionable clause FIRST.

    The user's next move (what IS installable, and how to see the rest) leads;
    the ``builtin_specs()`` pointer is a trailing developer note, because it is
    an internal symbol nobody outside this repo can act on.
    """
    known = sorted(known)
    if agent_id in known:
        return
    installable = ", ".join(known) or "(none)"
    lead = {
        _KNOWN_INSTALLED: (
            f"'{agent_id}' is installed but the daemon does not supervise it as "
            f"a sidecar"
        ),
        _KNOWN_HUB: (
            f"'{agent_id}' is published but this GAIA build "
            f"cannot run it as a sidecar"
        ),
        _KNOWN_AGENT: (
            f"'{agent_id}' is a GAIA agent but is not published as an "
            f"installable sidecar"
        ),
    }.get(
        _identify_unsupervised(agent_id, install_root),
        f"no installable agent '{agent_id}'",
    )
    raise UnknownAgentError(
        f"{lead} — installable: {installable}. (Developer note: an agent is "
        f"installable here only once gaia.daemon.sidecars.spec.builtin_specs() "
        f"has an entry for it.)"
    )


def _claim_slot(agent_id: str, action: str = "install") -> None:
    """Reserve the one-mutation-per-id slot, or raise :class:`InstallBusyError`.

    Install and uninstall share the slot — they mutate the same directory, so
    letting them interleave would let a DELETE report success while a download
    is still writing into the dir it just removed.
    """
    installer_mod = _installer()
    with _QUEUE_LOCK:
        if agent_id in _QUEUED or installer_mod.is_installing(agent_id):
            raise InstallBusyError(
                f"cannot {action} '{agent_id}': another install/uninstall for it "
                f"is already in progress. Wait for it to finish (poll GET "
                f"/daemon/v1/agents/{agent_id}/install-status), then retry."
            )
        _QUEUED.add(agent_id)


def _release_slot(agent_id: str) -> None:
    with _QUEUE_LOCK:
        _QUEUED.discard(agent_id)


def _claim_cross_process_slot(agent_id: str, install_root: Optional[Path], action: str):
    """The installer's slot for *agent_id*, held across every GAIA process.

    Raises:
        InstallBusyError: another process (the Agent UI, ``gaia hub``) holds it.
        InstallFailedError: its lock file could not be created.
    """
    from gaia.utils.file_lock import FileLockError

    installer_mod = _installer()
    try:
        return installer_mod.claim_install_slot(agent_id, install_root)
    except installer_mod.InstallInProgressError as exc:
        raise InstallBusyError(f"cannot {action} '{agent_id}': {exc}") from exc
    except FileLockError as exc:
        raise InstallFailedError(f"cannot {action} '{agent_id}': {exc}") from exc


def _read_process(proc, what: str, read):
    """*read()* for one process, or None when this user cannot see it."""
    import psutil

    try:
        return read()
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return None
    except SystemError as e:
        # psutil's macOS cmdline read can raise this for a live process.
        logger.warning(
            "install: could not read the %s of pid %s (%s); judging it by the rest",
            what,
            proc.pid,
            e,
        )
        return None


def assert_no_live_process_in(install_dir: Path, agent_id: str) -> None:
    """Refuse to mutate *install_dir* while any live process runs from it.

    The registry only verifies the pid it currently tracks. A sidecar the
    daemon lost track of — a start path that replaced its process handle
    without killing the old child, a crash before the ledger was written, a
    binary the user launched by hand — is invisible to that check and would
    have its executable replaced underneath it. This is the backstop: the
    directory itself is the thing being protected, so ask the OS what is
    actually running out of it.
    """
    import psutil

    target = install_dir.resolve()
    # Hundreds of processes share a few executables, and resolving a path
    # costs a disk round trip on Windows.
    inside: dict[str, bool] = {}

    def runs_from_target(candidate: str) -> bool:
        if candidate not in inside:
            try:
                Path(candidate).resolve().relative_to(target)
                inside[candidate] = True
            except (ValueError, OSError):
                inside[candidate] = False
        return inside[candidate]

    survivors = []
    # Attributes are read one at a time: inside process_iter, a read error
    # ends the whole scan.
    for proc in psutil.process_iter():
        # exe + argv[0] catch a frozen sidecar (the daemon always spawns it
        # by absolute path); argv[1] catches an interpreter running a script
        # from the dir. Later argv entries are deliberately NOT scanned — a
        # log path passed to `tail` must not block an install. Relative argv
        # would need the process's cwd and is not what the daemon produces.
        exe = _read_process(proc, "executable", proc.exe)
        argv = _read_process(proc, "command line", proc.cmdline)
        candidates = [exe or ""] + list(argv or [])[:2]
        if any(runs_from_target(candidate) for candidate in candidates if candidate):
            survivors.append(proc.pid)
    if survivors:
        unique = sorted(set(survivors))
        raise StopFailedError(
            f"process(es) {', '.join(str(p) for p in unique)} are still running "
            f"from {install_dir} even though the daemon believes '{agent_id}' is "
            f"stopped. Refusing to rewrite or delete a directory a live process "
            f"is using. Kill them and retry:\n"
            f"  {kill_command(unique)}\n"
            f"{_kill_note()}If they came back on their own, report it — a sidecar "
            "the daemon lost track of is a supervision bug."
        )


def kill_command(pids: "list[int]") -> str:
    """A paste-able command that actually kills *pids* on this platform.

    Space-separated (a comma-separated list is rejected: ``kill: illegal pid``),
    and SIGKILL rather than the default SIGTERM — a frozen one-file sidecar
    spawns a child that survives SIGTERM, which is precisely how these
    processes outlived the daemon that spawned them. ``gaia kill`` is
    deliberately NOT offered: it only takes ``--port``/``--lemonade`` and
    cannot target an agent by install path.
    """
    if os.name == "nt":
        try:
            exe = taskkill_exe()
        except FileNotFoundError:
            exe = "taskkill"  # display text only; nothing is launched here
        return " ".join([exe, "/F"] + [f"/PID {p}" for p in pids])
    return "kill -9 " + " ".join(str(p) for p in pids)


def _kill_note() -> str:
    if os.name == "nt":
        return ""
    return "Plain `kill` is not enough — these ignore SIGTERM. "


@contextmanager
def sidecar_stopped(registry, agent_id: str, install_root: Optional[Path] = None):
    """Stop *agent_id*'s sidecar and keep it stopped for the whole body.

    Stopping once is not enough: the download + replace take tens of seconds,
    and an ``ensure`` arriving meanwhile would respawn the process from the
    directory being rewritten. The registry's ``hold_for_mutation`` holds that
    agent's lock so ``ensure``/``stop`` wait instead. A pid that SURVIVES the
    tree-kill raises :class:`StopFailedError` and the body never runs — the
    daemon never mutates a live process's directory.

    An agent the daemon has no spec for has nothing the daemon could respawn,
    but it may still have a stray process, so the directory check runs either
    way (uninstalling such an agent is still legitimate).
    """
    install_dir = _installer().agent_install_dir(agent_id, install_root)
    if agent_id not in supervised_ids(registry):
        logger.info(
            "install: '%s' is not a daemon-supervised agent; nothing to stop",
            agent_id,
        )
        assert_no_live_process_in(install_dir, agent_id)
        yield
        return
    with registry.hold_for_mutation(agent_id):
        # Belt and braces: the hold verified the pid the manager knows about;
        # this catches one it lost track of.
        assert_no_live_process_in(install_dir, agent_id)
        logger.info("install: '%s' sidecar stopped and held for mutation", agent_id)
        yield


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------


def start_install(
    agent_id: str,
    *,
    registry,
    version: Optional[str] = None,
    trusted: bool = False,
    base_url: Optional[str] = None,
    fetcher=None,
    install_root: Optional[Path] = None,
    runner: Optional[Callable[[Callable[[], None]], None]] = None,
) -> Dict[str, Any]:
    """Queue an install of *agent_id* and return immediately (202 semantics).

    The manifest is resolved SYNCHRONOUSLY so an unreachable hub, a malformed
    manifest, or a missing trust opt-in is an actionable error on the request
    itself instead of a silent background failure. Progress (and any terminal
    error) is then polled via :func:`install_status`.

    *trusted* is the caller's explicit opt-in to install a non-verified agent
    (``gaia hub install <id> --trust`` / a UI "Trust & Install" confirmation). It
    defaults to False and is never inferred: a non-verified package runs
    third-party code on the user's machine, so the refusal has to be the
    default. A manifest that omits ``security_tier`` counts as ``experimental``
    and is gated the same way.

    Raises:
        UnknownAgentError: no sidecar spec — the daemon could not run it.
        AgentTrustRequiredError: non-verified agent without ``trusted=True``.
        InstallBusyError: an install for this id is already running, here or
            in another GAIA process.
        InstallFailedError: the install slot's lock file could not be created.
        HubUnavailableError: the hub manifest could not be fetched.
        StopFailedError: a running sidecar survived the pre-install stop.
    """
    catalog_mod = _catalog()
    installer_mod = _installer()

    _validate_agent_id(agent_id)
    _require_supervised(agent_id, supervised_ids(registry), install_root)

    url = catalog_mod.manifest_url(agent_id, base_url)
    try:
        manifest = catalog_mod.fetch_manifest(
            agent_id, base_url=base_url, fetcher=fetcher
        )
    except catalog_mod.CatalogError as exc:
        raise HubUnavailableError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - boundary translation, re-raised
        raise HubUnavailableError(
            f"could not read the published manifest for '{agent_id}' from {url}: "
            f"{exc}. If that is a connection error, check your network or "
            "GAIA_HUB_URL; if it persists, the published manifest may be "
            "malformed — report it at https://github.com/amd/gaia/issues."
        ) from exc

    # Enforced here for a synchronous, distinct 403 (the client can then prompt
    # and retry); installer.install re-checks it as defense in depth.
    try:
        installer_mod.ensure_trust_ack(agent_id, manifest, trusted=trusted)
    except installer_mod.TrustRequiredError as exc:
        raise AgentTrustRequiredError(str(exc)) from exc

    # Checked before the sidecar is stopped: an update this core cannot run
    # must not take the running agent down.
    try:
        installer_mod.ensure_core_can_install(agent_id, manifest, version)
    except installer_mod.CoreTooOldError as exc:
        raise AgentNeedsNewerCoreError(str(exc)) from exc
    except installer_mod.InstallError as exc:
        raise HubUnavailableError(str(exc)) from exc

    _claim_slot(agent_id)
    slot = None
    try:
        # Before the sidecar stops: another GAIA process installing this id
        # must refuse this request, not have the agent stopped under it.
        slot = _claim_cross_process_slot(agent_id, install_root, "install")
        # Stop the sidecar up front so a survivor is a SYNCHRONOUS error the
        # caller sees on this request; the worker re-takes the hold for the
        # duration of the actual mutation.
        with sidecar_stopped(registry, agent_id, install_root):
            pass
        installer_mod.clear_progress(agent_id)
        installer_mod._set_progress(  # noqa: SLF001 - seed state for the poller
            agent_id, status="queued", phase="queued", percent=0, version=version
        )
        (runner or _spawn_thread)(
            lambda: _run_install(
                agent_id,
                registry=registry,
                version=version,
                trusted=trusted,
                manifest=manifest,
                base_url=base_url,
                fetcher=fetcher,
                install_root=install_root,
                slot=slot,
            )
        )
    except BaseException:
        # Anything that stops the worker from ever running (including a failure
        # to spawn the thread) must release the slot, or install/uninstall of
        # this id would be wedged for the life of the daemon.
        if slot is not None:
            slot.release()
        _release_slot(agent_id)
        raise
    return {"agent_id": agent_id, "status": "queued", "version": version}


def _run_install(
    agent_id: str,
    *,
    registry,
    version: Optional[str],
    trusted: bool,
    manifest: Dict[str, Any],
    base_url: Optional[str],
    fetcher,
    install_root: Optional[Path],
    slot,
) -> None:
    """Install worker; owns *slot* and releases it however it ends.

    The failure is recorded in progress AND logged loudly.
    """
    installer_mod = _installer()
    try:
        # The hold spans the whole download+replace so no ensure can respawn
        # the sidecar from the directory being rewritten.
        with sidecar_stopped(registry, agent_id, install_root):
            result = installer_mod.install(
                agent_id,
                version=version,
                trusted=trusted,
                manifest=manifest,
                base_url=base_url,
                fetcher=fetcher,
                install_root=install_root,
                slot=slot,
            )
        logger.info(
            "install: %s %s installed at %s", agent_id, result.version, result.path
        )
    except Exception as exc:  # noqa: BLE001 - terminal state is the return channel
        # installer.install() records status="failed" for its own errors; an
        # error raised outside it (the sidecar hold) records nothing. Force a
        # terminal state either way so a poller can never hang on "queued".
        state = installer_mod.get_install_status(agent_id)
        if state is None or state.get("status") not in ("failed", "completed"):
            installer_mod._set_progress(  # noqa: SLF001 - terminal state for the poller
                agent_id,
                status="failed",
                phase="failed",
                percent=0,
                version=version,
                error=str(exc),
            )
        logger.error("install: %s failed: %s", agent_id, exc)
    finally:
        try:
            slot.release()
        finally:
            _release_slot(agent_id)


def install_status(agent_id: str) -> Optional[Dict[str, Any]]:
    """Latest install progress for *agent_id*, or ``None`` if none was recorded.

    Shape: ``{agent_id, status, phase, percent, version, error}`` where
    ``status`` is ``queued`` | ``running`` | ``completed`` | ``failed``.
    """
    state = _installer().get_install_status(agent_id)
    if state is None:
        return None
    out = dict(state)
    out["agent_id"] = out.pop("id", agent_id)
    return out


# ---------------------------------------------------------------------------
# Uninstall
# ---------------------------------------------------------------------------


def uninstall(
    agent_id: str,
    *,
    registry,
    install_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Stop the sidecar, verify its pid is gone, then remove the install dir.

    Raises:
        InstallBusyError: an install for this id is in flight.
        StopFailedError: the sidecar pid survived the tree-kill (nothing is
            removed — mutating a live process's dir is never attempted).
        AgentNotInstalledError: no ``.installed`` sentinel.
        InstallFailedError: the directory could not be removed.
    """
    installer_mod = _installer()
    _validate_agent_id(agent_id)
    # Uninstall takes the SAME slot as install: holding it is what stops a
    # concurrent install from downloading into the directory being removed (and
    # stops this removal from deleting a just-completed install).
    _claim_slot(agent_id, action="uninstall")
    try:
        # Before the sidecar stops, so an install in another process refuses
        # this request instead of having the agent stopped under it.
        with _claim_cross_process_slot(agent_id, install_root, "uninstall") as slot:
            with sidecar_stopped(registry, agent_id, install_root):
                installer_mod.uninstall(agent_id, install_root=install_root, slot=slot)
    except installer_mod.NotInstalledError as exc:
        # The installer names what failed and where to look; the third part of
        # the fail-loudly contract — what to DO next — is added here.
        raise AgentNotInstalledError(
            f"{exc} Nothing was removed; check the agent id."
        ) from exc
    except installer_mod.InstallError as exc:
        raise InstallFailedError(str(exc)) from exc
    finally:
        _release_slot(agent_id)
    installer_mod.clear_progress(agent_id)
    return {"agent_id": agent_id, "status": "uninstalled"}


# ---------------------------------------------------------------------------
# Retired agents
# ---------------------------------------------------------------------------

# The daemon has no spec for a retired agent, so an install left over from an
# older GAIA could never start or be updated again.

# What a Hub install or a fetched binary leaves in its folder, besides the binary.
_RETIRED_INSTALL_NAMES = frozenset(
    {
        ".installed",
        "gaia-agent.yaml",
        "binaries.lock.json",
        "site-packages",
        "logs",
        "_internal",
    }
)
_RETIRED_INSTALL_SUFFIXES = (".lock", ".log", ".part", ".tmp")


def _is_retired_binary(name: str, agent_id: str) -> bool:
    stem = name[:-4] if name.lower().endswith(".exe") else name
    return (
        stem == f"{agent_id}-agent"
        or stem.startswith(f"{agent_id}-agent-")
        or stem.startswith(f"gaia-agent-{agent_id}")
    )


def _sentinel_names(agent_dir: Path, agent_id: str) -> bool:
    try:
        recorded = json.loads((agent_dir / ".installed").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(recorded, dict) and recorded.get("id") == agent_id


def retired_install_verdict(agent_dir: Path, agent_id: str) -> Optional[str]:
    """Why *agent_dir* is NOT the retired agent's own install, or ``None`` if it is.

    ``~/.gaia/agents/<id>/`` is also where a person's own agent lives, so the
    folder is deleted only when everything in it is something GAIA put there.
    """
    names = sorted(entry.name for entry in agent_dir.iterdir())
    if "agent.py" in names:
        return "it holds an agent.py, so it is someone's own agent"
    proof = (
        _sentinel_names(agent_dir, agent_id)
        or "binaries.lock.json" in names
        or any(_is_retired_binary(name, agent_id) for name in names)
    )
    if not proof:
        return "nothing in it marks it as the agent GAIA installed"
    foreign = [
        name
        for name in names
        if name not in _RETIRED_INSTALL_NAMES
        and not _is_retired_binary(name, agent_id)
        and not name.endswith(_RETIRED_INSTALL_SUFFIXES)
        and not name.startswith(".gaia-hub-tmp-")
    ]
    if foreign:
        return f"it also holds files GAIA did not put there ({', '.join(foreign)})"
    return None


def remove_retired_agents(install_root: Optional[Path] = None) -> List[str]:
    """Delete leftover installs of retired agents; return the ids removed.

    Covers a Hub install and a lazily fetched binary alike — both live in
    ``~/.gaia/agents/<id>/``. A folder that is not provably that install is
    left alone and logged. So is one a live process still runs from, and the
    next daemon start tries again.
    """
    import shutil

    root = install_root or _installer().default_install_root()
    removed: List[str] = []
    for agent_id in RETIRED_AGENT_IDS:
        agent_dir = root / agent_id
        if not agent_dir.is_dir():
            continue
        try:
            kept_because = retired_install_verdict(agent_dir, agent_id)
        except OSError as exc:
            kept_because = f"it could not be read ({exc})"
        if kept_because:
            logger.warning(
                "daemon: left %s alone: GAIA no longer ships an '%s' agent, but "
                "%s. Delete the folder yourself if you no longer need it.",
                agent_dir,
                agent_id,
                kept_because,
            )
            continue
        try:
            assert_no_live_process_in(agent_dir, agent_id)
            shutil.rmtree(agent_dir)
        except (StopFailedError, OSError) as exc:
            logger.error(
                "daemon: could not remove the retired '%s' agent at %s: %s. "
                "GAIA will try again at its next start.",
                agent_id,
                agent_dir,
                exc,
            )
            continue
        logger.info(
            "daemon: removed the retired '%s' agent from %s", agent_id, agent_dir
        )
        removed.append(agent_id)
    return removed
