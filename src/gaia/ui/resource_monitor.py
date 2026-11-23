# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Live CPU, memory, GPU, NPU, disk and network usage for the Agent UI's resource strip.

On Windows the numbers come from the performance counters Task Manager reads,
so the two agree: CPU is ``% Processor Utility`` (not psutil's ``% Processor
Time``, which reads low on a boosting CPU), a GPU or NPU is its busiest engine,
and adapters are told apart through D3DKMT (an NPU is a compute-only adapter),
and network adapters are the connected hardware ones Task Manager lists.
Elsewhere CPU, memory and network come from psutil, AMD GPUs from sysfs, on
Linux an AMD NPU from its ``amdxdna`` driver's busiest column, and on macOS the
GPU from the figures its driver publishes in the I/O Registry, which Activity
Monitor reads too. Disk read and write rates come from psutil everywhere.

One sampler thread runs while someone is watching and stops on its own once
nobody has asked for a while, so a closed strip costs nothing.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import os
import plistlib
import re
import struct
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    Callable,
    Deque,
    Dict,
    Generic,
    Iterable,
    List,
    Optional,
    Tuple,
    TypeVar,
)

import psutil

from gaia.logger import get_logger

from . import resource_details
from .resource_details import CoreGroup, ProcessGroup

logger = get_logger(__name__)

INTERVAL_S = 1.0
HISTORY_LEN = 60
IDLE_STOP_S = 15.0
#: Readings in a row with no data before the monitor says it cannot read.
MAX_MISSED_SAMPLES = 5


class ResourceProbeError(RuntimeError):
    """A counter source could not be opened or read."""


class Unsupported(ResourceProbeError):
    """This PC has the part but no way to read it; retrying won't change that."""


class SampleMissed(ResourceProbeError):
    """A counter had no data for one reading; a busy PC does this now and then."""


@dataclass
class Adapter:
    """One GPU or NPU as the OS reports it."""

    key: str
    name: str
    kind: str  # "gpu" or "npu"


@dataclass
class DeviceSample:
    key: str
    name: str
    kind: str
    percent: float
    memory_used_bytes: Optional[int] = None
    # The memory in use is part of the PC's own memory, as on Apple silicon.
    memory_shared: bool = False


@dataclass
class NetworkSample:
    key: str
    name: str
    description: str
    kind: str  # "ethernet", "wifi" or "network"
    send_bps: float
    recv_bps: float


@dataclass
class DiskSample:
    """Bytes per second read from and written to every disk together."""

    read_bytes_per_s: float
    write_bytes_per_s: float


@dataclass
class Sample:
    cpu_percent: float
    cpu_ghz: Optional[float]
    memory_used_bytes: int
    memory_total_bytes: int
    devices: List[DeviceSample] = field(default_factory=list)
    networks: List[NetworkSample] = field(default_factory=list)
    disk: Optional[DiskSample] = None
    disk_error: Optional[str] = None
    # Load per logical core, in the OS's order, and the kinds they come in.
    cpu_cores: List[float] = field(default_factory=list)
    core_groups: List[CoreGroup] = field(default_factory=list)
    swap_used_bytes: Optional[int] = None
    swap_total_bytes: Optional[int] = None
    # macOS only: its memory pressure and thermal state; None where the OS has neither.
    memory_pressure: Optional[str] = None
    thermal: Optional[str] = None
    gaia: List[ProcessGroup] = field(default_factory=list)
    # GAIA processes this account may not measure, so the totals leave them out.
    gaia_unreadable: int = 0
    # Why a detail can't be read, by name: "cores", "swap", "pressure", "thermal", "gaia".
    detail_errors: Dict[str, str] = field(default_factory=dict)
    # Why GPUs/NPUs or networks can't be read, when only that part failed.
    devices_error: Optional[str] = None
    networks_error: Optional[str] = None
    # Linux reads NPUs on their own, so they can fail apart from the GPUs.
    npus_error: Optional[str] = None


T = TypeVar("T")

# What breaking GPU or network reads raise: a failed counter or API call, an
# unreadable file, a Windows export missing from an older build, or data in a
# shape the reader doesn't know.
_PART_ERRORS = (
    ResourceProbeError,
    OSError,
    AttributeError,
    ValueError,
    TypeError,
    psutil.Error,
)


class OptionalPart(Generic[T]):
    """A GPU or network reading that can fail on its own.

    CPU and memory still show when it does. A failed read is skipped and the
    part reopens on the next poll; only ``MAX_FAILURES`` failures in a row
    turn it off and report why, until the sampler restarts.
    """

    # Windows can fail one GPU counter read when a new process starts.
    MAX_FAILURES = 3

    def __init__(
        self,
        what: str,
        start: Callable[[], T],
        close: Callable[[T], None] = lambda _: None,
    ) -> None:
        self.what = what
        self.error: Optional[str] = None
        self._state: Optional[T] = None
        self._start = start
        self._close = close
        self._failures = 0
        self._open()

    def _open(self) -> None:
        try:
            self._state = self._start()
        except _PART_ERRORS as e:
            self._failed(e)

    def read(self, fn: Callable[[T], list]) -> list:
        if self._state is None:
            if self.error is not None:
                return []
            self._open()
            if self._state is None:
                return []
        try:
            out = fn(self._state)
        except _PART_ERRORS as e:
            self.close()
            self._failed(e)
            return []
        self._failures = 0
        return out

    def _failed(self, e: Exception) -> None:
        if isinstance(e, Unsupported):
            self.error = str(e)
            logger.info("Resource monitor: %s usage is not readable: %s", self.what, e)
            return
        self._failures += 1
        if self._failures < self.MAX_FAILURES:
            logger.warning(
                "Resource monitor: %s read failed (%d of %d in a row), "
                "retrying on the next poll: %s",
                self.what,
                self._failures,
                self.MAX_FAILURES,
                e,
            )
            return
        self.error = str(e) or type(e).__name__
        logger.error(
            "Resource monitor: %s usage unavailable after %d failed reads in a "
            "row, giving up until the resource monitor restarts: %s",
            self.what,
            self._failures,
            e,
            exc_info=True,
        )

    def close(self) -> None:
        if self._state is not None:
            state, self._state = self._state, None
            self._close(state)


# key -> (name, description, kind, bytes sent, bytes received)
NetCounters = Dict[str, Tuple[str, str, str, int, int]]


class NetworkRates:
    """Turns running byte counters into bits per second between two reads."""

    def __init__(
        self,
        read: Callable[[], NetCounters],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._read = read
        self._clock = clock
        self._prev = read()
        self._prev_t = clock()

    def sample(self) -> List[NetworkSample]:
        now, t = self._read(), self._clock()
        elapsed = t - self._prev_t
        out = []
        for key, (name, desc, kind, sent, recv) in now.items():
            before = self._prev.get(key)
            if before is None or elapsed <= 0:
                send_bps = recv_bps = 0.0  # just connected: no baseline yet
            else:
                # A counter that went backwards was reset; that interval reads as 0.
                send_bps = max(0, sent - before[3]) * 8 / elapsed
                recv_bps = max(0, recv - before[4]) * 8 / elapsed
            out.append(NetworkSample(key, name, desc, kind, send_bps, recv_bps))
        self._prev, self._prev_t = now, t
        return out


_SYS_BLOCK = Path("/sys/block")


def psutil_disk_bytes(sys_block: Path = _SYS_BLOCK) -> Tuple[int, int]:
    """Bytes read and written so far, over every physical disk.

    Linux also counts device-mapper, RAID, loop and zram devices, which repeat
    the traffic of the disks under them; only devices backed by hardware count.
    """
    disks = psutil.disk_io_counters(perdisk=True)
    if not disks:
        raise ResourceProbeError("This PC reports no disk counters")
    if sys_block.is_dir():
        disks = {
            n: io for n, io in disks.items() if (sys_block / n / "device").exists()
        }
        if not disks:
            raise ResourceProbeError("Linux lists no hardware disk in /sys/block")
    return (
        sum(io.read_bytes for io in disks.values()),
        sum(io.write_bytes for io in disks.values()),
    )


class DiskRates:
    """Turns running disk byte counters into bytes per second between two reads."""

    def __init__(
        self,
        read: Callable[[], Tuple[int, int]] = psutil_disk_bytes,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._read = read
        self._clock = clock
        self._prev = read()
        self._prev_t = clock()

    def sample(self) -> DiskSample:
        now, t = self._read(), self._clock()
        elapsed = t - self._prev_t
        if elapsed <= 0:
            rates = (0.0, 0.0)
        else:
            # A counter that went backwards was reset; count from zero.
            rates = tuple(max(0, n - p) / elapsed for n, p in zip(now, self._prev))
        self._prev, self._prev_t = now, t
        return DiskSample(*rates)


def _disk_part() -> "OptionalPart":
    return OptionalPart("disk", DiskRates)


_ENGINE_RE = re.compile(
    r"^pid_\d+_luid_(0x[0-9a-fA-F]+_0x[0-9a-fA-F]+)_phys_(\d+)_eng_(\d+)_engtype_"
)
_ADAPTER_MEM_RE = re.compile(r"^luid_(0x[0-9a-fA-F]+_0x[0-9a-fA-F]+)_phys_\d+$")


def busiest_engine(samples: Iterable[Tuple[str, float]]) -> Dict[str, float]:
    """Per-adapter load the way Task Manager shows it: its busiest engine.

    ``GPU Engine`` instances are per process; each engine's load is the sum
    over processes, and the adapter's load is the highest engine.
    """
    engines: Dict[Tuple[str, str, str], float] = {}
    for instance, value in samples:
        m = _ENGINE_RE.match(instance)
        if not m:
            continue
        key = (m.group(1).lower(), m.group(2), m.group(3))
        engines[key] = engines.get(key, 0.0) + value
    adapters: Dict[str, float] = {}
    for (luid, _, _), load in engines.items():
        adapters[luid] = min(100.0, max(adapters.get(luid, 0.0), load))
    return adapters


def adapter_memory(
    dedicated: Iterable[Tuple[str, float]], shared: Iterable[Tuple[str, float]]
) -> Dict[str, int]:
    """Dedicated plus shared memory in use per adapter, as Task Manager adds them."""
    used: Dict[str, int] = {}
    for instance, value in list(dedicated) + list(shared):
        m = _ADAPTER_MEM_RE.match(instance)
        if m:
            luid = m.group(1).lower()
            used[luid] = used.get(luid, 0) + int(value)
    return used


# ── Windows: PDH counters and D3DKMT adapters ────────────────────────────────

# Win32 integer widths, spelled out so the module imports on every OS; only
# Windows ever calls into these.
_DWORD = _UINT = _ULONG = ctypes.c_uint32
_LONG = _BOOL = ctypes.c_int32
_HANDLE = ctypes.c_void_p

_PDH_FMT_DOUBLE = 0x00000200
_PDH_FMT_NOCAP100 = 0x00008000
_PDH_MORE_DATA = 0x800007D2
# PDH_CSTATUS_NO_INSTANCE, PDH_NO_DATA: a wildcard that matches nothing yet.
_PDH_NOTHING_RUNNING = (0x800007D1, 0x800007D5)
_PDH_CSTATUS_VALID = (0, 1)  # VALID_DATA, NEW_DATA


class _PdhValue(ctypes.Structure):
    _fields_ = [("CStatus", _DWORD), ("doubleValue", ctypes.c_double)]


class _PdhItem(ctypes.Structure):
    _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", _PdhValue)]


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", _DWORD), ("HighPart", _LONG)]


class _AdapterInfo(ctypes.Structure):
    _fields_ = [
        ("hAdapter", _UINT),
        ("AdapterLuid", _LUID),
        ("NumOfSources", _ULONG),
        ("bPrecisePresentRegionsPreferred", _BOOL),
    ]


class _EnumAdapters3(ctypes.Structure):
    _fields_ = [
        ("Filter", ctypes.c_uint64),
        ("NumAdapters", _UINT),
        ("pAdapters", ctypes.POINTER(_AdapterInfo)),
    ]


class _QueryAdapterInfo(ctypes.Structure):
    _fields_ = [
        ("hAdapter", _UINT),
        ("Type", ctypes.c_int),
        ("pPrivateDriverData", ctypes.c_void_p),
        ("PrivateDriverDataSize", _UINT),
    ]


class _MibIfRow2(ctypes.Structure):
    _fields_ = [
        ("InterfaceLuid", ctypes.c_uint64),
        ("InterfaceIndex", _ULONG),
        ("InterfaceGuid", ctypes.c_ubyte * 16),
        ("Alias", ctypes.c_wchar * 257),
        ("Description", ctypes.c_wchar * 257),
        ("PhysicalAddressLength", _ULONG),
        ("PhysicalAddress", ctypes.c_ubyte * 32),
        ("PermanentPhysicalAddress", ctypes.c_ubyte * 32),
        ("Mtu", _ULONG),
        ("Type", _ULONG),
        ("TunnelType", ctypes.c_int),
        ("MediaType", ctypes.c_int),
        ("PhysicalMediumType", ctypes.c_int),
        ("AccessType", ctypes.c_int),
        ("DirectionType", ctypes.c_int),
        ("InterfaceAndOperStatusFlags", ctypes.c_ubyte),
        ("OperStatus", ctypes.c_int),
        ("AdminStatus", ctypes.c_int),
        ("MediaConnectState", ctypes.c_int),
        ("NetworkGuid", ctypes.c_ubyte * 16),
        ("ConnectionType", ctypes.c_int),
        ("TransmitLinkSpeed", ctypes.c_uint64),
        ("ReceiveLinkSpeed", ctypes.c_uint64),
        ("InOctets", ctypes.c_uint64),
        ("_in_counters", ctypes.c_uint64 * 8),
        ("OutOctets", ctypes.c_uint64),
        ("_out_counters", ctypes.c_uint64 * 8),
    ]


_IF_HARDWARE = 1 << 0
_IF_FILTER = 1 << 1
_IF_OPER_UP = 1
_IF_KINDS = {6: "ethernet", 71: "wifi"}  # IF_TYPE_ETHERNET_CSMACD, IEEE80211

# NPUs are compute-only adapters, which only EnumAdapters3 lists.
_ENUM_INCLUDE_COMPUTE_ONLY = 1
_KMTQAITYPE_ADAPTERTYPE = 15
_KMTQAITYPE_DRIVER_DESCRIPTION = 65
# D3DKMT_ADAPTERTYPE bit positions.
_RENDER_SUPPORTED = 1 << 0
_SOFTWARE_DEVICE = 1 << 2
_COMPUTE_ONLY = 1 << 11


def _luid_key(luid) -> str:
    return f"0x{luid.HighPart & 0xFFFFFFFF:08x}_0x{luid.LowPart:08x}"


def windows_adapters() -> List[Adapter]:
    """Hardware GPUs and NPUs, keyed by the LUID the counters use."""
    gdi = ctypes.WinDLL("gdi32")
    enum = _EnumAdapters3(Filter=_ENUM_INCLUDE_COMPUTE_ONLY)
    _check_nt(gdi.D3DKMTEnumAdapters3(ctypes.byref(enum)), "D3DKMTEnumAdapters3")
    infos = (_AdapterInfo * enum.NumAdapters)()
    enum = _EnumAdapters3(
        Filter=_ENUM_INCLUDE_COMPUTE_ONLY,
        NumAdapters=enum.NumAdapters,
        pAdapters=infos,
    )
    _check_nt(gdi.D3DKMTEnumAdapters3(ctypes.byref(enum)), "D3DKMTEnumAdapters3")

    opened = infos[: enum.NumAdapters]
    try:
        return [a for a in (_describe(gdi, info) for info in opened) if a]
    finally:
        for info in opened:
            gdi.D3DKMTCloseAdapter(ctypes.byref(_UINT(info.hAdapter)))


def _describe(gdi, info) -> Optional[Adapter]:
    flags = _UINT(0)
    _query_adapter(gdi, info.hAdapter, _KMTQAITYPE_ADAPTERTYPE, flags)
    bits = flags.value
    if bits & _SOFTWARE_DEVICE:
        return None
    if bits & _COMPUTE_ONLY:
        kind = "npu"
    elif bits & _RENDER_SUPPORTED:
        kind = "gpu"
    else:
        return None
    name = (ctypes.c_wchar * 4096)()
    _query_adapter(gdi, info.hAdapter, _KMTQAITYPE_DRIVER_DESCRIPTION, name)
    return Adapter(key=_luid_key(info.AdapterLuid), name=name.value.strip(), kind=kind)


def _check_nt(status: int, what: str) -> None:
    if status != 0:
        raise ResourceProbeError(f"{what} failed (0x{status & 0xFFFFFFFF:08x})")


def _query_adapter(gdi, handle: int, kind: int, out) -> None:
    query = _QueryAdapterInfo(
        hAdapter=handle,
        Type=kind,
        pPrivateDriverData=ctypes.cast(ctypes.byref(out), ctypes.c_void_p),
        PrivateDriverDataSize=ctypes.sizeof(out),
    )
    _check_nt(
        gdi.D3DKMTQueryAdapterInfo(ctypes.byref(query)),
        f"D3DKMTQueryAdapterInfo type {kind}",
    )


def windows_networks() -> NetCounters:
    """Connected hardware network adapters, as Task Manager lists them.

    Hyper-V switches, WSL, VPN tunnels and per-adapter filter layers are
    software interfaces, so the hardware flag leaves them out.
    """
    iphlp = ctypes.WinDLL("iphlpapi")
    table = ctypes.c_void_p()
    _check_nt(iphlp.GetIfTable2(ctypes.byref(table)), "GetIfTable2")
    try:
        count = ctypes.c_ulong.from_address(table.value).value
        # MIB_IF_TABLE2: a ULONG count, then rows aligned to 8 bytes.
        rows = (_MibIfRow2 * count).from_address(table.value + 8)
        out: NetCounters = {}
        for row in rows:
            flags = row.InterfaceAndOperStatusFlags
            if not flags & _IF_HARDWARE or flags & _IF_FILTER:
                continue
            if row.OperStatus != _IF_OPER_UP:
                continue
            out[f"net_{row.InterfaceLuid:016x}"] = (
                row.Alias,
                row.Description,
                _IF_KINDS.get(row.Type, "network"),
                row.OutOctets,
                row.InOctets,
            )
        return out
    finally:
        iphlp.FreeMibTable(table)


class _PdhQuery:
    """A PDH query with named counters, read as single values or instance arrays."""

    def __init__(self, paths: Dict[str, str]):
        self._pdh = ctypes.WinDLL("pdh")
        self._query = _HANDLE()
        self._check(
            self._pdh.PdhOpenQueryW(None, None, ctypes.byref(self._query)),
            "PdhOpenQuery",
        )
        self._counters: Dict[str, _HANDLE] = {}
        try:
            for name, path in paths.items():
                handle = _HANDLE()
                self._check(
                    self._pdh.PdhAddEnglishCounterW(
                        self._query, path, None, ctypes.byref(handle)
                    ),
                    f"PdhAddEnglishCounter {path}",
                )
                self._counters[name] = handle
        except ResourceProbeError:
            self.close()
            raise

    @staticmethod
    def _check(status: int, what: str) -> None:
        if status != 0:
            raise ResourceProbeError(f"{what} failed (0x{status & 0xFFFFFFFF:08x})")

    def collect(self) -> None:
        self._check(self._pdh.PdhCollectQueryData(self._query), "PdhCollectQueryData")

    def value(self, name: str) -> Optional[float]:
        out = _PdhValue()
        status = self._pdh.PdhGetFormattedCounterValue(
            self._counters[name],
            _PDH_FMT_DOUBLE | _PDH_FMT_NOCAP100,
            None,
            ctypes.byref(out),
        )
        if status != 0 or out.CStatus not in _PDH_CSTATUS_VALID:
            return None
        return out.doubleValue

    def array(self, name: str) -> List[Tuple[str, float]]:
        size = _DWORD(0)
        count = _DWORD(0)
        fmt = _PDH_FMT_DOUBLE | _PDH_FMT_NOCAP100
        handle = self._counters[name]
        status = self._pdh.PdhGetFormattedCounterArrayW(
            handle, fmt, ctypes.byref(size), ctypes.byref(count), None
        )
        status &= 0xFFFFFFFF
        if status == 0 or status in _PDH_NOTHING_RUNNING:
            # No process is using any engine right now.
            return []
        if status != _PDH_MORE_DATA:
            self._check(status, f"PdhGetFormattedCounterArray {name}")
        buf = ctypes.create_string_buffer(size.value)
        self._check(
            self._pdh.PdhGetFormattedCounterArrayW(
                handle, fmt, ctypes.byref(size), ctypes.byref(count), buf
            ),
            f"PdhGetFormattedCounterArray {name}",
        )
        items = ctypes.cast(buf, ctypes.POINTER(_PdhItem))
        return [
            (items[i].szName, items[i].FmtValue.doubleValue)
            for i in range(count.value)
            if items[i].FmtValue.CStatus in _PDH_CSTATUS_VALID
        ]

    def close(self) -> None:
        self._pdh.PdhCloseQuery(self._query)


def _collected(paths: Dict[str, str]) -> _PdhQuery:
    query = _PdhQuery(paths)
    try:
        query.collect()
    except ResourceProbeError:
        query.close()
        raise
    return query


def _open_windows_gpus() -> Tuple[List[Adapter], _PdhQuery]:
    adapters = windows_adapters()
    query = _collected(
        {
            "engine": r"\GPU Engine(*)\Utilization Percentage",
            "dedicated": r"\GPU Adapter Memory(*)\Dedicated Usage",
            "shared": r"\GPU Adapter Memory(*)\Shared Usage",
        }
    )
    return adapters, query


def _read_windows_gpus(state: Tuple[List[Adapter], _PdhQuery]) -> List[DeviceSample]:
    adapters, query = state
    query.collect()
    loads = busiest_engine(query.array("engine"))
    mem = adapter_memory(query.array("dedicated"), query.array("shared"))
    return [
        DeviceSample(
            key=a.key,
            name=a.name,
            kind=a.kind,
            percent=loads.get(a.key, 0.0),
            memory_used_bytes=mem.get(a.key),
        )
        for a in adapters
    ]


class WindowsProbe:
    """CPU and memory must read; GPUs and networks may fail on their own
    (a VM, Remote Desktop, or a PC with no GPU driver has no GPU counters)."""

    def __init__(
        self,
        open_gpus: Callable[[], Tuple[List[Adapter], _PdhQuery]] = _open_windows_gpus,
        read_networks: Callable[[], NetCounters] = windows_networks,
    ) -> None:
        self._query = _collected(
            {
                "cpu": r"\Processor Information(_Total)\% Processor Utility",
                "perf": r"\Processor Information(_Total)\% Processor Performance",
                "freq": r"\Processor Information(_Total)\Processor Frequency",
            }
        )
        self._gpus: OptionalPart = OptionalPart(
            "GPU and NPU", open_gpus, close=lambda state: state[1].close()
        )
        self._net: OptionalPart = OptionalPart(
            "network", lambda: NetworkRates(read_networks)
        )
        self._disk = _disk_part()
        self._details = HostDetails(WindowsCores)

    def sample(self) -> Sample:
        self._query.collect()
        cpu = self._query.value("cpu")
        if cpu is None:
            raise SampleMissed("CPU utility counter returned no data")
        perf = self._query.value("perf")
        freq_mhz = self._query.value("freq")
        ghz = perf * freq_mhz / 100 / 1000 if perf is not None and freq_mhz else None
        devices = self._gpus.read(_read_windows_gpus)
        networks = self._net.read(lambda rates: rates.sample())
        disks = self._disk.read(lambda rates: [rates.sample()])
        vm = psutil.virtual_memory()
        return self._details.fill(self._sample(cpu, ghz, devices, networks, disks, vm))

    def _sample(self, cpu, ghz, devices, networks, disks, vm) -> Sample:
        return Sample(
            cpu_percent=min(100.0, cpu),
            cpu_ghz=ghz,
            memory_used_bytes=vm.total - vm.available,
            memory_total_bytes=vm.total,
            devices=devices,
            networks=networks,
            disk=disks[0] if disks else None,
            disk_error=self._disk.error,
            devices_error=self._gpus.error,
            networks_error=self._net.error,
        )

    def close(self) -> None:
        self._details.close()
        self._gpus.close()
        self._query.close()


# ── Linux / macOS: psutil, plus AMD GPUs through sysfs ───────────────────────

_DRM = Path("/sys/class/drm")


def _read_int(path: Path) -> Optional[int]:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _runtime_status(dev: Path) -> Optional[str]:
    try:
        return (dev / "power" / "runtime_status").read_text().strip()
    except OSError:
        return None


def _runtime_suspended(dev: Path) -> bool:
    return _runtime_status(dev) == "suspended"


def sysfs_gpus(root: Path = _DRM) -> List[Tuple[Path, str]]:
    """AMD GPU device dirs that report a busy percentage."""
    found = []
    for card in sorted(root.glob("card[0-9]*")):
        if "-" in card.name:  # connectors such as card0-DP-1
            continue
        dev = card / "device"
        if not (dev / "gpu_busy_percent").exists():
            continue
        name = ""
        try:
            name = (dev / "product_name").read_text().strip()
        except OSError:
            pass
        found.append((dev, name or f"AMD GPU ({card.name})"))
    return found


_SYS_NET = Path("/sys/class/net")


def posix_networks(sys_net: Path = _SYS_NET) -> NetCounters:
    """Network interfaces that are up and backed by hardware.

    Linux marks hardware with a ``device`` link in sysfs, which leaves out
    bridges, Docker and VPN interfaces. macOS has no such marker, so there
    the ``en`` interfaces (Ethernet and Wi-Fi) stand in for the hardware.
    """
    stats = psutil.net_if_stats()
    counters = psutil.net_io_counters(pernic=True)
    on_linux = sys_net.is_dir()
    out: NetCounters = {}
    for name, st in stats.items():
        io = counters.get(name)
        if not st.isup or io is None:
            continue
        if on_linux:
            if not (sys_net / name / "device").exists():
                continue
            kind = "wifi" if (sys_net / name / "wireless").exists() else "ethernet"
        elif name.startswith("en"):
            kind = "network"
        else:
            continue
        out[f"net_{name}"] = (name, name, kind, io.bytes_sent, io.bytes_recv)
    return out


def _read_sysfs_gpus(gpus: List[Tuple[Path, str]]) -> List[DeviceSample]:
    devices = []
    for dev, name in gpus:
        if _runtime_suspended(dev):
            # Reading a suspended GPU would wake it, or fail on newer kernels.
            devices.append(DeviceSample(str(dev), name, "gpu", 0.0))
            continue
        busy = _read_int(dev / "gpu_busy_percent")
        if busy is None:
            raise ResourceProbeError(f"Could not read {dev / 'gpu_busy_percent'}")
        vram = _read_int(dev / "mem_info_vram_used")
        gtt = _read_int(dev / "mem_info_gtt_used")
        used = None if vram is None and gtt is None else (vram or 0) + (gtt or 0)
        devices.append(
            DeviceSample(str(dev), name, "gpu", float(busy), memory_used_bytes=used)
        )
    return devices


def unreadable_gpus(root: Path = _DRM) -> List[str]:
    """Graphics cards Linux lists that publish no busy percentage (not AMD's)."""
    return [
        card.name
        for card in sorted(root.glob("card[0-9]*"))
        if "-" not in card.name
        and (card / "device").is_dir()
        and not (card / "device" / "gpu_busy_percent").exists()
    ]


class SysfsGpus:
    """AMD GPUs on Linux; says so when the only GPUs here are ones it can't read."""

    def __init__(self, root: Path = _DRM) -> None:
        self._gpus = sysfs_gpus(root)
        if not self._gpus:
            other = unreadable_gpus(root)
            if other:
                raise Unsupported(
                    f"The GPU driver for {', '.join(other)} doesn't publish usage; "
                    "GAIA reads it for AMD GPUs (the amdgpu driver's "
                    "gpu_busy_percent)"
                )

    def sample(self) -> List[DeviceSample]:
        return _read_sysfs_gpus(self._gpus)

    def close(self) -> None:
        pass


# ── macOS: GPUs through the I/O Registry ─────────────────────────────────────

_CF_UTF8 = 0x08000100  # kCFStringEncodingUTF8
_CF_PLIST_BINARY = 200  # kCFPropertyListBinaryFormat_v1_0
# kIORegistryIterateRecursively | kIORegistryIterateParents
_IOREG_SELF_AND_PARENTS = 0x1 | 0x2
_MAC_GPU_LOAD = "Device Utilization %"
_MAC_GPU_MEMORY = "In use system memory"


def mac_gpu_samples(entries: List[Tuple[str, object, object]]) -> List[DeviceSample]:
    """``(registry id, model, PerformanceStatistics)`` per accelerator, as samples.

    A GPU whose driver publishes no load is left out while another one does;
    when none does, the error names them. Memory is shown for Apple GPUs only:
    elsewhere the driver's figure is system memory, not the card's own.
    """
    if not entries:
        raise Unsupported("macOS lists no GPU in its I/O Registry")
    devices, silent = [], []
    for key, model, stats in entries:
        if isinstance(model, bytes):  # Intel Macs store the name as C-string data
            model = model.split(b"\0", 1)[0].decode("utf-8", "replace")
        name = str(model or "GPU").strip()
        load = stats.get(_MAC_GPU_LOAD) if isinstance(stats, dict) else None
        if isinstance(load, bool) or not isinstance(load, (int, float)):
            silent.append(name)
            continue
        used = stats.get(_MAC_GPU_MEMORY)
        shares_memory = name.startswith("Apple")
        devices.append(
            DeviceSample(
                key=key,
                name=name,
                kind="gpu",
                percent=float(min(100, max(0, load))),
                memory_used_bytes=(
                    int(used) if shares_memory and isinstance(used, int) else None
                ),
                memory_shared=shares_memory,
            )
        )
    if not devices:
        raise ResourceProbeError(
            f"The GPU driver for {', '.join(silent)} doesn't publish "
            f"'{_MAC_GPU_LOAD}' in its PerformanceStatistics"
        )
    return devices


class MacGpus:
    """Each GPU's load and memory, from its ``IOAccelerator`` registry entry."""

    def __init__(self) -> None:
        io_path = ctypes.util.find_library("IOKit")
        cf_path = ctypes.util.find_library("CoreFoundation")
        if not io_path or not cf_path:
            raise ResourceProbeError("IOKit or CoreFoundation could not be found")
        io, cf = ctypes.CDLL(io_path), ctypes.CDLL(cf_path)
        ptr, u32 = ctypes.c_void_p, ctypes.c_uint32
        io.IOServiceMatching.restype = ptr
        io.IOServiceMatching.argtypes = [ctypes.c_char_p]
        io.IOServiceGetMatchingServices.argtypes = [u32, ptr, ctypes.POINTER(u32)]
        io.IOIteratorNext.restype = u32
        io.IOIteratorNext.argtypes = [u32]
        io.IOObjectRelease.argtypes = [u32]
        io.IORegistryEntryGetRegistryEntryID.argtypes = [
            u32,
            ctypes.POINTER(ctypes.c_uint64),
        ]
        io.IORegistryEntrySearchCFProperty.restype = ptr
        io.IORegistryEntrySearchCFProperty.argtypes = [
            u32,
            ctypes.c_char_p,
            ptr,
            ptr,
            u32,
        ]
        cf.CFStringCreateWithCString.restype = ptr
        cf.CFStringCreateWithCString.argtypes = [ptr, ctypes.c_char_p, u32]
        cf.CFPropertyListCreateData.restype = ptr
        cf.CFPropertyListCreateData.argtypes = [
            ptr,
            ptr,
            ctypes.c_long,
            ctypes.c_ulong,
            ptr,
        ]
        cf.CFDataGetLength.restype = ctypes.c_long
        cf.CFDataGetLength.argtypes = [ptr]
        cf.CFDataGetBytePtr.restype = ptr
        cf.CFDataGetBytePtr.argtypes = [ptr]
        cf.CFRelease.argtypes = [ptr]
        self._io, self._cf = io, cf

    def _property(self, entry: int, name: str):
        """One registry property as Python data, or None when the entry lacks it."""
        cf = self._cf
        key = cf.CFStringCreateWithCString(None, name.encode(), _CF_UTF8)
        try:
            # Parents too: an Intel Mac names the GPU on the PCI device above it.
            value = self._io.IORegistryEntrySearchCFProperty(
                entry, b"IOService", key, None, _IOREG_SELF_AND_PARENTS
            )
        finally:
            cf.CFRelease(key)
        if not value:
            return None
        try:
            data = cf.CFPropertyListCreateData(None, value, _CF_PLIST_BINARY, 0, None)
        finally:
            cf.CFRelease(value)
        if not data:
            return None
        try:
            raw = ctypes.string_at(cf.CFDataGetBytePtr(data), cf.CFDataGetLength(data))
        finally:
            cf.CFRelease(data)
        return plistlib.loads(raw)

    def entries(self) -> List[Tuple[str, object, object]]:
        io = self._io
        iterator = ctypes.c_uint32(0)
        # IOServiceGetMatchingServices consumes the matching dictionary.
        status = io.IOServiceGetMatchingServices(
            0, io.IOServiceMatching(b"IOAccelerator"), ctypes.byref(iterator)
        )
        if status != 0:
            raise ResourceProbeError(
                f"IOServiceGetMatchingServices failed (0x{status & 0xFFFFFFFF:08x})"
            )
        found = []
        try:
            while True:
                entry = io.IOIteratorNext(iterator.value)
                if not entry:
                    break
                try:
                    entry_id = ctypes.c_uint64(0)
                    io.IORegistryEntryGetRegistryEntryID(entry, ctypes.byref(entry_id))
                    found.append(
                        (
                            f"gpu_{entry_id.value:x}",
                            self._property(entry, "model"),
                            self._property(entry, "PerformanceStatistics"),
                        )
                    )
                finally:
                    io.IOObjectRelease(entry)
        finally:
            io.IOObjectRelease(iterator.value)
        return found

    def sample(self) -> List[DeviceSample]:
        return mac_gpu_samples(self.entries())

    def close(self) -> None:
        pass


# ── Linux: AMD NPUs through the amdxdna driver ───────────────────────────────

# From the kernel's include/uapi/drm/amdxdna_accel.h.
_DRM_COMMAND_BASE = 0x40
_DRM_AMDXDNA_GET_INFO = 7
_DRM_AMDXDNA_QUERY_SENSORS = 4
_SENSOR_COLUMN_UTILIZATION = 1
_GET_INFO = struct.Struct("<IIQ")  # param, buffer_size, buffer
# label, input, max, average, highest, status, units, unitm, type, pad
_SENSOR = struct.Struct("<64s4I64s16sbB6x")
_MAX_SENSORS = 9  # total power, then at most 8 columns
_AMDXDNA_AUTOSUSPEND_MS = 5000  # AMDXDNA_AUTOSUSPEND_DELAY in amdxdna_pm.c
_IOCTL_GET_INFO = (
    (3 << 30)  # read and write
    | (_GET_INFO.size << 16)
    | (ord("d") << 8)
    | (_DRM_COMMAND_BASE + _DRM_AMDXDNA_GET_INFO)
)
_NO_USAGE = (
    "its driver reports usage only on Linux 7.1 or later, with the AMD PMF "
    "driver loaded"
)


def linux_npus(root: Path = Path("/")) -> List[Tuple[str, Path, Path]]:
    """``(accel name, PCI device dir, /dev node)`` for each NPU on ``amdxdna``."""
    from gaia.llm.npu_linux import bound_devices

    return [
        (name, dev, root / "dev" / "accel" / name) for name, dev in bound_devices(root)
    ]


def _open_npu(node: Path) -> int:
    try:
        return os.open(node, os.O_RDWR | getattr(os, "O_CLOEXEC", 0))
    except PermissionError as e:
        from gaia.llm.npu_linux import access_problem

        problem = access_problem(node)
        raise ResourceProbeError(f"{problem.title} {problem.fix}") from e
    except OSError as e:
        raise ResourceProbeError(f"Can't open {node}: {e.strerror or e}") from e


def amdxdna_busy_percent(fd: int) -> float:
    """The NPU's busiest column, from the driver's sensor query."""
    import fcntl  # POSIX only; the module still imports on Windows

    buf = ctypes.create_string_buffer(_SENSOR.size * _MAX_SENSORS)
    arg = bytearray(
        _GET_INFO.pack(_DRM_AMDXDNA_QUERY_SENSORS, len(buf), ctypes.addressof(buf))
    )
    try:
        fcntl.ioctl(fd, _IOCTL_GET_INFO, arg, True)
    except OSError as e:
        # ENODEV is amd_pmf not running; the others are a kernel without the query.
        if e.errno in (errno.EOPNOTSUPP, errno.EINVAL, errno.ENOTTY, errno.ENODEV):
            raise ResourceProbeError(_NO_USAGE) from e
        raise ResourceProbeError(
            f"The NPU driver couldn't report usage: {e.strerror or e}"
        ) from e
    _, size, _ = _GET_INFO.unpack(arg)
    columns = [
        fields[1]
        for off in range(0, min(size, len(buf)) - _SENSOR.size + 1, _SENSOR.size)
        for fields in [_SENSOR.unpack_from(buf, off)]
        if fields[8] == _SENSOR_COLUMN_UTILIZATION
    ]
    if not columns:
        raise ResourceProbeError(_NO_USAGE)
    return float(min(100, max(columns)))


def _autosuspend_s(dev: Path) -> float:
    # amdxdna's own default when sysfs doesn't say; negative means it never autosuspends.
    ms = _read_int(dev / "power" / "autosuspend_delay_ms")
    return max(0, _AMDXDNA_AUTOSUSPEND_MS if ms is None else ms) / 1000


def _settle_s(dev: Path) -> float:
    # The kernel may fire the timer up to a quarter late, and suspending takes a moment.
    return _autosuspend_s(dev) * 1.5 + 1.0


def _npu_asleep(dev: Path) -> bool:
    return _runtime_status(dev) in ("suspended", "suspending")


@dataclass
class _Npu:
    name: str
    dev: Path
    fd: int
    # How long after a query the NPU may stay awake only because of it.
    settle_s: float
    last_query: Optional[float] = None
    last_percent: float = 0.0


class AmdxdnaNpus:
    """Each NPU's busiest column, read through its /dev node.

    Every query wakes the NPU and restarts its autosuspend timer, so a query
    each second would keep an idle NPU awake. An idle one is asked again only
    once that timer has surely run out: asleep by then, it reads 0 and stays
    asleep; still awake, something else holds it and it is safe to ask. Work
    that starts during that wait shows up to the wait late.
    """

    def __init__(
        self,
        found: List[Tuple[str, Path, Path]],
        open_node: Callable[[Path], int] = _open_npu,
        busy: Callable[[int], float] = amdxdna_busy_percent,
        close_fd: Callable[[int], None] = os.close,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._busy = busy
        self._close_fd = close_fd
        self._clock = clock
        self._npus: List[_Npu] = []
        try:
            for name, dev, node in found:
                npu = _Npu(name, dev, open_node(node), _settle_s(dev))
                self._npus.append(npu)
                # Asked once even if asleep: one wake per strip opening, so the
                # tile never shows a reading this driver can't give.
                self._query(npu)
        except BaseException:
            self.close()
            raise

    def _query(self, npu: _Npu) -> float:
        npu.last_percent = self._busy(npu.fd)
        npu.last_query = self._clock()
        return npu.last_percent

    def _read(self, npu: _Npu) -> float:
        if _npu_asleep(npu.dev):
            return 0.0
        idle = npu.last_query is not None and npu.last_percent == 0.0
        if idle and self._clock() - npu.last_query < npu.settle_s:
            return 0.0
        return self._query(npu)

    def sample(self) -> List[DeviceSample]:
        return [
            DeviceSample(f"npu_{n.name}", f"AMD NPU ({n.name})", "npu", self._read(n))
            for n in self._npus
        ]

    def close(self) -> None:
        npus, self._npus = self._npus, []
        for npu in npus:
            # Close them all; callers close from error paths, so log, don't raise.
            try:
                self._close_fd(npu.fd)
            except OSError as e:
                logger.warning(
                    "Resource monitor: closing NPU %s failed: %s", npu.name, e
                )


class PosixProbe:
    def __init__(
        self,
        drm_root: Path = _DRM,
        sys_net: Path = _SYS_NET,
        npus: Optional[Callable[[], AmdxdnaNpus]] = None,
        gpus: Optional[Callable[[], object]] = None,
        details: Optional[HostDetails] = None,
    ) -> None:
        self._gpus: OptionalPart = OptionalPart(
            "GPU", gpus or (lambda: SysfsGpus(drm_root)), close=lambda g: g.close()
        )
        if npus is None:
            npus = (
                (lambda: AmdxdnaNpus(linux_npus()))
                if sys.platform.startswith("linux")
                else (lambda: AmdxdnaNpus([]))
            )
        self._npus: OptionalPart = OptionalPart("NPU", npus, close=lambda n: n.close())
        self._net: OptionalPart = OptionalPart(
            "network", lambda: NetworkRates(lambda: posix_networks(sys_net))
        )
        self._disk = _disk_part()
        self._details = details or HostDetails(PsutilCores)
        self._freq_logged = False
        psutil.cpu_percent(interval=None)

    def sample(self) -> Sample:
        # Macs often can't report the clock (psutil 7 raises SystemError on
        # Apple silicon); the speed is optional and shown blank.
        read_freq = getattr(psutil, "cpu_freq", None)
        freq = None
        if read_freq is not None:
            try:
                freq = read_freq()
            except (OSError, NotImplementedError, SystemError) as e:
                if not self._freq_logged:
                    self._freq_logged = True
                    logger.info("CPU clock speed unavailable: %s", e)
        vm = psutil.virtual_memory()
        devices = self._gpus.read(lambda gpus: gpus.sample())
        devices += self._npus.read(lambda npus: npus.sample())
        networks = self._net.read(lambda rates: rates.sample())
        disks = self._disk.read(lambda rates: [rates.sample()])
        sample = Sample(
            cpu_percent=psutil.cpu_percent(interval=None),
            cpu_ghz=freq.current / 1000 if freq and freq.current else None,
            memory_used_bytes=vm.total - vm.available,
            memory_total_bytes=vm.total,
            devices=devices,
            networks=networks,
            disk=disks[0] if disks else None,
            disk_error=self._disk.error,
            devices_error=self._gpus.error,
            networks_error=self._net.error,
            npus_error=self._npus.error,
        )
        return self._details.fill(sample)

    def close(self) -> None:
        self._details.close()
        self._npus.close()
        self._gpus.close()


def _lemonade_base_url() -> str:
    from gaia.llm.lemonade_client import resolve_lemonade_base_url

    return resolve_lemonade_base_url()


def _swap() -> List[Tuple[int, int]]:
    swap = psutil.swap_memory()
    return [(swap.used, swap.total)]


class HostDetails:
    """The detail view's readings; each can fail without costing the others."""

    def __init__(
        self,
        cores: Callable[[], object],
        base_url: Callable[[], str] = _lemonade_base_url,
        mac: bool = sys.platform == "darwin",
    ) -> None:
        self._parts: Dict[str, OptionalPart] = {
            "cores": OptionalPart("CPU core", cores, close=lambda c: c.close()),
            "swap": OptionalPart("swap", lambda: _swap),
            "gaia": OptionalPart(
                "GAIA process", lambda: resource_details.GaiaProcesses(base_url)
            ),
        }
        # Read once it succeeds: the kinds of core don't change while the PC is on.
        self._groups: Optional[List[CoreGroup]] = None
        if mac:
            self._parts["pressure"] = OptionalPart(
                "memory pressure", lambda: resource_details.mac_memory_pressure
            )
            self._parts["thermal"] = OptionalPart(
                "thermal state", resource_details.MacThermal
            )
            self._parts["core_groups"] = OptionalPart(
                "CPU core kind", lambda: resource_details.core_groups
            )
        else:
            self._groups = []

    def _one(self, name: str, fn: Callable[[object], object]):
        part = self._parts.get(name)
        found = part.read(lambda state: [fn(state)]) if part else []
        return found[0] if found else None

    def fill(self, sample: Sample) -> Sample:
        sample.cpu_cores = self._parts["cores"].read(lambda c: c.sample())
        if self._groups is None:
            self._groups = self._one("core_groups", lambda read: read())
        # Kinds that don't add up to the cores read would label the wrong ones.
        groups = self._groups or []
        if sum(g.count for g in groups) == len(sample.cpu_cores):
            sample.core_groups = groups
        swap = self._one("swap", lambda read: read()[0])
        if swap is not None:
            sample.swap_used_bytes, sample.swap_total_bytes = swap
        sample.memory_pressure = self._one("pressure", lambda read: read())
        sample.thermal = self._one("thermal", lambda thermal: thermal.state())
        gaia = self._one("gaia", lambda procs: (procs.sample(), procs.unreadable))
        if gaia is not None:
            sample.gaia, sample.gaia_unreadable = gaia
        sample.detail_errors = {
            name: part.error for name, part in self._parts.items() if part.error
        }
        return sample

    def close(self) -> None:
        for part in self._parts.values():
            part.close()


class PsutilCores:
    """Load per logical core from psutil."""

    def __init__(self) -> None:
        psutil.cpu_percent(interval=None, percpu=True)

    def sample(self) -> List[float]:
        return [float(p) for p in psutil.cpu_percent(interval=None, percpu=True)]

    def close(self) -> None:
        pass


_CORE_RE = re.compile(r"^(\d+),(\d+)$")


def core_loads(samples: Iterable[Tuple[str, float]]) -> List[float]:
    """``Processor Information`` instances ("0,3") as loads in core order."""
    cores = []
    for instance, value in samples:
        m = _CORE_RE.match(instance)
        if m:
            cores.append((int(m.group(1)), int(m.group(2)), value))
    return [min(100.0, max(0.0, value)) for _, _, value in sorted(cores)]


class WindowsCores:
    """Load per logical core from the counter Task Manager draws its core graphs from."""

    def __init__(self) -> None:
        self._query = _collected(
            {"cores": r"\Processor Information(*)\% Processor Utility"}
        )

    def sample(self) -> List[float]:
        self._query.collect()
        return core_loads(self._query.array("cores"))

    def close(self) -> None:
        self._query.close()


def default_probe():
    if sys.platform == "win32":
        return WindowsProbe()
    if sys.platform == "darwin":
        return PosixProbe(gpus=MacGpus)
    return PosixProbe()


# ── Sampler ──────────────────────────────────────────────────────────────────


class ResourceSampler:
    """Samples once a second into a short history while someone is watching."""

    def __init__(
        self,
        probe_factory: Callable[[], object] = default_probe,
        interval_s: float = INTERVAL_S,
        idle_stop_s: float = IDLE_STOP_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._probe_factory = probe_factory
        self._interval = interval_s
        self._idle_stop = idle_stop_s
        self._clock = clock
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._history: Deque[Sample] = deque(maxlen=HISTORY_LEN)
        self._last_read = 0.0
        self._error: Optional[str] = None
        self._logged_error: Optional[str] = None
        self._ready = threading.Event()

    def snapshot(self, wait_s: float = 2.5) -> dict:
        """The latest sample plus history; starts sampling if it was idle."""
        with self._lock:
            self._last_read = self._clock()
            if self._thread is None:
                self._start_locked()
        self._ready.wait(wait_s)
        with self._lock:
            if self._error:
                raise ResourceProbeError(self._error)
            history = list(self._history)
        return to_payload(history, self._interval)

    def _start_locked(self) -> None:
        self._history.clear()
        self._error = None
        self._ready.clear()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="gaia-resource-sampler", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        try:
            probe = self._probe_factory()
        except Exception as e:  # reported through snapshot(), not swallowed
            self._fail("could not start", e)
            return
        missed = 0
        noted_a_miss = False
        try:
            while not self._stop.wait(self._interval):
                try:
                    sample = probe.sample()
                except SampleMissed as e:
                    missed += 1
                    if missed >= MAX_MISSED_SAMPLES:
                        self._fail(f"had no data {missed} readings in a row", e)
                        return
                    if not noted_a_miss:
                        logger.info("Resource monitor skipped a reading: %s", e)
                        noted_a_miss = True
                    continue
                except Exception as e:  # reported through snapshot()
                    self._fail("sample failed", e)
                    return
                missed = 0
                with self._lock:
                    self._history.append(sample)
                    self._error = None
                    self._logged_error = None
                    # Set ready before letting go, so a sampler started
                    # right after this one never sees a stale ready flag.
                    self._ready.set()
                    if self._clock() - self._last_read > self._idle_stop:
                        self._thread = None
                    current = self._thread is threading.current_thread()
                if not current:
                    return
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None
        finally:
            probe.close()

    def _fail(self, what: str, e: Exception) -> None:
        message = f"Could not read this PC's resource usage: {e}"
        with self._lock:
            # The UI retries every few seconds; log the traceback once per cause.
            if message != self._logged_error:
                logger.error("Resource monitor %s: %s", what, e, exc_info=True)
                self._logged_error = message
            else:
                logger.warning("Resource monitor %s again: %s", what, e)
            self._error = message
            if self._thread is threading.current_thread():
                self._thread = None
            self._ready.set()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=self._interval * 3)


def _gaia_payload(history: List[Sample], error: Optional[str]) -> Optional[dict]:
    """GAIA's processes as last read, and their CPU share over the minute.

    One failed read keeps the reading before it, so the tile doesn't blink out;
    a read that keeps failing is reported instead, and nothing stale is shown.
    """
    read = [s for s in history if s.gaia]
    if not read or error:
        return None
    latest = read[-1]
    return {
        "cpu_percent": round(sum(g.cpu_percent for g in latest.gaia), 1),
        "memory_bytes": sum(g.memory_bytes for g in latest.gaia),
        # Only samples that were read: a missed one is a gap, not a 0.
        "cpu_history": [round(sum(g.cpu_percent for g in s.gaia), 1) for s in read],
        "unreadable": latest.gaia_unreadable,
        "groups": [
            {
                "role": g.role,
                "names": g.names,
                "count": g.count,
                "cpu_percent": round(g.cpu_percent, 1),
                "memory_bytes": g.memory_bytes,
            }
            for g in latest.gaia
        ],
    }


def to_payload(history: List[Sample], interval_s: float) -> dict:
    if not history:
        return {"interval_ms": int(interval_s * 1000), "ready": False}
    latest = history[-1]
    total = latest.memory_total_bytes
    devices = []
    for dev in latest.devices:
        # By key: GPUs and NPUs fail apart, so a device's position can shift.
        past = [{d.key: d for d in s.devices}.get(dev.key) for s in history]
        devices.append(
            {
                "id": dev.key,
                "name": dev.name,
                "kind": dev.kind,
                "percent": round(dev.percent, 1),
                "memory_used_bytes": dev.memory_used_bytes,
                "memory_shared": dev.memory_shared,
                "history": [round(d.percent, 1) if d else 0.0 for d in past],
            }
        )
    networks = []
    for net in latest.networks:
        past = [{n.key: n for n in s.networks}.get(net.key) for s in history]
        networks.append(
            {
                "id": net.key,
                "name": net.name,
                "description": net.description,
                "kind": net.kind,
                "send_bps": round(net.send_bps),
                "recv_bps": round(net.recv_bps),
                "send_history": [round(n.send_bps) if n else 0 for n in past],
                "recv_history": [round(n.recv_bps) if n else 0 for n in past],
            }
        )
    disk = None
    if latest.disk is not None:
        past_disks = [s.disk for s in history]
        disk = {
            "read_bytes_per_s": round(latest.disk.read_bytes_per_s),
            "write_bytes_per_s": round(latest.disk.write_bytes_per_s),
            "read_history": [round(d.read_bytes_per_s) if d else 0 for d in past_disks],
            "write_history": [
                round(d.write_bytes_per_s) if d else 0 for d in past_disks
            ],
        }
    return {
        "interval_ms": int(interval_s * 1000),
        "ready": True,
        "cpu": {
            "percent": round(latest.cpu_percent, 1),
            "ghz": round(latest.cpu_ghz, 2) if latest.cpu_ghz else None,
            "history": [round(s.cpu_percent, 1) for s in history],
            "cores": [round(p, 1) for p in latest.cpu_cores],
            "core_groups": [
                {"name": g.name, "count": g.count} for g in latest.core_groups
            ],
        },
        "memory": {
            "used_bytes": latest.memory_used_bytes,
            "total_bytes": total,
            "percent": (
                round(latest.memory_used_bytes / total * 100, 1) if total else 0.0
            ),
            "history": [
                (
                    round(s.memory_used_bytes / s.memory_total_bytes * 100, 1)
                    if s.memory_total_bytes
                    else 0.0
                )
                for s in history
            ],
            "swap_used_bytes": latest.swap_used_bytes,
            "swap_total_bytes": latest.swap_total_bytes,
            "pressure": latest.memory_pressure,
        },
        "thermal": latest.thermal,
        "gaia": _gaia_payload(history, latest.detail_errors.get("gaia")),
        "detail_errors": latest.detail_errors,
        "devices": devices,
        "networks": networks,
        "disk": disk,
        "disk_error": latest.disk_error,
        "devices_error": latest.devices_error,
        "networks_error": latest.networks_error,
        "npus_error": latest.npus_error,
    }


_sampler: Optional[ResourceSampler] = None
_sampler_lock = threading.Lock()


def get_sampler() -> ResourceSampler:
    global _sampler
    with _sampler_lock:
        if _sampler is None:
            _sampler = ResourceSampler()
        return _sampler
