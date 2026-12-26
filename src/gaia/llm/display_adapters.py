# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The display adapters Windows records in the registry, one walk for all readers."""

from __future__ import annotations

from typing import Any, Dict, Iterator, List

#: Windows' display-adapter class; each adapter's subkey names the adapter.
DISPLAY_CLASS_KEY = (
    r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
)


def iter_display_adapters(*extra_values: str) -> Iterator[Dict[str, Any]]:
    """Yield each adapter's ``DriverDesc`` and whichever *extra_values* it has.

    A subkey that can't be opened or has no ``DriverDesc`` ("Properties" and
    other non-adapter subkeys) is skipped; an extra value that can't be read is
    left out of that adapter's dict. Yields nothing when the class key can't be
    opened. Windows only: the caller checks the platform.
    """
    import winreg  # pylint: disable=import-error

    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, DISPLAY_CLASS_KEY)
    except OSError:
        return
    with root:
        index = 0
        while True:
            try:
                subkey = winreg.EnumKey(root, index)
            except OSError:
                return
            index += 1
            try:
                with winreg.OpenKey(root, subkey) as adapter:
                    values = {
                        "DriverDesc": winreg.QueryValueEx(adapter, "DriverDesc")[0]
                    }
                    for name in extra_values:
                        try:
                            values[name] = winreg.QueryValueEx(adapter, name)[0]
                        except OSError:
                            pass  # absent value: the caller decides what that means
            except OSError:
                continue
            yield values


_DISPLAY_CLASS_GUID = "{4d36e968-e325-11ce-bfc1-08002be10318}"
_CM_PRESENT_IN_CLASS = 0x100 | 0x200  # CM_GETIDLIST_FILTER_PRESENT | _CLASS


def present_display_adapter_ids() -> List[str]:
    """Device ids of the display adapters attached now, such as ``PCI\\VEN_1002...``.

    The registry also lists adapters that were removed. Windows only.
    """
    import ctypes

    cfgmgr = ctypes.WinDLL("cfgmgr32")
    size = ctypes.c_ulong(0)
    error = cfgmgr.CM_Get_Device_ID_List_SizeW(
        ctypes.byref(size), _DISPLAY_CLASS_GUID, _CM_PRESENT_IN_CLASS
    )
    ids = ctypes.create_unicode_buffer(max(1, size.value))
    if not error:
        error = cfgmgr.CM_Get_Device_ID_ListW(
            _DISPLAY_CLASS_GUID, ids, size, _CM_PRESENT_IN_CLASS
        )
    if error:
        raise OSError(f"Windows could not list the display adapters (error {error})")
    return [i for i in ids[:].split("\0") if i]
