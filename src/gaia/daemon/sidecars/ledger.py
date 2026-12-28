# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``sidecars.json`` — the daemon's spawn ledger, for crash-reap (#2142 D-4a).

Every sidecar spawn is recorded (``agent_id``, ``pid``, ``port``, ``mode``,
``argv``, ``started_at`` — NEVER the token), one entry per pid; a clean stop
removes that pid's entry. An earlier spawn of the same agent that survived its
shutdown keeps its own entry, so the next daemon start can still reap it.
After a hard daemon death (SIGKILL / OOM / power loss) the next daemon start
runs :func:`reap_stale`: a live recorded pid is killed only on a cmdline
identity match; a dead leader whose port still serves our service gets a
POSIX group-kill (pid as pgid). A reused pid is left alone — never killed on
port evidence. The ledger is then truncated to ``[]``; survivors are never
silently adopted.

Every read-modify-write holds one dedicated process-wide lock (separate from
the registry lock and any manager's RLock) so two agents spawning concurrently
cannot lose each other's entries.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Optional

from gaia.daemon import paths
from gaia.daemon.sidecars.spec import AgentSidecarSpec
from gaia.logger import get_logger
from gaia.this_pc import DIRECT
from gaia.utils.process_tree import taskkill_exe

logger = get_logger(__name__)

_LEDGER_LOCK = threading.Lock()

_PROBE_TIMEOUT = 1.5


def read_entries() -> "list[dict]":
    """All recorded spawn entries (empty when the ledger is absent/empty)."""
    path = paths.sidecars_ledger_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as e:
        logger.warning("sidecar ledger: cannot read %s: %s", path, e)
        return []
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as e:
        logger.warning(
            "sidecar ledger: %s is malformed (%s); treating as empty", path, e
        )
        return []
    if not isinstance(entries, list):
        logger.warning("sidecar ledger: %s is not a list; treating as empty", path)
        return []
    return entries


def _write_entries(entries: "list[dict]") -> None:
    paths.ensure_host_dir()
    paths.atomic_write_json(paths.sidecars_ledger_path(), entries)


def record_spawn(
    *,
    agent_id: str,
    pid: int,
    port: int,
    mode: str,
    argv: "list[str]",
    started_at: float,
) -> None:
    """Record the spawn of *pid* for *agent_id*. Never records tokens.

    Keyed by pid: a respawn of the same agent appends rather than replacing,
    so a predecessor that outlived its shutdown stays reapable.
    """
    entry = {
        "agent_id": agent_id,
        "pid": pid,
        "port": port,
        "mode": mode,
        "argv": list(argv),
        "started_at": started_at,
    }
    with _LEDGER_LOCK:
        entries = [e for e in read_entries() if e.get("pid") != pid]
        entries.append(entry)
        _write_entries(entries)


def remove_entry(agent_id: str, pid: int) -> None:
    """Drop *agent_id*'s *pid* entry after that process is confirmed gone.

    Only that pid's entry goes: an earlier spawn of the same agent that is
    still alive keeps its entry for the next crash-reap.
    """
    with _LEDGER_LOCK:
        entries = [
            e
            for e in read_entries()
            if not (e.get("agent_id") == agent_id and e.get("pid") == pid)
        ]
        _write_entries(entries)


# -- reap seams (monkeypatched in unit tests) --------------------------------


def _probe_health(port: int) -> Optional[dict]:
    """GET /health on loopback *port*; JSON body on 200, else None. Never raises."""
    import requests

    try:
        r = requests.get(
            f"http://127.0.0.1:{port}/health", timeout=_PROBE_TIMEOUT, proxies=DIRECT
        )
    except requests.exceptions.RequestException:
        return None
    if r.status_code != 200:
        return None
    try:
        return r.json()
    except ValueError:
        return None


def _pid_alive(pid: int) -> bool:
    """True when *pid* refers to a live, non-zombie process."""
    # A zombie leader has already exited — its re-parented child is what still
    # holds the port, so it belongs on the group-kill path, not the cmdline one.
    from gaia.daemon.instance import pid_alive

    return pid_alive(pid)


def _pid_cmdline(pid: int) -> Optional[str]:
    """The live process's full cmdline, or None when the pid is gone/foreign."""
    import psutil

    try:
        return " ".join(psutil.Process(pid).cmdline())
    # SystemError: psutil's macOS cmdline read can raise it for a live process.
    except (psutil.NoSuchProcess, psutil.AccessDenied, SystemError) as e:
        logger.info(
            "sidecar ledger: cannot read pid=%s's command line (%s)",
            pid,
            type(e).__name__,
        )
        return None


def _tree_kill(pid: int) -> None:
    """Kill the whole process GROUP (killpg / taskkill /T) — a snapshot walk of
    children would miss re-parented uvicorn workers."""
    try:
        if os.name == "nt":
            subprocess.run(
                [taskkill_exe(), "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=30,
            )
        else:
            os.killpg(os.getpgid(pid), 9)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(
            f"Stopping the stale sidecar pid {pid} hung: taskkill did not return "
            f"within {e.timeout:g}s, so it may still be running. Stop it in Task "
            f"Manager (or `taskkill /PID {pid} /T /F` from an elevated prompt), "
            "then start the daemon again."
        ) from e
    except ProcessLookupError:
        pass
    except OSError as e:
        logger.warning("Could not kill the stale sidecar pid %s: %s", pid, e)


def _group_kill(pid: int) -> None:
    """POSIX: SIGKILL the process group whose id IS *pid* — the group id
    survives its (dead) leader, so this reaps re-parented children the leader
    left behind. Guarded: the group may be fully gone already."""
    try:
        os.killpg(pid, 9)
    except (ProcessLookupError, OSError):
        pass


def _pid_exe(pid: int) -> Optional[str]:
    """The live process's executable, or None when it cannot be read."""
    import psutil

    try:
        return psutil.Process(pid).exe()
    except (psutil.NoSuchProcess, psutil.AccessDenied, SystemError):
        return None


def _framework_version_dir(path: Path) -> Optional[Path]:
    """``…/Python.framework/Versions/<v>`` when *path* is inside one."""
    parts = path.parts
    for i in range(len(parts) - 2):
        if parts[i] == "Python.framework" and parts[i + 1] == "Versions":
            return Path(*parts[: i + 3])
    return None


def _same_program(recorded: str, live_exe: Optional[str]) -> bool:
    """Whether *live_exe* is the interpreter or binary *recorded* launched."""
    if not live_exe:
        return False
    recorded_real = Path(os.path.realpath(recorded))
    live_real = Path(os.path.realpath(live_exe))
    if os.path.normcase(str(recorded_real)) == os.path.normcase(str(live_real)):
        return True
    # python.org's macOS build runs Versions/<v>/bin/python as that version's
    # Python.app binary, so the live argv[0] is not the recorded path.
    version_dir = _framework_version_dir(recorded_real)
    return (
        version_dir is not None
        and recorded_real.parent == version_dir / "bin"
        and live_real
        == version_dir / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    )


def _has_tokens(cmdline: str, text: str) -> bool:
    """Whether *text* appears in *cmdline* on whitespace boundaries."""
    return f" {text} " in f" {cmdline} "


def _cmdline_matches(pid: int, cmdline: Optional[str], argv: list, port) -> bool:
    if not (cmdline and argv and _has_tokens(cmdline, f"--port {port}")):
        return False
    if str(argv[0]) in cmdline:
        return True
    # A matching executable alone is any same-interpreter process, so the
    # recorded arguments must be on the live command line too.
    rest = " ".join(map(str, argv[1:]))
    return _has_tokens(cmdline, rest) and _same_program(str(argv[0]), _pid_exe(pid))


def _mismatch(cmdline: Optional[str], argv: list, port) -> str:
    """Which recorded part the live cmdline lacks; never the cmdline itself."""
    if not cmdline:
        return "its command line could not be read"
    missing = []
    if not argv or str(argv[0]) not in cmdline:
        missing.append("the recorded executable")
    if not _has_tokens(cmdline, f"--port {port}"):
        missing.append(f"--port {port}")
    return "its command line lacks " + " and ".join(missing)


def reap_stale(specs: "dict[str, AgentSidecarSpec]") -> "list[int]":
    """Kill identity-confirmed survivors of a dead daemon; truncate the ledger.

    Kill gates, per entry (D-4a as amended — pid identity and port identity
    are separate pieces of evidence and never conflated):

    - pid ALIVE → kill (tree-kill) iff the CMDLINE gate passes: ``--port
      <port>`` appears as whole tokens in the live cmdline AND the recorded
      ``argv[0]`` either appears there too or is the process's own executable
      (the same file, or a macOS framework Python's ``bin/`` interpreter and
      its Python.app) with the rest of the recorded argv on the cmdline. A live
      pid is NEVER killed on port evidence alone — the pid may have been reused
      by an innocent process while our orphaned child still serves the port.
      If the cmdline gate fails but the port probe confirms our service, log a
      loud warning and leave both alone.
    - pid DEAD (a zombie counts as dead — it has already exited) but the port's
      ``/health`` answers with our ``service_id`` → the
      leader died but a re-parented child survives. POSIX: the process-group id
      survives its leader, so SIGKILL the group using the RECORDED pid as the
      pgid (it was the session leader via ``start_new_session``), then re-probe
      and log the outcome. Windows: no group survives the parent — log the
      survivor loudly as a known gap, never guess-kill.

    An entry whose agent has no spec any more (uninstalled since the spawn)
    still takes the cmdline-gated kill for a live pid; with no service id to
    check the port against, a dead one is only logged.

    The ledger is truncated to ``[]`` afterwards regardless — no silent
    adoption.
    """
    with _LEDGER_LOCK:
        entries = read_entries()
        killed: "list[int]" = []
        for entry in entries:
            agent_id = entry.get("agent_id")
            pid = entry.get("pid")
            port = entry.get("port")
            argv = entry.get("argv") or []
            spec = specs.get(agent_id)
            if pid is None or port is None:
                logger.warning("sidecar ledger: skipping unreapable entry %r", entry)
                continue
            if spec is None:
                if _pid_alive(pid) and _cmdline_matches(
                    pid, _pid_cmdline(pid), argv, port
                ):
                    logger.info(
                        "sidecar ledger: reaping stale sidecar of unregistered "
                        "agent %s pid=%s port=%s",
                        agent_id,
                        pid,
                        port,
                    )
                    _tree_kill(pid)
                    killed.append(pid)
                else:
                    logger.warning(
                        "sidecar ledger: agent %s is no longer registered and "
                        "pid=%s is gone or not ours; if port %s still answers, "
                        "stop that process manually",
                        agent_id,
                        pid,
                        port,
                    )
                continue
            if _pid_alive(pid):
                cmdline = _pid_cmdline(pid)
                if _cmdline_matches(pid, cmdline, argv, port):
                    logger.info(
                        "sidecar ledger: reaping stale %s sidecar pid=%s port=%s",
                        agent_id,
                        pid,
                        port,
                    )
                    _tree_kill(pid)
                    killed.append(pid)
                    continue
                body = _probe_health(port)
                if bool(body) and body.get("service") == spec.service_id:
                    logger.warning(
                        "sidecar ledger: port %s still serves %s but live pid %s "
                        "is NOT ours (cmdline mismatch — pid reused). Not killing "
                        "either; the survivor on the port must be stopped "
                        "manually.",
                        port,
                        spec.service_id,
                        pid,
                    )
                else:
                    logger.info(
                        "sidecar ledger: pid=%s no longer matches %s (%s; pid "
                        "reused?); leaving it alone",
                        pid,
                        agent_id,
                        _mismatch(cmdline, argv, port),
                    )
                continue
            # pid dead — check whether a re-parented child still owns the port.
            body = _probe_health(port)
            if bool(body) and body.get("service") == spec.service_id:
                if os.name == "nt":
                    logger.warning(
                        "sidecar ledger: %s leader pid=%s is dead but port %s "
                        "still serves %s; Windows cannot group-kill a dead "
                        "leader's survivors — kill the process on port %s "
                        "manually (known gap).",
                        agent_id,
                        pid,
                        port,
                        spec.service_id,
                        port,
                    )
                    continue
                logger.info(
                    "sidecar ledger: %s leader pid=%s dead but port %s still "
                    "serves %s; group-killing pgid=%s",
                    agent_id,
                    pid,
                    port,
                    spec.service_id,
                    pid,
                )
                _group_kill(pid)
                killed.append(pid)
                if _probe_health(port) is not None:
                    logger.warning(
                        "sidecar ledger: port %s STILL answering after group-kill "
                        "of pgid=%s — a survivor remains; kill it manually.",
                        port,
                        pid,
                    )
                else:
                    logger.info("sidecar ledger: port %s freed after group-kill", port)
        _write_entries([])
        return killed


def reap_after_stop(timeout: float = 5.0) -> "tuple[list[int], list[int]]":
    """Once the daemon is gone, kill the sidecars it left running.

    A daemon that was terminated, or whose shutdown hung, never ran
    ``shutdown_all``, so its agents outlive it. Same identity gates as
    :func:`reap_stale`. Call only when no daemon is running: a live daemon's
    sidecars pass those gates too.

    Returns ``(killed, survivors)``: the pids reaped, and those of them still
    alive after *timeout* seconds.
    """
    import time

    from gaia.daemon.sidecars.spec import builtin_specs

    killed = reap_stale(builtin_specs())
    survivors = list(killed)
    deadline = time.monotonic() + timeout
    while survivors:
        survivors = [pid for pid in survivors if _pid_alive(pid)]
        if not survivors or time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    return killed, survivors
