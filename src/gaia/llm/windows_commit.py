# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""How much more memory Windows can hand out.

Windows promises every allocation, graphics memory included, against one limit:
RAM plus the paging file. Past it, allocations fail in every program, even with
RAM free. The paging file grows on its own up to a maximum, so the room left
counts that growth too, as far as the disk has space for it.
"""

from __future__ import annotations

import ctypes
import re
import shutil
from dataclasses import dataclass
from typing import Iterable, Optional, Tuple

#: A paging file Windows manages grows to the larger of 3x RAM and 4 GB, but no
#: further than an eighth of its drive.
_MANAGED_RAM_MULTIPLE = 3
_MANAGED_MIN_BYTES = 4 * 1024**3
_MANAGED_DRIVE_FRACTION = 8
#: Disk space growth must leave free: a full drive breaks other programs too.
_DISK_RESERVE_BYTES = 10 * 1024**3

_MEMORY_KEY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management"


class WindowsCommitError(RuntimeError):
    """Windows did not report its memory limit."""


@dataclass(frozen=True)
class PagingFile:
    """One paging file's configured maximum, and its drive, in bytes."""

    #: None when Windows manages the size.
    max_bytes: Optional[int]
    drive_total_bytes: int
    drive_free_bytes: int


def room_left(
    *,
    ram_bytes: int,
    limit_bytes: int,
    used_bytes: int,
    paging_files: Iterable[PagingFile],
) -> int:
    """Bytes Windows can still hand out, with the paging files grown as far as
    they can."""
    files = list(paging_files)
    now = max(0, limit_bytes - ram_bytes)
    ceiling = sum(
        (
            min(
                max(_MANAGED_RAM_MULTIPLE * ram_bytes, _MANAGED_MIN_BYTES),
                f.drive_total_bytes // _MANAGED_DRIVE_FRACTION,
            )
            if f.max_bytes is None
            else f.max_bytes
        )
        for f in files
    )
    disk = sum(max(0, f.drive_free_bytes - _DISK_RESERVE_BYTES) for f in files)
    growth = min(max(0, ceiling - now), disk)
    return max(0, limit_bytes - used_bytes + growth)


class _PerformanceInformation(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("CommitTotal", ctypes.c_size_t),
        ("CommitLimit", ctypes.c_size_t),
        ("CommitPeak", ctypes.c_size_t),
        ("PhysicalTotal", ctypes.c_size_t),
        ("PhysicalAvailable", ctypes.c_size_t),
        ("SystemCache", ctypes.c_size_t),
        ("KernelTotal", ctypes.c_size_t),
        ("KernelPaged", ctypes.c_size_t),
        ("KernelNonpaged", ctypes.c_size_t),
        ("PageSize", ctypes.c_size_t),
        ("HandleCount", ctypes.c_uint32),
        ("ProcessCount", ctypes.c_uint32),
        ("ThreadCount", ctypes.c_uint32),
    ]


def configured_maximum(setting: str) -> Optional[int]:
    """The maximum in one ``PagingFiles`` entry (``path [min max]``, in MB), or
    None when Windows manages the size."""
    sizes = re.search(r"\s(\d+)\s+(\d+)\s*$", setting)
    return (int(sizes[2]) * 1024**2 or None) if sizes else None


def _paging_files() -> Tuple[PagingFile, ...]:
    import winreg

    def entries(key, name: str) -> list:
        try:
            return winreg.QueryValueEx(key, name)[0] or []
        except FileNotFoundError:  # a PC with no paging file may leave it out
            return []

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _MEMORY_KEY) as key:
        settings = entries(key, "PagingFiles")
        existing = entries(key, "ExistingPageFiles")
    by_drive = {s[:2].upper(): configured_maximum(s) for s in settings if s}
    files = []
    for path in existing:
        drive = re.search(r"([A-Za-z]:)\\", path)
        if not drive:
            continue
        disk = shutil.disk_usage(drive[1] + "\\")
        files.append(PagingFile(by_drive.get(drive[1].upper()), disk.total, disk.free))
    return tuple(files)


def commit_room_gb() -> float:
    """Memory Windows can still hand out, in GB, graphics memory included."""
    info = _PerformanceInformation(cb=ctypes.sizeof(_PerformanceInformation))
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    if not psapi.GetPerformanceInfo(ctypes.byref(info), info.cb):
        raise WindowsCommitError(
            f"GetPerformanceInfo failed (error {ctypes.get_last_error()})"
        )
    page = info.PageSize
    return (
        room_left(
            ram_bytes=info.PhysicalTotal * page,
            limit_bytes=info.CommitLimit * page,
            used_bytes=info.CommitTotal * page,
            paging_files=_paging_files(),
        )
        / 1e9
    )
