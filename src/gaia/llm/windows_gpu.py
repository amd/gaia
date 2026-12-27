# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Windows GPUs and NPUs, and the memory each has in use.

Read from the performance counters Task Manager reads, with adapters told apart
through D3DKMT (an NPU is a compute-only adapter).
"""

from __future__ import annotations

import ctypes
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple


class ResourceProbeError(RuntimeError):
    """A counter source could not be opened or read."""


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


_ADAPTER_MEM_RE = re.compile(r"^luid_(0x[0-9a-fA-F]+_0x[0-9a-fA-F]+)_phys_\d+$")


def in_use_per_gpu(
    adapters: Iterable[Adapter], readings: Iterable[Tuple[str, float]]
) -> Tuple[Tuple[str, float], ...]:
    """``(GPU name, GB in use)`` from a ``GPU Adapter Memory`` counter's *readings*."""
    used: Dict[str, float] = {}
    for instance, value in readings:
        match = _ADAPTER_MEM_RE.match(instance)
        if match:
            key = match.group(1).lower()
            used[key] = used.get(key, 0.0) + value / 1024**3
    return tuple(
        (a.name, used[a.key]) for a in adapters if a.kind == "gpu" and a.key in used
    )


def _per_gpu(name: str, counter: str) -> Tuple[Tuple[str, float], ...]:
    query = _collected({name: rf"\GPU Adapter Memory(*)\{counter}"})
    try:
        return in_use_per_gpu(windows_adapters(), query.array(name))
    finally:
        query.close()


def gpu_memory_in_use() -> Tuple[Tuple[str, float], ...]:
    """``(GPU name, GB of its own memory in use)`` for each GPU, by every program."""
    return _per_gpu("dedicated", "Dedicated Usage")


def gpu_shared_memory_in_use() -> Tuple[Tuple[str, float], ...]:
    """``(GPU name, GB of shared system RAM in use)`` for each GPU, by every
    program: Task Manager's "Shared GPU memory"."""
    return _per_gpu("shared", "Shared Usage")
