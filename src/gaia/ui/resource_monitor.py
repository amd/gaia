# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Live CPU, memory, GPU, NPU and network usage for the Agent UI's resource strip.

On Windows the numbers come from the performance counters Task Manager reads,
so the two agree: CPU is ``% Processor Utility`` (not psutil's ``% Processor
Time``, which reads low on a boosting CPU), a GPU or NPU is its busiest engine,
and adapters are told apart through D3DKMT (an NPU is a compute-only adapter),
and network adapters are the connected hardware ones Task Manager lists.
Elsewhere CPU, memory and network come from psutil, AMD GPUs from sysfs, and
on Linux an AMD NPU from its ``amdxdna`` driver's busiest column.

One sampler thread runs while someone is watching and stops on its own once
nobody has asked for a while, so a closed strip costs nothing.
"""

from __future__ import annotations

import ctypes
import errno
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    Any,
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

logger = get_logger(__name__)

INTERVAL_S = 1.0
HISTORY_LEN = 60
IDLE_STOP_S = 15.0
#: Readings in a row with no data before the monitor says it cannot read.
MAX_MISSED_SAMPLES = 5


class ResourceProbeError(RuntimeError):
    """A counter source could not be opened or read."""


class SampleMissed(ResourceProbeError):
    """A counter had no data for one reading; a busy PC does this now and then."""


class PdhStatusError(ResourceProbeError):
    """A Windows performance-counter call failed with this status."""

    def __init__(self, what: str, status: int):
        self.status = status & 0xFFFFFFFF
        super().__init__(f"{what} failed (0x{self.status:08x})")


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


@dataclass
class NetworkSample:
    key: str
    name: str
    description: str
    kind: str  # "ethernet", "wifi" or "network"
    send_bps: float
    recv_bps: float


@dataclass
class PowerReading:
    watts: float
    # What the figure covers: "chip" (the processor package's own meter),
    # "graphics" (the AMD graphics driver), "battery" (discharge) or "system"
    # (a Mac's whole-system input). Never compared across sources.
    source: str


#: macOS reports heat as one of these levels rather than degrees.
HEAT_LEVELS = ("normal", "fair", "serious", "critical")


@dataclass
class HeatReading:
    # Degrees where the OS gives them; None on macOS, which gives a level.
    celsius: Optional[float]
    level: Optional[str]
    # True when the PC is cutting its speed to cool off; None when it can't tell.
    throttled: Optional[bool]
    # The speed it is held to, in percent of full, where the OS reports it.
    speed_percent: Optional[float]
    # "board" (a Windows thermal zone), "cpu" (the processor's own sensor),
    # or "system" (macOS's heat level).
    source: str


@dataclass
class Sample:
    cpu_percent: float
    cpu_ghz: Optional[float]
    memory_used_bytes: int
    memory_total_bytes: int
    devices: List[DeviceSample] = field(default_factory=list)
    networks: List[NetworkSample] = field(default_factory=list)
    # Why GPUs/NPUs or networks can't be read, when only that part failed.
    devices_error: Optional[str] = None
    networks_error: Optional[str] = None
    # Linux reads NPUs on their own, so they can fail apart from the GPUs.
    npus_error: Optional[str] = None
    # None where this PC has no reading for it; never estimated.
    power: Optional[PowerReading] = None
    heat: Optional[HeatReading] = None
    on_battery: Optional[bool] = None
    # Why power or temperature stopped reading, after repeated failures.
    power_error: Optional[str] = None
    heat_error: Optional[str] = None


T = TypeVar("T")

# What breaking GPU or network reads raise: a failed counter or API call, an
# unreadable file, or a Windows export missing from an older build.
_PART_ERRORS = (ResourceProbeError, OSError, AttributeError)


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
        skip_reopened_read: bool = False,
    ) -> None:
        self.what = what
        self.error: Optional[str] = None
        self._state: Optional[T] = None
        self._start = start
        self._close = close
        self._skip_reopened_read = skip_reopened_read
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
            # Rate counters need a full poll interval after their first collect.
            if self._skip_reopened_read:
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
                # A counter that went backwards was reset; count from zero.
                send_bps = max(0, sent - before[3]) * 8 / elapsed
                recv_bps = max(0, recv - before[4]) * 8 / elapsed
            out.append(NetworkSample(key, name, desc, kind, send_bps, recv_bps))
        self._prev, self._prev_t = now, t
        return out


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
            raise PdhStatusError(what, status)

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
        sensors: Optional[Callable[[], "Sensors"]] = None,
    ) -> None:
        self._query = _collected(
            {
                "cpu": r"\Processor Information(_Total)\% Processor Utility",
                "perf": r"\Processor Information(_Total)\% Processor Performance",
                "freq": r"\Processor Information(_Total)\Processor Frequency",
            }
        )
        self._gpus: OptionalPart = OptionalPart(
            "GPU and NPU",
            open_gpus,
            close=lambda state: state[1].close(),
            skip_reopened_read=True,
        )
        self._net: OptionalPart = OptionalPart(
            "network", lambda: NetworkRates(read_networks)
        )
        self._sensors = (sensors or windows_sensors)()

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
        power, heat, on_battery = self._sensors.read()
        vm = psutil.virtual_memory()
        return Sample(
            cpu_percent=min(100.0, cpu),
            cpu_ghz=ghz,
            memory_used_bytes=vm.total - vm.available,
            memory_total_bytes=vm.total,
            devices=devices,
            networks=networks,
            devices_error=self._gpus.error,
            networks_error=self._net.error,
            power=power,
            heat=heat,
            on_battery=on_battery,
            power_error=self._sensors.power_error,
            heat_error=self._sensors.heat_error,
        )

    def close(self) -> None:
        self._gpus.close()
        self._sensors.close()
        self._query.close()


# ── Linux / macOS: psutil, plus AMD GPUs through sysfs ───────────────────────
#
# Intel GPUs aren't shown: their load is only open to programs with admin
# rights (the i915/xe perf counters), and the time they spend asleep, which
# anyone can read, is not their load.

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


_NVIDIA_VENDOR = "0x10de"
_NVIDIA_QUERY = (
    "nvidia-smi",
    "--query-gpu=pci.bus_id,name,utilization.gpu,memory.used",
    "--format=csv,noheader,nounits",
)


def _pci_slot(dev: Path) -> Optional[str]:
    """``0000:01:00.0`` for a PCI device dir, from its ``uevent``."""
    try:
        for line in (dev / "uevent").read_text().splitlines():
            if line.startswith("PCI_SLOT_NAME="):
                return line.split("=", 1)[1].strip().lower()
    except OSError:
        return None
    return None


def nvidia_gpus(root: Path = _DRM) -> List[Tuple[Path, str]]:
    """``(device dir, PCI slot)`` for each NVIDIA GPU, whose load sysfs doesn't carry."""
    found = []
    for card in sorted(root.glob("card[0-9]*")):
        if "-" in card.name:
            continue
        dev = card / "device"
        try:
            vendor = (dev / "vendor").read_text().strip().lower()
        except OSError:
            continue
        slot = _pci_slot(dev) if vendor == _NVIDIA_VENDOR else None
        if slot:
            found.append((dev, slot))
    return found


def _nvidia_number(field: str) -> Optional[float]:
    """A number from ``nvidia-smi``'s CSV, or None for ``[N/A]``-style fields."""
    try:
        return float(field)
    except ValueError:
        return None


def read_nvidia_gpus(
    gpus: List[Tuple[Path, str]],
    run: Optional[Callable] = None,
    names: Optional[Dict[str, str]] = None,
) -> List[DeviceSample]:
    """Each NVIDIA GPU's load and memory, from ``nvidia-smi``.

    A suspended GPU reads as idle without asking: ``nvidia-smi`` would wake it,
    which on a laptop's hybrid graphics costs battery for as long as it is shown.
    """
    if not gpus:
        return []
    asleep = {dev for dev, _slot in gpus if _runtime_suspended(dev)}
    awake = [(dev, slot) for dev, slot in gpus if dev not in asleep]
    readings: Dict[str, Tuple[str, Optional[float], Optional[float]]] = {}
    if awake:
        run = run or subprocess.run
        try:
            done = run(
                list(_NVIDIA_QUERY),
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except FileNotFoundError as e:
            raise ResourceProbeError(
                "nvidia-smi went missing; it comes with NVIDIA's driver"
            ) from e
        except subprocess.TimeoutExpired as e:
            raise ResourceProbeError("nvidia-smi didn't answer within 3 s") from e
        if done.returncode != 0:
            raise ResourceProbeError(
                f"nvidia-smi failed ({done.returncode}): "
                f"{(done.stderr or done.stdout).strip()[:200]}"
            )
        for line in done.stdout.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) != 4:
                continue
            # nvidia-smi pads the PCI domain to 8 digits: 00000000:01:00.0.
            slot = parts[0].lower()[-12:]
            readings[slot] = (
                parts[1],
                _nvidia_number(parts[2]),
                _nvidia_number(parts[3]),
            )
    # A sleeping GPU keeps the name it was last read with.
    names = names if names is not None else {}
    devices = []
    for dev, slot in gpus:
        name, busy, mib = readings.get(slot[-12:], (None, None, None))
        if name:
            names[slot] = name
        name = names.get(slot, "NVIDIA GPU")
        if dev in asleep:
            devices.append(DeviceSample(str(dev), name, "gpu", 0.0))
            continue
        if busy is None:
            raise ResourceProbeError(f"nvidia-smi gave no load for the GPU at {slot}")
        used = None if mib is None else int(mib * 2**20)
        devices.append(
            DeviceSample(str(dev), name, "gpu", busy, memory_used_bytes=used)
        )
    return devices


class NvidiaGpus:
    """NVIDIA GPUs through ``nvidia-smi``, read apart from AMD's sysfs GPUs."""

    def __init__(
        self,
        nvidia: List[Tuple[Path, str]],
        run: Optional[Callable] = None,
    ) -> None:
        if nvidia and run is None and shutil.which("nvidia-smi") is None:
            # e.g. the nouveau driver: nothing reports its load, so it isn't shown.
            logger.info(
                "Resource monitor: %d NVIDIA GPU(s) not shown: nvidia-smi, which "
                "comes with NVIDIA's driver, isn't installed",
                len(nvidia),
            )
            nvidia = []
        self.nvidia = nvidia
        self._run = run
        self._names: Dict[str, str] = {}

    def sample(self) -> List[DeviceSample]:
        return read_nvidia_gpus(self.nvidia, self._run, self._names)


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
        sensors: Optional[Callable[[], "Sensors"]] = None,
        mac_gpus: Optional[Callable[[], Callable[[], List[DeviceSample]]]] = None,
        run: Optional[Callable] = None,
    ) -> None:
        if mac_gpus is None and sys.platform == "darwin":
            mac_gpus = macos_gpus
        self._gpus: OptionalPart = (
            OptionalPart("GPU", mac_gpus)
            if mac_gpus is not None
            else OptionalPart("GPU", lambda: sysfs_gpus(drm_root))
        )
        # Apart from AMD's part, so a broken nvidia-smi can't hide an AMD GPU.
        self._nvidia: Optional[OptionalPart] = (
            None
            if mac_gpus is not None
            else OptionalPart(
                "NVIDIA GPU", lambda: NvidiaGpus(nvidia_gpus(drm_root), run)
            )
        )
        self._mac_gpus = mac_gpus is not None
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
        self._sensors = (sensors or posix_sensors)()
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
        devices = self._gpus.read(
            (lambda read: read()) if self._mac_gpus else _read_sysfs_gpus
        )
        if self._nvidia is not None:
            devices += self._nvidia.read(lambda gpus: gpus.sample())
        devices += self._npus.read(lambda npus: npus.sample())
        power, heat, on_battery = self._sensors.read()
        networks = self._net.read(lambda rates: rates.sample())
        return Sample(
            cpu_percent=psutil.cpu_percent(interval=None),
            cpu_ghz=freq.current / 1000 if freq and freq.current else None,
            memory_used_bytes=vm.total - vm.available,
            memory_total_bytes=vm.total,
            devices=devices,
            networks=networks,
            devices_error=self._gpu_error(),
            networks_error=self._net.error,
            npus_error=self._npus.error,
            power=power,
            heat=heat,
            on_battery=on_battery,
            power_error=self._sensors.power_error,
            heat_error=self._sensors.heat_error,
        )

    def _gpu_error(self) -> Optional[str]:
        parts = [self._gpus] + ([self._nvidia] if self._nvidia is not None else [])
        errors = [p.error for p in parts if p.error is not None]
        return "; ".join(errors) or None

    def close(self) -> None:
        self._npus.close()
        self._sensors.close()


def default_probe():
    return WindowsProbe() if sys.platform == "win32" else PosixProbe()


# ── Power, temperature and battery ───────────────────────────────────────────
#
# Each is a real reading or nothing: a PC without a sensor gets no tile, and no
# figure is ever estimated from CPU or GPU load. Nothing here needs admin rights.


class _Absent:
    """A sensor this PC doesn't have: reads as nothing and is never reopened."""

    def read(self) -> None:
        return None

    def close(self) -> None:
        pass


ABSENT = _Absent()

# PDH_CSTATUS_NO_OBJECT / NO_COUNTER: this Windows has no such counter.
_PDH_ABSENT = (0xC0000BB8, 0xC0000BB9)
# PDH_CSTATUS_INVALID_DATA: a rate counter's first reading, before it has two.
_PDH_INVALID_DATA = 0xC0000BBA


def _windows_counters(paths: Dict[str, str], what: str) -> Optional[_PdhQuery]:
    """An open counter query, or None when this Windows has no such counter."""
    try:
        return _collected(paths)
    except PdhStatusError as e:
        if e.status in _PDH_ABSENT:
            logger.info("Resource monitor: this PC reports no %s (%s)", what, e)
            return None
        raise


class WindowsPower:
    """The processor package's own energy meter. Its ``_Total`` instance reads 0 W."""

    def __init__(self, query: _PdhQuery) -> None:
        self._query = query

    def read(self) -> Optional[PowerReading]:
        self._query.collect()
        try:
            meters = self._query.array("power")
        except PdhStatusError as e:
            if e.status == _PDH_INVALID_DATA:
                return None  # a rate needs two readings; the next one has it
            raise
        package_mw = [mw for name, mw in meters if name.upper().endswith("_PKG")]
        if not package_mw:
            return None
        return PowerReading(watts=sum(package_mw) / 1000.0, source="chip")

    def close(self) -> None:
        self._query.close()


def open_windows_power():
    query = _windows_counters({"power": r"\Energy Meter(*)\Power"}, "chip power meter")
    return ABSENT if query is None else WindowsPower(query)


class WindowsHeat:
    """The hottest ACPI thermal zone, and whether any zone is holding the CPU back.

    A thermal zone is a board sensor, so it reads below the processor's own
    core temperature; the UI says so rather than calling it the CPU's.
    """

    def __init__(self, query: _PdhQuery) -> None:
        self._query = query

    def read(self) -> Optional[HeatReading]:
        self._query.collect()
        # High Precision Temperature is in tenths of a kelvin.
        zones = {name: dk / 10 - 273.15 for name, dk in self._query.array("temp")}
        # A zone outside this range is firmware reporting nothing real, and its
        # throttle figures are no more real than its temperature.
        real = {name: c for name, c in zones.items() if 0 < c < 150}
        if not real:
            return None
        temps = list(real.values())
        limits = [v for name, v in self._query.array("limit") if name in real]
        reasons = [v for name, v in self._query.array("reasons") if name in real]
        throttled: Optional[bool] = None
        if limits or reasons:
            throttled = any(v < 100 for v in limits) or any(int(v) for v in reasons)
        return HeatReading(
            celsius=max(temps),
            level=None,
            throttled=throttled,
            speed_percent=min(limits) if limits else None,
            source="board",
        )

    def close(self) -> None:
        self._query.close()


def open_windows_heat():
    query = _windows_counters(
        {
            "temp": r"\Thermal Zone Information(*)\High Precision Temperature",
            "limit": r"\Thermal Zone Information(*)\% Passive Limit",
            "reasons": r"\Thermal Zone Information(*)\Throttle Reasons",
        },
        "thermal zone",
    )
    return ABSENT if query is None else WindowsHeat(query)


_HWMON = Path("/sys/class/hwmon")
_POWER_SUPPLY = Path("/sys/class/power_supply")
_CPUS = Path("/sys/devices/system/cpu")
# CPU temperature drivers, best first, and the source each one is.
_LINUX_TEMP_DRIVERS = (
    ("k10temp", "cpu"),
    ("zenpower", "cpu"),
    ("coretemp", "cpu"),
    ("cpu_thermal", "cpu"),
    ("acpitz", "board"),
)
# The sensor that is the whole processor, where a driver labels several.
# Tdie is the die itself; on some Zen parts Tctl adds a fan-control offset.
_CPU_TEMP_LABELS = ("Tdie", "Tctl", "Package id 0")


def _hwmons(root: Path) -> List[Tuple[str, Path]]:
    out = []
    for dev in sorted(root.glob("hwmon*")):
        try:
            out.append(((dev / "name").read_text().strip(), dev))
        except OSError:
            continue
    return out


def _cpu_temp_input(dev: Path) -> Optional[Path]:
    inputs = sorted(dev.glob("temp*_input"))
    for want in _CPU_TEMP_LABELS:
        for path in inputs:
            label = path.with_name(path.name.replace("_input", "_label"))
            try:
                if label.read_text().strip() == want:
                    return path
            except OSError:
                continue
    return inputs[0] if inputs else None


class LinuxHeat:
    """The CPU driver's temperature; Intel's throttle counter says when it slows."""

    def __init__(self, temp_input: Path, source: str, throttle_counts: List[Path]):
        self._input = temp_input
        self._source = source
        self._throttle = throttle_counts
        self._last_count: Optional[int] = None

    def read(self) -> Optional[HeatReading]:
        milli = _read_int(self._input)
        if milli is None:
            raise ResourceProbeError(f"could not read {self._input}")
        throttled: Optional[bool] = None
        if self._throttle:
            counts = [_read_int(p) for p in self._throttle]
            total = sum(c for c in counts if c is not None)
            # The first reading is only a baseline: whether it slowed is unknown.
            if self._last_count is not None:
                throttled = total > self._last_count
            self._last_count = total
        return HeatReading(
            celsius=milli / 1000,
            level=None,
            throttled=throttled,
            speed_percent=None,
            source=self._source,
        )

    def close(self) -> None:
        pass


def open_linux_heat(hwmon: Path = _HWMON, cpus: Path = _CPUS):
    found = _hwmons(hwmon)
    for driver, source in _LINUX_TEMP_DRIVERS:
        for name, dev in found:
            temp_input = _cpu_temp_input(dev) if name == driver else None
            if temp_input is not None:
                throttle = sorted(
                    cpus.glob("cpu[0-9]*/thermal_throttle/package_throttle_count")
                )
                return LinuxHeat(temp_input, source, throttle)
    logger.info("Resource monitor: no CPU temperature sensor under %s", hwmon)
    return ABSENT


class LinuxPower:
    """The AMD graphics driver's power sensor, else a discharging battery's draw."""

    def __init__(self, gpu_inputs: List[Path], batteries: List[Path]) -> None:
        self._gpus = gpu_inputs
        self._batteries = batteries

    def read(self) -> Optional[PowerReading]:
        # A suspended GPU is not read (that would wake it), so it has no figure;
        # with every GPU asleep the battery, if any, is the reading.
        awake = [p for p in self._gpus if not _runtime_suspended(p.parent / "device")]
        if awake:
            values = [_read_int(p) for p in awake]
            if all(v is None for v in values):
                raise ResourceProbeError(f"could not read {', '.join(map(str, awake))}")
            return PowerReading(
                watts=sum(v for v in values if v is not None) / 1e6, source="graphics"
            )
        for bat in self._batteries:
            try:
                status = (bat / "status").read_text().strip()
            except OSError as e:
                raise ResourceProbeError(f"could not read {bat / 'status'}: {e}") from e
            if status != "Discharging":
                continue
            micro_watts = _read_int(bat / "power_now")
            if micro_watts is None:
                amps = _read_int(bat / "current_now")
                volts = _read_int(bat / "voltage_now")
                if amps is None or volts is None:
                    continue
                micro_watts = amps * volts / 1e6
            return PowerReading(watts=abs(micro_watts) / 1e6, source="battery")
        return None

    def close(self) -> None:
        pass


def open_linux_power(hwmon: Path = _HWMON, supply: Path = _POWER_SUPPLY):
    gpus = []
    for name, dev in _hwmons(hwmon):
        if name != "amdgpu":
            continue
        for leaf in ("power1_average", "power1_input"):
            if (dev / leaf).exists():
                gpus.append(dev / leaf)
                break
    batteries = [b for b in sorted(supply.glob("BAT*")) if (b / "status").exists()]
    if not gpus and not batteries:
        logger.info("Resource monitor: no power sensor under %s or %s", hwmon, supply)
        return ABSENT
    return LinuxPower(gpus, batteries)


def _ioreg(*args: str, run: Optional[Callable] = None, timeout: float = 3) -> list:
    """``ioreg -a`` output as a list of property dicts."""
    import plistlib
    from xml.parsers.expat import ExpatError

    run = run or subprocess.run
    try:
        done = run(
            ["ioreg", "-a", "-r", *args],
            capture_output=True,
            timeout=timeout,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise ResourceProbeError(f"ioreg {' '.join(args)} failed: {e}") from e
    if not done.stdout.strip():
        return []
    try:
        parsed = plistlib.loads(done.stdout)
    except (plistlib.InvalidFileException, ValueError, ExpatError) as e:
        raise ResourceProbeError(
            f"ioreg {' '.join(args)} returned unreadable output: {e}"
        ) from e
    return parsed if isinstance(parsed, list) else [parsed]


def _signed64(value: int) -> int:
    """ioreg prints a negative current as its unsigned 64-bit pattern."""
    return value - 2**64 if value >= 2**63 else value


class MacPower:
    """A MacBook's power from its battery controller: whole-system input when the
    controller reports it, else the battery's own draw while unplugged."""

    BATTERY = ("-n", "AppleSmartBattery")
    # Asking ioreg every second costs more than a power figure is worth.
    EVERY = 5

    def __init__(self, read: Callable[[], list]) -> None:
        self._read = read
        self._calls = 0
        self._last: Optional[PowerReading] = None

    def read(self) -> Optional[PowerReading]:
        self._calls += 1
        if self._calls % self.EVERY != 1:
            return self._last
        entries = self._read()
        self._last = mac_power_reading(entries[0]) if entries else None
        return self._last

    def close(self) -> None:
        pass


def mac_power_reading(battery: dict) -> Optional[PowerReading]:
    telemetry = battery.get("PowerTelemetryData") or {}
    system_mw = telemetry.get("SystemPowerIn")
    if isinstance(system_mw, (int, float)) and system_mw > 0:
        return PowerReading(watts=system_mw / 1000.0, source="system")
    if battery.get("ExternalConnected"):
        return None
    amps = battery.get("InstantAmperage", battery.get("Amperage"))
    volts = battery.get("Voltage")
    if not isinstance(amps, int) or not isinstance(volts, int):
        return None
    milliamps = _signed64(amps)
    if milliamps >= 0:
        return None  # charging or idle: not a draw
    return PowerReading(watts=-milliamps * volts / 1e6, source="battery")


def open_macos_power(read: Optional[Callable[[], list]] = None):
    read = read or (lambda: _ioreg(*MacPower.BATTERY))
    if not read():
        logger.info("Resource monitor: no battery controller, so no power reading")
        return ABSENT
    return MacPower(read)


def _macos_thermal_state() -> Callable[[], int]:
    """``NSProcessInfo.thermalState`` (0 nominal … 3 critical), a public API."""
    from ctypes import util as ctypes_util

    try:
        ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/Foundation.framework/Foundation"
        )
        objc = ctypes.cdll.LoadLibrary(ctypes_util.find_library("objc"))
    except OSError as e:
        raise ResourceProbeError(f"could not load Foundation: {e}") from e
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    send_obj = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
        ("objc_msgSend", objc)
    )
    send_long = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(
        ("objc_msgSend", objc)
    )
    info = send_obj(
        objc.objc_getClass(b"NSProcessInfo"), objc.sel_registerName(b"processInfo")
    )
    if not info:
        raise ResourceProbeError("NSProcessInfo.processInfo returned nothing")
    selector = objc.sel_registerName(b"thermalState")
    return lambda: send_long(info, selector)


class MacHeat:
    """macOS gives a heat level, not degrees; Serious and up means it is slowing."""

    def __init__(self, state: Callable[[], int]) -> None:
        self._state = state

    def read(self) -> Optional[HeatReading]:
        state = self._state()
        if not 0 <= state < len(HEAT_LEVELS):
            raise ResourceProbeError(f"unknown macOS thermal state {state}")
        return HeatReading(
            celsius=None,
            level=HEAT_LEVELS[state],
            throttled=state >= 2,
            speed_percent=None,
            source="system",
        )

    def close(self) -> None:
        pass


def open_macos_heat(state: Optional[Callable[[], int]] = None):
    return MacHeat(state or _macos_thermal_state())


def mac_gpu_samples(entries: list) -> List[DeviceSample]:
    out = []
    for i, entry in enumerate(entries):
        stats = entry.get("PerformanceStatistics") or {}
        load = stats.get("Device Utilization %")
        if not isinstance(load, (int, float)):
            continue
        used = stats.get("In use system memory")
        out.append(
            DeviceSample(
                key=f"ioaccel{i}",
                name=str(entry.get("model") or "Apple GPU"),
                kind="gpu",
                percent=min(100.0, float(load)),
                memory_used_bytes=int(used) if isinstance(used, int) else None,
            )
        )
    return out


class MacGpus:
    """GPU load as Activity Monitor reads it, from the accelerator's own statistics.

    Read every other sample: ``ioreg`` runs on the sampling thread, so a slow one
    must not hold up CPU and memory every second.
    """

    EVERY = 2

    def __init__(self, read: Callable[[], list]) -> None:
        self._read = read
        self._calls = 0
        self._last: List[DeviceSample] = []

    def __call__(self) -> List[DeviceSample]:
        self._calls += 1
        if self._calls % self.EVERY == 1:
            self._last = mac_gpu_samples(self._read())
        return self._last


def macos_gpus(read: Optional[Callable[[], list]] = None):
    return MacGpus(
        read or (lambda: _ioreg("-d", "1", "-c", "IOAccelerator", timeout=1))
    )


def read_on_battery() -> Optional[bool]:
    """True while unplugged, False while plugged in, None with no battery."""
    battery = psutil.sensors_battery()
    if battery is None or battery.power_plugged is None:
        return None
    return not battery.power_plugged


class Sensors:
    """Power, temperature and battery: each can fail or be missing on its own."""

    def __init__(
        self,
        open_power: Callable[[], object] = lambda: ABSENT,
        open_heat: Callable[[], object] = lambda: ABSENT,
        on_battery: Callable[[], Optional[bool]] = read_on_battery,
    ) -> None:
        self._power: OptionalPart = OptionalPart(
            "power", open_power, close=lambda r: r.close()
        )
        self._heat: OptionalPart = OptionalPart(
            "temperature", open_heat, close=lambda r: r.close()
        )
        self._battery: OptionalPart = OptionalPart("battery", lambda: on_battery)

    @staticmethod
    def _one(part: OptionalPart, read: Callable) -> Any:
        got = part.read(lambda state: [read(state)])
        return got[0] if got else None

    def read(
        self,
    ) -> Tuple[Optional[PowerReading], Optional[HeatReading], Optional[bool]]:
        return (
            self._one(self._power, lambda r: r.read()),
            self._one(self._heat, lambda r: r.read()),
            self._one(self._battery, lambda fn: fn()),
        )

    @property
    def power_error(self) -> Optional[str]:
        return self._power.error

    @property
    def heat_error(self) -> Optional[str]:
        return self._heat.error

    def close(self) -> None:
        self._power.close()
        self._heat.close()


def windows_sensors() -> Sensors:
    return Sensors(open_windows_power, open_windows_heat)


def posix_sensors() -> Sensors:
    if sys.platform.startswith("linux"):
        return Sensors(open_linux_power, open_linux_heat)
    if sys.platform == "darwin":
        return Sensors(open_macos_power, open_macos_heat)
    return Sensors()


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
    return {
        "interval_ms": int(interval_s * 1000),
        "ready": True,
        "cpu": {
            "percent": round(latest.cpu_percent, 1),
            "ghz": round(latest.cpu_ghz, 2) if latest.cpu_ghz else None,
            "history": [round(s.cpu_percent, 1) for s in history],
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
        },
        "devices": devices,
        "networks": networks,
        "power": _power_payload(history),
        "temperature": _heat_payload(history),
        "on_battery": latest.on_battery,
        "power_error": latest.power_error,
        "temperature_error": latest.heat_error,
        "devices_error": latest.devices_error,
        "networks_error": latest.networks_error,
        "npus_error": latest.npus_error,
    }


def _power_payload(history: List[Sample]) -> Optional[dict]:
    latest = history[-1].power
    if latest is None:
        return None
    return {
        "watts": round(latest.watts, 1),
        "source": latest.source,
        # A sample with no reading (or another source's) is a gap, not a zero.
        "history": [
            (
                round(s.power.watts, 1)
                if s.power and s.power.source == latest.source
                else None
            )
            for s in history
        ],
    }


def _heat_payload(history: List[Sample]) -> Optional[dict]:
    latest = history[-1].heat
    if latest is None:
        return None

    def point(h: Optional[HeatReading]) -> Optional[float]:
        if h is None or h.source != latest.source:
            return None
        if h.celsius is not None:
            return round(h.celsius, 1)
        return float(HEAT_LEVELS.index(h.level)) if h.level in HEAT_LEVELS else None

    return {
        "celsius": round(latest.celsius, 1) if latest.celsius is not None else None,
        "level": latest.level,
        "throttled": latest.throttled,
        "speed_percent": (
            round(latest.speed_percent) if latest.speed_percent is not None else None
        ),
        "source": latest.source,
        # Degrees, or a level's index (0 normal … 3 critical) where there are none.
        "history": [point(s.heat) for s in history],
    }


_sampler: Optional[ResourceSampler] = None
_sampler_lock = threading.Lock()


def get_sampler() -> ResourceSampler:
    global _sampler
    with _sampler_lock:
        if _sampler is None:
            _sampler = ResourceSampler()
        return _sampler
