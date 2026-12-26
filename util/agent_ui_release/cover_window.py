#!/usr/bin/env python
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Put a test GAIA window behind another window, the way it sits while a person works.

    python cover_window.py --home C:/gaia-test/h-rc3 --seconds 300

A window that has just started is in front, so a test driven right after a start never
sees what happens once something covers it: Chromium stops drawing it, and a click sent
to its page can be lost. This sends the test window to the bottom of the stack and lays a
plain window over it. Neither takes the focus or appears over the person's own windows.
It prints "covered" when ready; run it in the background and test meanwhile.

To prove a failure comes from the covering, repeat it with
``launch_isolated.py start --switch disable-features=CalculateNativeWinOcclusion``.

Standard library only; Windows only.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import sys
import time
from pathlib import Path

MIN_WIDTH = 500  # skips the tray helper and tooltips
MARGIN = 10
HWND_BOTTOM = 1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40
WS_POPUP = 0x80000000
WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW = 0x08000000, 0x80


def app_pid(home: Path) -> int:
    """The app launch_isolated.py started on this home."""
    state = home / "isolated-run.json"
    if not state.is_file():
        raise SystemExit(
            f"No run recorded at {state}. Start it with launch_isolated.py."
        )
    return int(json.loads(state.read_text(encoding="utf-8"))["pid"])


def cover_rect(rect, margin: int = MARGIN):
    """(x, y, width, height) that hides all of ``rect`` (left, top, right, bottom)."""
    left, top, right, bottom = rect
    return (
        left - margin,
        top - margin,
        right - left + 2 * margin,
        bottom - top + 2 * margin,
    )


def pick_window(windows):
    """The largest of ``(hwnd, rect)`` wide enough to be the app, else None."""
    wide = [w for w in windows if w[1][2] - w[1][0] > MIN_WIDTH]
    return max(
        wide,
        key=lambda w: (w[1][2] - w[1][0]) * (w[1][3] - w[1][1]),
        default=None,
    )


def _windows_of(user32, pid: int):
    from ctypes import wintypes as wt

    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        owner, rect = wt.DWORD(), wt.RECT()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if (
            owner.value == pid
            and user32.IsWindowVisible(hwnd)
            and not user32.IsIconic(hwnd)
        ):
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            found.append((hwnd, (rect.left, rect.top, rect.right, rect.bottom)))
        return True

    user32.EnumWindows(visit, 0)
    return found


def cover(pid: int, seconds: float) -> None:
    from ctypes import wintypes as wt

    user32 = ctypes.windll.user32
    user32.SetProcessDPIAware()
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, *[ctypes.c_int] * 4, wt.UINT]
    user32.CreateWindowExW.restype = wt.HWND
    target = pick_window(_windows_of(user32, pid))
    if target is None:
        raise SystemExit(f"Process {pid} shows no window to cover. Is it in the tray?")
    hwnd, rect = target
    x, y, width, height = cover_rect(rect)
    sheet = user32.CreateWindowExW(
        WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
        "Static",
        "GAIA test cover",
        WS_POPUP,
        x,
        y,
        width,
        height,
        None,
        None,
        None,
        None,
    )
    if not sheet:
        raise SystemExit("Windows refused to create the covering window.")
    still = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
    # Bottom twice: the app goes last, so the sheet ends up right above it.
    user32.SetWindowPos(sheet, HWND_BOTTOM, 0, 0, 0, 0, still | SWP_SHOWWINDOW)
    user32.SetWindowPos(hwnd, HWND_BOTTOM, 0, 0, 0, 0, still)
    print(f"covered window {hwnd} of process {pid}", flush=True)
    message, end = wt.MSG(), time.monotonic() + seconds
    while time.monotonic() < end:
        while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))
        time.sleep(0.05)


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    who = ap.add_mutually_exclusive_group(required=True)
    who.add_argument("--home", type=Path, help="the home launch_isolated.py started")
    who.add_argument("--pid", type=int, help="the app's main process")
    ap.add_argument("--seconds", type=float, default=300)
    a = ap.parse_args()
    if sys.platform != "win32":
        raise SystemExit("cover_window.py works on Windows only.")
    cover(a.pid or app_pid(a.home), a.seconds)


if __name__ == "__main__":
    main()
