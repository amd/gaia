# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Finding — and safely terminating — the process listening on a TCP port.

One implementation for every "stop whatever is on this port" path in GAIA
(``gaia kill --port``, ``gaia api stop``, ``python -m gaia.api.app stop``).
They each grew their own copy, and each copy substring-matched the port
number against whole ``netstat`` lines: ``":80"`` also matches a ``:8009``
foreign address, a ``:8080`` listener, and every ESTABLISHED / TIME_WAIT row,
so a mistyped port terminated an unrelated program.

Two rules make the targeting safe, and both live here:

1. Only a socket in the LISTENING state whose *local* port is exactly the
   requested one counts. Columns are parsed; nothing is substring-matched.
2. The owning process must run under a name GAIA's own servers use. It is
   interpreter-level, so it
   excludes a native service but not another Python or Node server —
   :func:`is_gaia_process` is the stricter check for callers that need one.
"""

from __future__ import annotations

import socket
import subprocess
import sys
from typing import List, Tuple

from gaia.daemon.constants import HOST, RESERVED_PORT
from gaia.logger import get_logger

#: The Agent UI backend's default port. Light to import, so the CLI can read it.
AGENT_UI_PORT = 4200
#: ``gaia api``'s default port (the OpenAI-compatible API server).
API_SERVER_PORT = 8080
#: The SDK ``AgentMCPServer``'s default; equals API_SERVER_PORT, so both can't run on defaults.
AGENT_MCP_SERVER_PORT = 8080

log = get_logger(__name__)

_app_ports: set[int] = set()


def note_app_port(port: int) -> None:
    """Record a port this process serves the Agent UI on."""
    if port:  # 0 asks for any free port, and names none
        _app_ports.add(port)


def app_ports() -> List[int]:
    """The ports this process serves the Agent UI on."""
    return sorted(_app_ports)


# Names that positively identify a Lemonade Server process.
LEMONADE_PROCESS_NAMES = (
    "lemonade",
    "lemond",
    "llama-server",
)
# Names that positively identify a GAIA or Lemonade process.
GAIA_PROCESS_NAMES = ("gaia",) + LEMONADE_PROCESS_NAMES
# Interpreters GAIA's own servers run as. Matching one is NOT an identification:
# a user's own Python or Node server on the port matches these too.
INTERPRETER_PROCESS_NAMES = (
    "python",
    "pythonw",
    "node",
    "electron",
)
# Process image names a "stop what's on this port" command may terminate.
# The check is interpreter-level, not process-level, so a native service
# (svchost, nginx, sshd, a database) is excluded but another Python server
# is not.
KILLABLE_PROCESS_NAMES = GAIA_PROCESS_NAMES + INTERPRETER_PROCESS_NAMES


def find_free_port(host: str = HOST) -> int:
    """A free port the OS assigned on *host*, never the daemon's reserved one.

    Raises:
        OSError: When the OS has no free port to give.
    """
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((host, 0))
            port: int = s.getsockname()[1]
        if port != RESERVED_PORT:
            return port
    raise OSError(f"no free port on {host}: the ephemeral port range may be exhausted")


def address_port(address: str) -> str:
    """Return the port field of a netstat address (``0.0.0.0:80``, ``[::]:80``)."""
    return address.rsplit(":", 1)[-1] if ":" in address else ""


def is_listening_row(state: str, foreign_address: str) -> bool:
    """Whether a netstat TCP row is a listening socket rather than a connection.

    The state column is localized on non-English Windows, so a listener is also
    recognised structurally: only a listening socket has no foreign port.
    """
    if state.upper() in ("LISTENING", "LISTEN"):
        return True
    return address_port(foreign_address) in ("0", "*")


def parse_windows_netstat_listeners(output: str, port: int) -> List[int]:
    """PIDs of TCP sockets listening on exactly ``port`` in ``netstat -ano`` output."""
    pids: List[int] = []
    for line in output.splitlines():
        parts = line.split()
        # A TCP row is exactly: proto, local, foreign, state, pid. UDP rows
        # have no state column and are never what a server is listening on.
        if len(parts) != 5 or not parts[0].upper().startswith("TCP"):
            continue
        _, local, foreign, state, pid_field = parts
        if address_port(local) != str(port):
            continue
        if not is_listening_row(state, foreign):
            continue
        try:
            pid = int(pid_field)
        except ValueError:
            continue
        if pid > 0 and pid not in pids:
            pids.append(pid)
    return pids


def parse_unix_netstat_listeners(output: str, port: int) -> List[Tuple[int, str]]:
    """``(pid, process_name)`` pairs listening on ``port`` in ``netstat -tulpn`` output."""
    found: List[Tuple[int, str]] = []
    for line in output.splitlines():
        parts = line.split()
        # proto, recv-q, send-q, local, foreign, state, pid/program
        if len(parts) < 7 or not parts[0].lower().startswith("tcp"):
            continue
        local, foreign, state, program = parts[3], parts[4], parts[5], parts[6]
        if address_port(local) != str(port):
            continue
        if not is_listening_row(state, foreign):
            continue
        pid_field, _, name = program.partition("/")
        try:
            pid = int(pid_field)
        except ValueError:
            continue
        if pid > 0 and pid not in [p for p, _ in found]:
            found.append((pid, name.strip()))
    return found


def process_image_name(pid: int) -> str:
    """Best-effort lowercased image name of ``pid``; empty string when unknown.

    An unknown name is never killable, so failing to read one fails closed.
    """
    try:
        if sys.platform.startswith("win"):
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=15,
                check=False,
            )
            first = result.stdout.strip().splitlines()[:1]
            if not first or not first[0].startswith('"'):
                return ""
            return first[0].split('","')[0].strip('"').lower()
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "comm="],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=15,
            check=False,
        )
        return result.stdout.strip().lower()
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("Could not read the process name for pid %s: %s", pid, e)
        return ""


def is_gaia_process(name: str) -> bool:
    """Whether a process image name identifies GAIA or Lemonade itself.

    Stricter than :func:`is_killable_process`: a bare ``python`` or ``node``
    listener is not an identification, because the user's own server matches
    those names too.
    """
    lowered = (name or "").lower()
    return any(allowed in lowered for allowed in GAIA_PROCESS_NAMES)


def is_killable_process(name: str) -> bool:
    """Whether a "stop what's on this port" command may terminate this process.

    Interpreter-level, not process-level. A native service is excluded, but a
    ``python``/``node`` listener passes whether or not it is GAIA's — use
    :func:`is_gaia_process` when the caller needs a positive identification.
    """
    lowered = (name or "").lower()
    return any(allowed in lowered for allowed in KILLABLE_PROCESS_NAMES)


def listeners_on_port(port: int) -> List[Tuple[int, str]]:
    """Return ``(pid, process_name)`` for every process listening on ``port``.

    Raises:
        FileNotFoundError: neither lsof nor netstat is available.
        subprocess.CalledProcessError: the listing tool failed outright.
        subprocess.TimeoutExpired: a listing command exceeded five seconds.
    """
    if sys.platform.startswith("win"):
        output = subprocess.check_output(
            ["netstat", "-ano"], text=True, errors="replace", timeout=5
        )
        return [
            (pid, process_image_name(pid))
            for pid in parse_windows_netstat_listeners(output, port)
        ]

    try:
        # -sTCP:LISTEN keeps the client end of every connection out of the
        # result; without it lsof returns both ends and kill -9 took out the
        # Agent UI backend and any `gaia chat` talking to Lemonade.
        result = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            timeout=5,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
    except FileNotFoundError:
        # lsof is not installed. netstat names the owning process itself.
        netstat_output = subprocess.check_output(
            ["netstat", "-tulpn"], text=True, errors="replace", timeout=5
        )
        return parse_unix_netstat_listeners(netstat_output, port)

    if result.returncode not in (0, 1):
        # 1 is lsof's "no matching sockets"; anything else is a real failure.
        raise subprocess.CalledProcessError(
            result.returncode, "lsof", output=result.stdout, stderr=result.stderr
        )

    listeners: List[Tuple[int, str]] = []
    for entry in result.stdout.split():
        try:
            pid = int(entry.strip())
        except ValueError:
            continue
        if pid > 0:
            listeners.append((pid, process_image_name(pid)))
    return listeners


def terminate_pid(pid: int) -> None:
    """Terminate ``pid`` with the platform's forceful kill."""
    if sys.platform.startswith("win"):
        from gaia.utils.process_tree import taskkill_exe

        subprocess.run(
            [taskkill_exe(), "/PID", str(pid), "/F"], shell=False, check=True, timeout=5
        )
    else:
        subprocess.run(["kill", "-9", str(pid)], shell=False, check=True, timeout=5)


def is_lemonade_process(name: str) -> bool:
    """Whether a process image name identifies a Lemonade Server itself."""
    lowered = (name or "").lower()
    return any(allowed in lowered for allowed in LEMONADE_PROCESS_NAMES)
