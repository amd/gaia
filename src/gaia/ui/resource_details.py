# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the resource strip's detail view adds to the headline figures.

Core kinds, memory pressure and the thermal state are what macOS publishes
without administrator rights, the same sources Activity Monitor reads. GAIA's
own processes are found from this backend: its children, the daemon it records,
the desktop app that says it started it, and the model server listening where
GAIA expects it.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import psutil

from gaia.logger import get_logger

logger = get_logger(__name__)


@dataclass
class CoreGroup:
    """A run of CPU cores of one kind, in the order the OS numbers them."""

    name: str
    count: int


@dataclass
class ProcessGroup:
    """GAIA's processes that do one job, added together."""

    role: str  # "app", "backend", "agent", "tools", "model_server", "model_runtime"
    names: List[str]
    count: int
    cpu_percent: float  # of the whole CPU, as the CPU tile counts it
    memory_bytes: int


# ── macOS: sysctl and the thermal state ──────────────────────────────────────


_LIBC = None


def _libc():
    global _LIBC
    if _LIBC is None:
        _LIBC = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    return _LIBC


def _sysctl(name: str, buf, libc=None) -> int:
    """Fill *buf* from sysctl *name*; returns the bytes written."""
    libc = libc or _libc()
    size = ctypes.c_size_t(ctypes.sizeof(buf))
    if libc.sysctlbyname(name.encode(), ctypes.byref(buf), ctypes.byref(size), None, 0):
        err = ctypes.get_errno()
        raise OSError(err, f"sysctl {name}: {os.strerror(err)}")
    return size.value


def sysctl_int(name: str) -> int:
    value = ctypes.c_int64(0)
    size = _sysctl(name, value)
    # A 4-byte answer fills the low half on the little-endian Macs GAIA runs on.
    return ctypes.c_int32(value.value).value if size == 4 else value.value


def sysctl_str(name: str) -> str:
    buf = ctypes.create_string_buffer(256)
    _sysctl(name, buf)
    return buf.value.decode("utf-8", "replace")


def mac_core_groups(
    read_int: Callable[[str], int] = sysctl_int,
    read_str: Callable[[str], str] = sysctl_str,
) -> List[CoreGroup]:
    """Apple silicon's core kinds, slowest first, which is how macOS numbers CPUs.

    Performance level 0 is the fastest kind and the kernel numbers the slowest
    cluster's cores first. A Mac with one kind has nothing to tell apart.
    """
    try:
        levels = read_int("hw.nperflevels")
    except FileNotFoundError:  # an Intel Mac has no performance levels
        return []
    if levels < 2:
        return []
    groups = [
        CoreGroup(
            read_str(f"hw.perflevel{i}.name"), read_int(f"hw.perflevel{i}.logicalcpu")
        )
        for i in range(levels)
    ]
    return list(reversed(groups))


def core_groups() -> List[CoreGroup]:
    return mac_core_groups() if sys.platform == "darwin" else []


_MAC_PRESSURE = {1: "normal", 2: "warning", 4: "critical"}


def mac_memory_pressure(read_int: Callable[[str], int] = sysctl_int) -> str:
    """macOS's own memory pressure: normal, warning or critical."""
    level = read_int("kern.memorystatus_vm_pressure_level")
    if level not in _MAC_PRESSURE:
        raise ValueError(f"macOS reported an unknown memory pressure level ({level})")
    return _MAC_PRESSURE[level]


_MAC_THERMAL = ("nominal", "fair", "serious", "critical")


class MacThermal:
    """``NSProcessInfo.thermalState``: how hard macOS is holding the Mac back."""

    def __init__(self) -> None:
        objc_path = ctypes.util.find_library("objc")
        foundation = ctypes.util.find_library("Foundation")
        if not objc_path or not foundation:
            raise OSError("the Objective-C runtime or Foundation could not be found")
        ctypes.CDLL(foundation)
        objc = ctypes.CDLL(objc_path)
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        send = ctypes.cast(
            objc.objc_msgSend,
            ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p),
        )
        self._info = send(
            objc.objc_getClass(b"NSProcessInfo"), objc.sel_registerName(b"processInfo")
        )
        if not self._info:
            raise OSError("NSProcessInfo.processInfo returned nothing")
        self._state = objc.sel_registerName(b"thermalState")
        self._send_long = ctypes.cast(
            objc.objc_msgSend,
            ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p),
        )

    def state(self) -> str:
        return thermal_name(self._send_long(self._info, self._state))


def thermal_name(state: int) -> str:
    if not 0 <= state < len(_MAC_THERMAL):
        raise ValueError(f"macOS reported an unknown thermal state ({state})")
    return _MAC_THERMAL[state]


# ── GAIA's own processes ─────────────────────────────────────────────────────

#: How often the set of processes is looked up again; their load is read every sample.
MEMBERS_REFRESH_S = 5.0

_MODEL_SERVER_NAMES = ("lemond", "lemonade")
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def _name(proc: psutil.Process) -> str:
    name = proc.name()
    return name[:-4] if name.lower().endswith(".exe") else name


def local_port(base_url: str) -> Optional[int]:
    """The port of a model server on this PC, or None for one somewhere else."""
    url = urlparse(base_url)
    if url.hostname not in _LOCAL_HOSTS:
        return None
    return url.port or (443 if url.scheme == "https" else 80)


def _listens_on(proc: psutil.Process, port: int) -> bool:
    return any(
        c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port
        for c in proc.net_connections(kind="tcp")
    )


def find_model_server(
    port: int, processes: Optional[Iterable[psutil.Process]] = None
) -> Optional[psutil.Process]:
    """The Lemonade process listening on *port*, if this account can see it."""
    for proc in processes if processes is not None else psutil.process_iter():
        try:
            if not _name(proc).lower().startswith(_MODEL_SERVER_NAMES):
                continue
            if _listens_on(proc, port):
                return proc
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return None


#: The desktop app or launcher that started this backend names itself here.
APP_PID_ENV = "GAIA_APP_PID"


def _is_agent(proc: psutil.Process) -> bool:
    return _name(proc).lower().startswith("gaia-agent")


def _backend_role(proc: psutil.Process) -> str:
    """What a process under the backend is for."""
    if _is_agent(proc):
        return "agent"
    if _is_daemon(proc):
        return "backend"
    return "tools"


def _app_role(proc: psutil.Process) -> str:
    """What a process under the desktop app is for; it starts agents too."""
    return "agent" if _is_agent(proc) else "app"


def app_process(environ=None) -> Optional[psutil.Process]:
    """The desktop app that started this backend, when one says it did."""
    raw = (environ if environ is not None else os.environ).get(APP_PID_ENV, "").strip()
    if not raw.isdigit():
        return None
    try:
        return psutil.Process(int(raw))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None


def _is_daemon(proc: psutil.Process) -> bool:
    return "gaia.daemon" in " ".join(proc.cmdline())


def daemon_process() -> Optional[psutil.Process]:
    """GAIA's daemon, which runs the agents; it is nobody's child."""
    from gaia.daemon.instance import read_instance

    inst = read_instance()
    if inst is None:
        return None
    try:
        proc = psutil.Process(inst.pid)
        # A stale record can name a pid some other program has since been given.
        return proc if _is_daemon(proc) else None
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None


@dataclass
class _Member:
    proc: psutil.Process
    role: str
    name: str = field(default="")


class GaiaProcesses:
    """CPU and memory of GAIA's processes, grouped by what they do."""

    def __init__(
        self,
        base_url: Callable[[], str],
        backend: Optional[psutil.Process] = None,
        clock: Callable[[], float] = time.monotonic,
        cpu_count: Optional[int] = None,
        app: Callable[[], Optional[psutil.Process]] = app_process,
        daemon: Callable[[], Optional[psutil.Process]] = daemon_process,
    ) -> None:
        self._base_url = base_url
        self._backend = backend or psutil.Process()
        self._app = app
        self._daemon = daemon
        self._clock = clock
        self._cpus = cpu_count or psutil.cpu_count() or 1
        self._members: Dict[int, _Member] = {}
        # Processes this account may not measure; counted, and not asked again.
        self._denied: Dict[int, psutil.Process] = {}
        self._refreshed: Optional[float] = None
        self._refresh()

    @property
    def unreadable(self) -> int:
        return len(self._denied)

    def _add(self, found: Dict[int, _Member], proc: psutil.Process, role: str) -> bool:
        pid = proc.pid
        if self._denied.get(pid) == proc:
            return False
        known = self._members.get(pid)
        # The same Process object keeps its CPU baseline between samples.
        if known is not None and known.proc == proc:
            found[pid] = _Member(known.proc, role, known.name)
            return True
        try:
            proc.cpu_percent(None)
            found[pid] = _Member(proc, role, _name(proc))
        except psutil.AccessDenied:
            self._denied[pid] = proc
            return False
        except psutil.NoSuchProcess:
            return False
        return True

    def _tree(self, found: Dict[int, _Member], root: psutil.Process, role) -> None:
        try:
            children = root.children(recursive=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return
        for child in children:
            if child.pid in found:
                continue
            try:
                self._add(found, child, role(child) if callable(role) else role)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

    def _refresh(self) -> None:
        found: Dict[int, _Member] = {}
        self._add(found, self._backend, "backend")
        self._tree(found, self._backend, _backend_role)
        daemon = self._daemon()
        if daemon is not None and (
            daemon.pid in found or self._add(found, daemon, "backend")
        ):
            self._tree(found, daemon, _backend_role)
        app = self._app()
        if app is not None and self._add(found, app, "app"):
            self._tree(found, app, _app_role)
        port = local_port(self._base_url())
        server = find_model_server(port) if port is not None else None
        # GAIA's own server is a child of the backend; it still counts as the server.
        if server is not None and self._add(found, server, "model_server"):
            for member in found.values():
                if self._under(member.proc, server):
                    member.role = "model_runtime"
            self._tree(found, server, "model_runtime")
        self._members = found
        self._denied = {p: d for p, d in self._denied.items() if d.is_running()}
        self._refreshed = self._clock()

    @staticmethod
    def _under(proc: psutil.Process, ancestor: psutil.Process) -> bool:
        try:
            return any(p.pid == ancestor.pid for p in proc.parents())
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False

    def sample(self) -> List[ProcessGroup]:
        groups: Dict[str, ProcessGroup] = {}
        for pid, member in list(self._members.items()):
            try:
                cpu = member.proc.cpu_percent(None) / self._cpus
                rss = member.proc.memory_info().rss
            except psutil.NoSuchProcess:
                del self._members[
                    pid
                ]  # it exited; the next refresh finds what replaced it
                continue
            except psutil.AccessDenied:
                del self._members[pid]
                self._denied[pid] = member.proc
                continue
            group = groups.setdefault(
                member.role, ProcessGroup(member.role, [], 0, 0, 0)
            )
            if member.name not in group.names:
                group.names.append(member.name)
            group.count += 1
            # One CPU can't be more than busy; a first tick on a coarse clock can read so.
            group.cpu_percent += min(100.0, cpu)
            group.memory_bytes += rss
        # After reading: a process found now is first read a whole sample later.
        if self._clock() - (self._refreshed or 0.0) >= MEMBERS_REFRESH_S:
            self._refresh()
        return [groups[role] for role in ROLE_ORDER if role in groups]


ROLE_ORDER: Tuple[str, ...] = (
    "app",
    "backend",
    "agent",
    "tools",
    "model_server",
    "model_runtime",
)
