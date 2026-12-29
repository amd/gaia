# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Detect keyboard and mouse activity during a gesture or focus change without reading any input data."""

import ctypes as ct
from contextlib import contextmanager
from ctypes import wintypes as wt

from gaia.computer.errors import ComputerError, UserInterrupted


class _Device(ct.Structure):
    _fields_ = [
        ("page", wt.USHORT),
        ("usage", wt.USHORT),
        ("flags", wt.DWORD),
        ("target", wt.HWND),
    ]


class _Header(ct.Structure):
    _fields_ = [
        ("kind", wt.DWORD),
        ("size", wt.DWORD),
        ("device", wt.HANDLE),
        ("param", wt.WPARAM),
    ]


def _focus_marker(previous, kind, device, tick):
    # Only a single device-less keyboard event can be attributed to SetFocus.
    # A mouse, a physical device or a second event is always a takeover.
    if previous is not None or kind != 1 or device:
        raise UserInterrupted("The user resumed control. Recheck the target when idle.")
    return tick


@contextmanager
def activity(*, focus=False):
    """Watch physical devices in this thread without reading key or pointer data.

    WinUI synthesizes device-less keyboard notifications while dragging a
    tab. Those update GetLastInputInfo just like a user's input. Read only
    RID_HEADER to distinguish the two. The gesture still validates cursor
    position, held modifiers, foreground ownership and cancellation.
    """
    user = ct.WinDLL("user32", use_last_error=True)

    def api(name, result, *args):
        fn = getattr(user, name)
        fn.restype, fn.argtypes = result, args
        return fn

    create = api(
        "CreateWindowExW",
        wt.HWND,
        wt.DWORD,
        wt.LPCWSTR,
        wt.LPCWSTR,
        wt.DWORD,
        ct.c_int,
        ct.c_int,
        ct.c_int,
        ct.c_int,
        wt.HWND,
        wt.HMENU,
        wt.HINSTANCE,
        ct.c_void_p,
    )
    destroy = api("DestroyWindow", wt.BOOL, wt.HWND)
    register = api(
        "RegisterRawInputDevices", wt.BOOL, ct.POINTER(_Device), wt.UINT, wt.UINT
    )
    registered = api(
        "GetRegisteredRawInputDevices",
        wt.UINT,
        ct.POINTER(_Device),
        ct.POINTER(wt.UINT),
        wt.UINT,
    )
    peek = api(
        "PeekMessageW", wt.BOOL, ct.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT
    )
    dispatch = api("DispatchMessageW", ct.c_ssize_t, ct.POINTER(wt.MSG))
    header = api(
        "GetRawInputData",
        wt.UINT,
        wt.HANDLE,
        wt.UINT,
        ct.c_void_p,
        ct.POINTER(wt.UINT),
        wt.UINT,
    )
    size = ct.sizeof(_Device)
    count = wt.UINT()
    if registered(None, ct.byref(count), size) or count.value:
        raise ComputerError(
            "Cannot monitor this action without changing existing input registration."
        )
    hwnd = create(0, "STATIC", None, 0, 0, 0, 0, 0, -3, None, None, None)
    if not hwnd:
        raise ComputerError("Windows could not watch for user input.")

    def devices(flags, target):
        return (_Device * 2)(_Device(1, 2, flags, target), _Device(1, 6, flags, target))

    def check():
        msg = wt.MSG()
        marker = None
        for _ in range(64):
            if not peek(ct.byref(msg), hwnd, 0xFF, 0xFF, 1):  # WM_INPUT
                return marker
            head = _Header()
            length = wt.UINT(ct.sizeof(head))
            copied = header(
                msg.lParam,
                0x10000005,
                ct.byref(head),
                ct.byref(length),
                ct.sizeof(head),
            )
            dispatch(ct.byref(msg))
            if focus and copied == ct.sizeof(head):
                marker = _focus_marker(marker, head.kind, head.device, msg.time)
                continue
            if copied == ct.sizeof(head) and not head.device:
                continue
            raise UserInterrupted(
                "User input interrupted the action. Check the current app before continuing."
            )
        raise UserInterrupted("Input queue is busy. Check the tab order.")

    try:
        if not register(devices(0x100, hwnd), 2, size):  # RIDEV_INPUTSINK
            raise ComputerError("Windows could not register for input notifications.")
        try:
            yield check
        finally:
            if not register(devices(1, None), 2, size):  # RIDEV_REMOVE
                raise ComputerError("Windows could not unregister input notifications.")
    finally:
        destroy(hwnd)
