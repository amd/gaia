# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Top-level windows on Windows: read, arrange, focus, close, and save/restore the layout.

Every call that touches another app's window is non-blocking (posted or
asynchronous) or runs on a bounded worker thread, so an app that has stopped
responding cannot stall the agent. Coordinates are physical pixels: each call
runs with a per-monitor DPI aware thread context.
"""

from __future__ import annotations

import ctypes
import io
import os
import sys
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from gaia.computer.errors import ComputerError, NotFound, NotSupported
from gaia.computer.gate import GAIA_APPS, TIER_NEVER, app_key, tier_of
from gaia.computer.model import (
    ActionSpec,
    Level,
    PropertySpec,
    Provider,
    Resource,
    Risk,
    split_address,
)
from gaia.logger import get_logger

log = get_logger(__name__)

Rect = Tuple[int, int, int, int]
WINDOW_STATES = ("normal", "minimized", "maximized")
TITLE_LIMIT = 60
#: Longest edge of a window capture sent to the vision model.
CAPTURE_MAX_WIDTH = 1280
CLOSE_TIMEOUT = 5.0
#: How long a layout restore pass may take before it is reported as stuck.
RESTORE_PASS_TIMEOUT = 15.0
#: Pixels a restored rectangle may differ by (DPI rounding).
RECT_TOLERANCE = 2
_SKIP_CLASSES = frozenset(
    {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
)
_FRAME_HOST = "applicationframehost"
#: What may be shown about a window of an app GAIA never touches: never its title.
PUBLIC = (
    "app",
    "state",
    "monitor",
    "x",
    "y",
    "width",
    "height",
    "order",
    "focused",
    "controllable",
)
#: The ``focus`` field of a layout restore.
FOCUS_RETURNED = "returned"
FOCUS_LEFT = "left as it is"
_UNKNOWN_NOTE = (
    "GAIA cannot tell which app this window belongs to, so it does not move, "
    "focus or close it."
)
_ADMIN_NOTE = (
    "This window runs as administrator; GAIA cannot move, focus or close it. "
    "Ask the user to do it."
)


# -- pure helpers (no Windows calls; unit-tested on every OS) ----------------


def truncate_title(title: str, limit: int = TITLE_LIMIT) -> str:
    """Shorten a window title to *limit* characters, marking the cut."""
    title = " ".join(str(title or "").split())
    return title if len(title) <= limit else title[: limit - 1].rstrip() + "…"


def parse_bounds(value: Any) -> Tuple[int, int, int, int]:
    """``"x,y,width,height"`` (or a list or dict of them) -> four ints.

    Raises :class:`NotSupported` naming the expected form.
    """
    try:
        if isinstance(value, dict):
            parts = [value[k] for k in ("x", "y", "width", "height")]
        elif isinstance(value, (list, tuple)):
            parts = list(value)
        else:
            parts = str(value).replace(";", ",").split(",")
        if len(parts) != 4:
            raise ValueError(f"{len(parts)} numbers")
        x, y, w, h = (int(round(float(str(p).strip()))) for p in parts)
    except (KeyError, TypeError, ValueError) as e:
        raise NotSupported(
            f"bounds must be 'x,y,width,height' in pixels, e.g. '100,80,1200,800'; got {value!r}."
        ) from e
    if w <= 0 or h <= 0:
        raise NotSupported(f"bounds width and height must be positive; got {value!r}.")
    return x, y, w, h


def format_bounds(x: int, y: int, w: int, h: int) -> str:
    return f"{x},{y},{w},{h}"


def rect_to_bounds(rect: Rect) -> str:
    left, top, right, bottom = rect
    return format_bounds(left, top, right - left, bottom - top)


@dataclass(frozen=True)
class Monitor:
    """One display, in physical pixels."""

    rect: Rect
    work: Rect
    primary: bool
    #: Windows' own display number (DISPLAY2 is 2), as Settings shows it.
    number: int = 0


def display_number(device: str) -> int:
    """Device name ending DISPLAY2 -> 2, the number the display provider uses."""
    digits = "".join(ch for ch in device.rsplit("DISPLAY", 1)[-1] if ch.isdigit())
    if not digits:
        raise ComputerError(f"Unexpected display device name {device!r}.")
    return int(digits)


def order_monitors(monitors: Sequence[Monitor]) -> List[Monitor]:
    """Monitors in Windows' display-number order."""
    return sorted(monitors, key=lambda m: (m.number, not m.primary, m.rect[0]))


def monitor_of(rect: Rect, monitors: Sequence[Monitor]) -> Monitor:
    """The monitor holding most of *rect* (nearest when off-screen)."""
    return monitors[monitor_index(rect, monitors) - 1]


def monitor_numbered(number: int, monitors: Sequence[Monitor]) -> Monitor:
    for m in monitors:
        if m.number == number:
            return m
    raise NotSupported(
        f"There is no monitor {number}; this PC's monitors are "
        f"{', '.join(str(m.number) for m in monitors)}."
    )


def _overlap(a: Rect, b: Rect) -> int:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(0, w) * max(0, h)


def monitor_index(rect: Rect, monitors: Sequence[Monitor]) -> int:
    """1-based index of the monitor holding most of *rect* (nearest when off-screen)."""
    if not monitors:
        raise ComputerError("Windows reported no monitors.")
    best = max(range(len(monitors)), key=lambda i: _overlap(rect, monitors[i].rect))
    if _overlap(rect, monitors[best].rect) > 0:
        return best + 1
    cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2

    def distance(i: int) -> float:
        m = monitors[i].rect
        dx = max(m[0] - cx, 0, cx - m[2])
        dy = max(m[1] - cy, 0, cy - m[3])
        return dx * dx + dy * dy

    return min(range(len(monitors)), key=distance) + 1


def map_rect_to_monitor(rect: Rect, src_work: Rect, dst_work: Rect) -> Rect:
    """Move *rect* to another monitor's work area, keeping its relative position.

    The size is kept when it fits and shrunk to the work area when it does not;
    the position keeps the same share of the free space, so a window at the
    right edge stays at the right edge.
    """
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    dw, dh = dst_work[2] - dst_work[0], dst_work[3] - dst_work[1]
    nw, nh = min(w, dw), min(h, dh)

    def share(pos: int, size: int, lo: int, hi: int) -> float:
        free = (hi - lo) - size
        if free <= 0:
            return 0.0
        return min(1.0, max(0.0, (pos - lo) / free))

    fx = share(rect[0], w, src_work[0], src_work[2])
    fy = share(rect[1], h, src_work[1], src_work[3])
    left = dst_work[0] + round(fx * (dw - nw))
    top = dst_work[1] + round(fy * (dh - nh))
    return (left, top, left + nw, top + nh)


def to_workspace(rect: Rect, monitor: Monitor) -> Rect:
    """Screen -> workspace coordinates, which window placements are stored in."""
    dx, dy = monitor.work[0] - monitor.rect[0], monitor.work[1] - monitor.rect[1]
    return (rect[0] - dx, rect[1] - dy, rect[2] - dx, rect[3] - dy)


def from_workspace(rect: Rect, monitor: Monitor) -> Rect:
    dx, dy = monitor.work[0] - monitor.rect[0], monitor.work[1] - monitor.rect[1]
    return (rect[0] + dx, rect[1] + dy, rect[2] + dx, rect[3] + dy)


def same_rect(a: Sequence[int], b: Sequence[int], tol: int = RECT_TOLERANCE) -> bool:
    return len(a) == len(b) and all(abs(int(x) - int(y)) <= tol for x, y in zip(a, b))


def relative_order(wanted: Sequence[int], current: Sequence[int]) -> List[int]:
    """The members of *wanted* in the order they appear in *current*."""
    keep = set(wanted)
    return [h for h in current if h in keep]


def _truthy(value: Any) -> bool:
    text = str(value).strip().casefold()
    if text in ("true", "on", "yes", "1"):
        return True
    if text in ("false", "off", "no", "0"):
        return False
    raise NotSupported(f"focused must be true or false; got {value!r}.")


def add_hint(
    resource: Resource,
    app: Optional[str],
    hint_fn: Optional[Callable[[str], Optional[str]]],
) -> Resource:
    """Append the hint for *app* to the resource's note. A failing hint is an error."""
    if hint_fn is None or not app:
        return resource
    try:
        hint = hint_fn(app)
    except Exception as e:  # noqa: BLE001 — any failure of the caller's hook, re-raised
        raise ComputerError(
            f"Looking up the hint for app {app!r} failed: {type(e).__name__}: {e}. "
            "This is a fault in GAIA's app hints, not in the app."
        ) from e
    if hint:
        hint = str(hint).strip()
        resource.note = f"{resource.note} {hint}".strip() if resource.note else hint
    return resource


def frame_cache_answer(
    cached: Optional[Tuple[int, int, str]],
    frame_pid: int,
    exe_of: Callable[[int], Optional[str]],
) -> Optional[str]:
    """The cached app of a Store-app frame, only if its content process still runs it.

    A frame handle can be reused for another app; the cache answers only while
    the same frame host and the same content process, running the same
    program, are still there.
    """
    if not cached or cached[0] != frame_pid:
        return None
    _, inner_pid, app = cached
    exe = exe_of(inner_pid)
    return app if exe is not None and app_key(exe) == app else None


def eligible_for_focus(w: "WindowInfo") -> bool:
    """Whether GAIA may hand the focus to this window on its own initiative."""
    return (
        bool(w.app)
        and tier_of(w.app) != TIER_NEVER
        and w.controllable
        and w.state != "minimized"
    )


def _match(query: str, *texts: Any) -> bool:
    if not query:
        return True
    hay = " ".join(str(t) for t in texts).casefold().replace("_", " ")
    return all(word in hay for word in query.casefold().replace("_", " ").split())


# -- Windows bindings --------------------------------------------------------

SW_MAXIMIZE = 3
SW_SHOWNOACTIVATE = 4
SW_MINIMIZE = 6
SW_SHOWMINNOACTIVE = 7
SW_RESTORE = 9
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x2, 0x4, 0x10
SWP_ASYNCWINDOWPOS = 0x4000
WPF_ASYNCWINDOWPLACEMENT = 0x4
WM_CLOSE = 0x0010
GW_OWNER = 4
GA_ROOTOWNER = 3
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_TOPMOST = 0x80, 0x40000, 0x8
DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x8
TOKEN_ELEVATION_CLASS = 20
PW_RENDERFULLCONTENT = 2
DPI_PER_MONITOR_V2 = -4
HWND_TOP = 0

_api_lock = threading.Lock()
_api_cache: Dict[str, Any] = {}


def _api() -> Any:
    """Private, fully prototyped DLL handles (never the shared ``ctypes.windll`` ones)."""
    with _api_lock:
        if "api" in _api_cache:
            return _api_cache["api"]
        if sys.platform != "win32":
            raise NotSupported("Window control is only available on Windows.")
        from ctypes import wintypes as wt

        class WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [
                ("length", wt.UINT),
                ("flags", wt.UINT),
                ("showCmd", wt.UINT),
                ("ptMinPosition", wt.POINT),
                ("ptMaxPosition", wt.POINT),
                ("rcNormalPosition", wt.RECT),
            ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wt.DWORD),
                ("rcMonitor", wt.RECT),
                ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD),
                ("szDevice", wt.WCHAR * 32),
            ]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wt.DWORD),
                ("biWidth", wt.LONG),
                ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD),
                ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG),
                ("biYPelsPerMeter", wt.LONG),
                ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD),
            ]

        u = ctypes.WinDLL("user32", use_last_error=True)
        g = ctypes.WinDLL("gdi32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        a = ctypes.WinDLL("advapi32", use_last_error=True)
        d = ctypes.WinDLL("dwmapi", use_last_error=True)
        H, B, I, U = wt.HWND, wt.BOOL, ctypes.c_int, wt.UINT
        enum_proc = ctypes.WINFUNCTYPE(B, H, wt.LPARAM)
        mon_proc = ctypes.WINFUNCTYPE(
            B, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM
        )

        def proto(dll, name, res, *args):
            fn = getattr(dll, name)
            fn.restype, fn.argtypes = res, list(args)
            return fn

        api = type("WinApi", (), {})()
        api.wt = wt
        api.WINDOWPLACEMENT, api.MONITORINFO = WINDOWPLACEMENT, MONITORINFO
        api.BITMAPINFOHEADER = BITMAPINFOHEADER
        api.enum_proc, api.mon_proc = enum_proc, mon_proc
        for name, res, args in (
            ("EnumWindows", B, (enum_proc, wt.LPARAM)),
            ("EnumChildWindows", B, (H, enum_proc, wt.LPARAM)),
            ("IsWindow", B, (H,)),
            ("IsWindowVisible", B, (H,)),
            ("IsIconic", B, (H,)),
            ("IsZoomed", B, (H,)),
            ("IsHungAppWindow", B, (H,)),
            ("GetWindowTextLengthW", I, (H,)),
            ("GetWindowTextW", I, (H, wt.LPWSTR, I)),
            ("GetClassNameW", I, (H, wt.LPWSTR, I)),
            ("GetWindow", H, (H, U)),
            ("GetAncestor", H, (H, U)),
            ("GetWindowLongPtrW", ctypes.c_ssize_t, (H, I)),
            ("GetWindowThreadProcessId", wt.DWORD, (H, ctypes.POINTER(wt.DWORD))),
            ("GetForegroundWindow", H, ()),
            ("GetWindowPlacement", B, (H, ctypes.POINTER(WINDOWPLACEMENT))),
            ("SetWindowPlacement", B, (H, ctypes.POINTER(WINDOWPLACEMENT))),
            ("GetWindowRect", B, (H, ctypes.POINTER(wt.RECT))),
            ("ShowWindowAsync", B, (H, I)),
            ("SetWindowPos", B, (H, H, I, I, I, I, U)),
            ("PostMessageW", B, (H, U, wt.WPARAM, wt.LPARAM)),
            ("AttachThreadInput", B, (wt.DWORD, wt.DWORD, B)),
            ("SetForegroundWindow", B, (H,)),
            ("EnumDisplayMonitors", B, (wt.HDC, ctypes.c_void_p, mon_proc, wt.LPARAM)),
            ("GetMonitorInfoW", B, (wt.HMONITOR, ctypes.POINTER(MONITORINFO))),
            ("GetWindowDC", wt.HDC, (H,)),
            ("ReleaseDC", I, (H, wt.HDC)),
            ("PrintWindow", B, (H, wt.HDC, U)),
            ("GetWindowDpiAwarenessContext", ctypes.c_void_p, (H,)),
            ("SetThreadDpiAwarenessContext", ctypes.c_void_p, (ctypes.c_void_p,)),
        ):
            setattr(api, name, proto(u, name, res, *args))
        for name, res, args in (
            ("CreateCompatibleDC", wt.HDC, (wt.HDC,)),
            ("CreateCompatibleBitmap", wt.HBITMAP, (wt.HDC, I, I)),
            ("SelectObject", wt.HGDIOBJ, (wt.HDC, wt.HGDIOBJ)),
            (
                "GetDIBits",
                I,
                (
                    wt.HDC,
                    wt.HBITMAP,
                    U,
                    U,
                    ctypes.c_void_p,
                    ctypes.POINTER(BITMAPINFOHEADER),
                    U,
                ),
            ),
            ("DeleteObject", B, (wt.HGDIOBJ,)),
            ("DeleteDC", B, (wt.HDC,)),
        ):
            setattr(api, name, proto(g, name, res, *args))
        for name, res, args in (
            ("GetCurrentThreadId", wt.DWORD, ()),
            ("GetCurrentProcess", wt.HANDLE, ()),
            ("OpenProcess", wt.HANDLE, (wt.DWORD, B, wt.DWORD)),
            ("CloseHandle", B, (wt.HANDLE,)),
            (
                "QueryFullProcessImageNameW",
                B,
                (wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)),
            ),
        ):
            setattr(api, name, proto(k, name, res, *args))
        api.OpenProcessToken = proto(
            a,
            "OpenProcessToken",
            B,
            wt.HANDLE,
            wt.DWORD,
            ctypes.POINTER(wt.HANDLE),
        )
        api.GetTokenInformation = proto(
            a,
            "GetTokenInformation",
            B,
            wt.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wt.DWORD,
            ctypes.POINTER(wt.DWORD),
        )
        api.DwmGetWindowAttribute = proto(
            d,
            "DwmGetWindowAttribute",
            ctypes.c_long,
            H,
            wt.DWORD,
            ctypes.c_void_p,
            wt.DWORD,
        )
        _api_cache["api"] = api
        return api


class _DpiAware:
    """Run the enclosed calls with a per-monitor DPI aware thread context."""

    def __init__(self) -> None:
        self._old: Optional[int] = None

    def __enter__(self) -> "_DpiAware":
        api = _api()
        self._old = api.SetThreadDpiAwarenessContext(DPI_PER_MONITOR_V2)
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._old:
            _api().SetThreadDpiAwarenessContext(self._old)


def _print_area(api: Any, desk: Any, hwnd: int) -> Tuple[Rect, Tuple[int, int]]:
    """Measure both the desktop frame and the surface the window will paint.

    PrintWindow asks the owner to draw. A DPI-virtualized app can paint a
    96-DPI image even though our cursor and window rectangle use screen pixels.
    Read its native size on this capture thread only. Never scale its origin.
    """
    frame = desk.rect(hwnd)
    left, top, right, bottom = frame
    if right <= left or bottom <= top:
        raise ComputerError(f"window:{hwnd} has no visible area to capture.")
    context = api.GetWindowDpiAwarenessContext(hwnd)
    if not context:
        raise ComputerError("Could not determine the window's display scaling.")
    previous = api.SetThreadDpiAwarenessContext(context)
    if not previous:
        raise ComputerError("Could not measure the window in its own coordinates.")
    try:
        x, y, end_x, end_y = desk.rect(hwnd)
    finally:
        if not api.SetThreadDpiAwarenessContext(previous):
            raise ComputerError("Could not restore the capture coordinate system.")
    if end_x <= x or end_y <= y:
        raise ComputerError("The window has no readable drawing surface.")
    return frame, (end_x - x, end_y - y)


class _Abandoned(Exception):
    """The caller was already told this work failed; stop before changing more."""


def _bounded(
    fn: Callable[[], Any],
    timeout: float,
    what: str,
    abandon: Optional[threading.Event] = None,
) -> Any:
    """Run *fn* on a daemon thread; raise instead of waiting past *timeout*.

    *abandon* is set on timeout, so work that checks it stops changing things.
    """
    future: "Future[Any]" = Future()

    def run() -> None:
        try:
            with _DpiAware():
                future.set_result(fn())
        except BaseException as e:  # noqa: BLE001 — handed to the caller's thread
            future.set_exception(e)

    threading.Thread(target=run, name="gaia-computer-window", daemon=True).start()
    try:
        return future.result(timeout=timeout)
    except TimeoutError as e:
        if abandon is not None:
            abandon.set()
        raise ComputerError(
            f"{what} did not finish within {timeout:.0f} s; an app may not be "
            "responding. Try again, or close the app that is not responding."
        ) from e


def _until(predicate: Callable[[], bool], timeout: float, step: float = 0.03) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        if predicate():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)


def _foreground_is(hwnd: int) -> bool:
    api = _api()
    fg = api.GetForegroundWindow()
    return bool(fg) and int(api.GetAncestor(fg, GA_ROOTOWNER) or fg) == hwnd


def _activate(hwnd: int, *, reshow: bool) -> bool:
    """Make *hwnd* the foreground window. Returns whether it is, read back.

    *reshow* allows the last resort of minimizing and restoring the window,
    which flickers it; only for a window the caller asked to bring forward.
    """
    api = _api()
    if api.IsIconic(hwnd):
        api.ShowWindowAsync(hwnd, SW_RESTORE)
        _until(lambda: not api.IsIconic(hwnd), 2.0)
        if _until(lambda: _foreground_is(hwnd), 0.5):
            return True
    if _foreground_is(hwnd):
        return True
    # A background process may not take the foreground; borrow the input
    # queue of the window that has it, which Windows allows.
    fg = api.GetForegroundWindow()
    me = api.GetCurrentThreadId()
    fg_thread = api.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = False
    if fg_thread and fg_thread != me and not api.IsHungAppWindow(fg):
        attached = bool(api.AttachThreadInput(me, fg_thread, True))
    try:
        api.SetWindowPos(
            hwnd, HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_ASYNCWINDOWPOS
        )
        api.SetForegroundWindow(hwnd)
    finally:
        if attached:
            api.AttachThreadInput(me, fg_thread, False)
    if _until(lambda: _foreground_is(hwnd), 0.4):
        return True
    if not reshow:
        return False
    # Store-app frames refuse SetForegroundWindow but take the focus when restored.
    api.ShowWindowAsync(hwnd, SW_MINIMIZE)
    _until(lambda: bool(api.IsIconic(hwnd)), 1.0)
    api.ShowWindowAsync(hwnd, SW_RESTORE)
    return _until(lambda: _foreground_is(hwnd), 1.5)


# -- reading windows ---------------------------------------------------------


@dataclass
class WindowInfo:
    hwnd: int
    pid: int
    app: Optional[str]
    title: str
    state: str
    rect: Rect
    #: Where the window goes when restored, in screen coordinates.
    normal: Rect
    monitor: int
    order: int
    focused: bool
    controllable: bool
    topmost: bool


class _Desktop:
    """Reads the desktop. One instance per provider; caches are per-hwnd and per-pid."""

    def __init__(self) -> None:
        #: frame hwnd -> (frame-host pid, content pid, app), last seen attached.
        self._frame_app: Dict[int, Tuple[int, int, str]] = {}
        self._elevated_self: Optional[bool] = None

    # -- processes -----------------------------------------------------------

    def pid_of(self, hwnd: int) -> int:
        api = _api()
        pid = api.wt.DWORD()
        api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def exe_of_pid(self, pid: int) -> Optional[str]:
        api = _api()
        handle = api.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            size = api.wt.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if not api.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return None
            return buf.value
        finally:
            api.CloseHandle(handle)

    def _token_elevated(self, process_handle: Any) -> Optional[bool]:
        """True/False, or None when the token cannot be opened (a higher-integrity process)."""
        api = _api()
        token = api.wt.HANDLE()
        if not api.OpenProcessToken(process_handle, TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            value = api.wt.DWORD()
            size = api.wt.DWORD()
            if not api.GetTokenInformation(
                token, TOKEN_ELEVATION_CLASS, ctypes.byref(value), 4, ctypes.byref(size)
            ):
                return None
            return bool(value.value)
        finally:
            api.CloseHandle(token)

    def self_elevated(self) -> bool:
        if self._elevated_self is None:
            self._elevated_self = bool(self._token_elevated(_api().GetCurrentProcess()))
        return self._elevated_self

    def controllable_pid(self, pid: int) -> bool:
        """False when the process runs elevated and GAIA does not."""
        if self.self_elevated():
            return True
        api = _api()
        handle = api.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            elevated = self._token_elevated(handle)
        finally:
            api.CloseHandle(handle)
        return elevated is False

    def app_of_window(self, hwnd: int, pid: int) -> Optional[str]:
        """The app behind a window, looking through the Store-app frame host."""
        exe = self.exe_of_pid(pid)
        if exe is None:
            return None
        key = app_key(exe)
        if key == "soffice.bin":
            from gaia.computer.providers.windows.libreoffice import window_component

            return window_component(exe, self.title(hwnd)) or key
        if key != _FRAME_HOST:
            return key
        api = _api()
        found: List[int] = []

        def child(h: int, _: int) -> bool:
            other = self.pid_of(h)
            if other and other != pid:
                found.append(other)
                return False
            return True

        api.EnumChildWindows(hwnd, api.enum_proc(child), 0)
        if found:
            inner = self.exe_of_pid(found[0])
            if inner is None:
                return None
            self._frame_app[hwnd] = (pid, found[0], app_key(inner))
            return app_key(inner)
        # A minimized Store app detaches its content window from the frame.
        return frame_cache_answer(self._frame_app.get(hwnd), pid, self.exe_of_pid)

    # -- geometry --------------------------------------------------------------

    def monitors(self) -> List[Monitor]:
        api = _api()
        out: List[Monitor] = []

        def each(hmon: Any, _hdc: Any, _rect: Any, _lp: int) -> bool:
            info = api.MONITORINFO()
            info.cbSize = ctypes.sizeof(info)
            if api.GetMonitorInfoW(hmon, ctypes.byref(info)):
                m, w = info.rcMonitor, info.rcWork
                out.append(
                    Monitor(
                        (m.left, m.top, m.right, m.bottom),
                        (w.left, w.top, w.right, w.bottom),
                        bool(info.dwFlags & 1),
                        display_number(info.szDevice),
                    )
                )
            return True

        api.EnumDisplayMonitors(None, None, api.mon_proc(each), 0)
        if not out:
            raise ComputerError("Windows reported no monitors.")
        return order_monitors(out)

    def placement(self, hwnd: int) -> Any:
        api = _api()
        p = api.WINDOWPLACEMENT()
        p.length = ctypes.sizeof(p)
        if not api.GetWindowPlacement(hwnd, ctypes.byref(p)):
            raise ComputerError(
                f"Windows could not read the placement of window:{hwnd}; it may have just closed."
            )
        return p

    def rect(self, hwnd: int) -> Rect:
        api = _api()
        r = api.wt.RECT()
        api.GetWindowRect(hwnd, ctypes.byref(r))
        return (r.left, r.top, r.right, r.bottom)

    def state(self, hwnd: int) -> str:
        api = _api()
        if api.IsIconic(hwnd):
            return "minimized"
        if api.IsZoomed(hwnd):
            return "maximized"
        return "normal"

    def normal_rect(self, hwnd: int, monitors: Sequence[Monitor]) -> Rect:
        """Where the window sits when restored, in screen coordinates."""
        r = self.placement(hwnd).rcNormalPosition
        ws = (r.left, r.top, r.right, r.bottom)
        return from_workspace(ws, monitor_of(ws, monitors))

    # -- listing ---------------------------------------------------------------

    def foreground_root(self) -> int:
        api = _api()
        fg = api.GetForegroundWindow()
        if not fg:
            return 0
        return int(api.GetAncestor(fg, GA_ROOTOWNER) or fg)

    def _listable(self, hwnd: int) -> bool:
        api = _api()
        if not api.IsWindowVisible(hwnd) or not api.GetWindowTextLengthW(hwnd):
            return False
        if api.GetWindow(hwnd, GW_OWNER):
            return False
        cloaked = api.wt.DWORD()
        if (
            api.DwmGetWindowAttribute(
                hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
            )
            == 0
            and cloaked.value
        ):
            return False
        cls = ctypes.create_unicode_buffer(64)
        api.GetClassNameW(hwnd, cls, 64)
        if cls.value in _SKIP_CLASSES:
            return False
        ex = api.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        if ex & WS_EX_TOOLWINDOW and not ex & WS_EX_APPWINDOW:
            return False
        return True

    def handles(self) -> List[int]:
        """Listable top-level windows, front to back, GAIA's own excluded."""
        api = _api()
        raw: List[int] = []

        def each(h: int, _: int) -> bool:
            raw.append(int(h))
            return True

        api.EnumWindows(api.enum_proc(each), 0)
        own = os.getpid()
        out = []
        for h in raw:
            # GetWindowTextLengthW sends a synchronous message for windows
            # in our process. A pointer overlay thread can be waiting for its
            # next target instead of pumping messages between rapid clicks.
            pid = self.pid_of(h)
            if not pid or pid == own or not self._listable(h):
                continue
            out.append(h)
        return out

    def title(self, hwnd: int) -> str:
        api = _api()
        buf = ctypes.create_unicode_buffer(512)
        api.GetWindowTextW(hwnd, buf, 512)
        return buf.value

    def info(
        self,
        hwnd: int,
        order: int,
        monitors: Sequence[Monitor],
        foreground: int,
    ) -> WindowInfo:
        api = _api()
        pid = self.pid_of(hwnd)
        state = self.state(hwnd)
        normal = self.normal_rect(hwnd, monitors)
        rect = normal if state == "minimized" else self.rect(hwnd)
        ex = api.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        return WindowInfo(
            hwnd=hwnd,
            pid=pid,
            app=self.app_of_window(hwnd, pid),
            title=self.title(hwnd),
            state=state,
            rect=rect,
            normal=normal,
            monitor=monitor_of(rect, monitors).number,
            order=order,
            focused=hwnd == foreground,
            controllable=self.controllable_pid(pid),
            topmost=bool(ex & WS_EX_TOPMOST),
        )

    def windows(self) -> List[WindowInfo]:
        monitors = self.monitors()
        fg = self.foreground_root()
        out = []
        for h in self.handles():
            try:
                w = self.info(h, len(out) + 1, monitors, fg)
            except ComputerError:
                if _api().IsWindow(h):
                    raise
                continue  # closed while being read
            if w.app in GAIA_APPS:
                continue
            out.append(w)
        return out

    def find_one(self, hwnd: int) -> WindowInfo:
        for w in self.windows():
            if w.hwnd == hwnd:
                return w
        raise NotFound(f"window:{hwnd}", "The window may have closed.")


def _hwnd_of(address: str) -> int:
    kind, key = split_address(address)
    if kind != "window" or not key.isdigit():
        raise NotFound(address)
    return int(key)


# -- the provider ------------------------------------------------------------


class WindowProvider(Provider):
    """Top-level app windows: state, monitor, position, stacking order and focus."""

    kinds = ("window",)
    level = Level.SYSTEM
    app_bound = True
    scopes = ("layout",)

    def __init__(
        self, hint_fn: Optional[Callable[[str], Optional[str]]] = None
    ) -> None:
        """Args:
        hint_fn: App key -> one sentence for the model about that app (for
            example, that a connector reaches it better), or None.
        """
        self._desk = _Desktop()
        self._hint_fn = hint_fn
        self._lock = threading.Lock()

    def available(self) -> bool:
        if sys.platform != "win32":
            return False
        _api()
        return True

    # -- reading -------------------------------------------------------------

    def _read(self, fn: Callable[[], Any]) -> Any:
        with _DpiAware():
            return fn()

    def _resource(self, w: WindowInfo) -> Resource:
        left, top, right, bottom = w.rect
        props: Dict[str, Any] = {
            "app": w.app or "unknown",
            "title": truncate_title(w.title),
            "state": w.state,
            "monitor": w.monitor,
            "x": left,
            "y": top,
            "width": right - left,
            "height": bottom - top,
            "order": w.order,
            "focused": w.focused,
            "controllable": w.controllable,
        }
        r = Resource(
            f"window:{w.hwnd}",
            truncate_title(w.title),
            props,
            public=list(PUBLIC),
            content=["title"],
        )
        if not w.app:
            props["controllable"] = False
            r.note = _UNKNOWN_NOTE
        elif w.controllable:
            r.settable = ["state", "monitor", "focused", "bounds"]
            r.actions = ["raise", "close"]
        else:
            r.note = _ADMIN_NOTE
        return add_hint(r, w.app, self._hint_fn)

    def find(self, kind: str, query: str) -> List[Resource]:
        windows = self._read(self._desk.windows)
        return [
            self._resource(w)
            for w in windows
            if _match(
                query,
                w.app,
                w.title,
                w.state,
                "focused" if w.focused else "",
                f"monitor {w.monitor}",
            )
        ]

    def describe(self, address: str) -> Resource:
        hwnd = _hwnd_of(address)
        return self._resource(self._read(lambda: self._desk.find_one(hwnd)))

    def property_spec(self, address: str, name: str) -> Optional[PropertySpec]:
        if name == "state":
            return PropertySpec("state", settable=True, values=WINDOW_STATES)
        if name == "monitor":
            return PropertySpec(
                "monitor", settable=True, description="1-based monitor number"
            )
        if name == "focused":
            return PropertySpec("focused", settable=True, values=(True, False))
        if name == "bounds":
            return PropertySpec(
                "bounds",
                settable=True,
                description="'x,y,width,height' in physical pixels",
            )
        if name in ("app", "title", "x", "y", "width", "height", "order"):
            return PropertySpec(name)
        if name == "controllable":
            return PropertySpec(name)
        return None

    def action_spec(self, address: str, name: str) -> Optional[ActionSpec]:
        if name == "raise":
            return ActionSpec(
                "raise", Risk.REVERSIBLE, description="Bring to the front and focus."
            )
        if name == "close":
            return ActionSpec(
                "close",
                Risk.CONSEQUENTIAL,
                description="Ask the window to close, as its X button does; the app may "
                "ask to save first.",
            )
        return None

    def get(self, address: str, name: str) -> Any:
        hwnd = _hwnd_of(address)
        w = self._read(lambda: self._desk.find_one(hwnd))
        if name == "bounds":
            return rect_to_bounds(w.rect)
        props = self._resource(w).properties
        if name not in props:
            raise NotSupported(f"{address} has no property {name!r}.")
        return props[name]

    def app_of(self, address: str) -> Optional[str]:
        hwnd = _hwnd_of(address)

        def read() -> Optional[str]:
            api = _api()
            if not api.IsWindow(hwnd):
                return None
            return self._desk.app_of_window(hwnd, self._desk.pid_of(hwnd))

        return self._read(read)

    # -- changing --------------------------------------------------------------

    def _controllable(self, address: str) -> WindowInfo:
        hwnd = _hwnd_of(address)
        w = self._read(lambda: self._desk.find_one(hwnd))
        if not w.app:
            raise NotSupported(f"{address}: {_UNKNOWN_NOTE}")
        if not w.controllable:
            raise NotSupported(f"{address}: {_ADMIN_NOTE}")
        if _api().IsHungAppWindow(hwnd):
            raise ComputerError(
                f"The {w.app or 'app'} window is not responding, so GAIA cannot change it. "
                "Wait for the app to respond, or ask the user to close it."
            )
        return w

    def _in_front(self, hwnd: int) -> bool:
        """Focused and above every window that is not always-on-top."""
        if self._desk.foreground_root() != hwnd:
            return False
        for w in self._desk.windows():
            if not w.topmost:
                return w.hwnd == hwnd
        return False

    def _focus(self, hwnd: int) -> None:
        if not _activate(hwnd, reshow=True):
            raise ComputerError(
                f"Windows did not let GAIA bring window:{hwnd} to the front. Ask the "
                "user to click it."
            )

    def _place(self, hwnd: int, normal: Rect, show: int, monitors: Sequence[Monitor]):
        api = _api()
        p = self._desk.placement(hwnd)
        ws = to_workspace(normal, monitor_of(normal, monitors))
        r = p.rcNormalPosition
        r.left, r.top, r.right, r.bottom = ws
        p.showCmd = show
        p.flags = WPF_ASYNCWINDOWPLACEMENT
        if not api.SetWindowPlacement(hwnd, ctypes.byref(p)):
            raise ComputerError(
                f"Windows refused to move window:{hwnd} (error {ctypes.get_last_error()})."
            )

    def set(self, address: str, name: str, value: Any) -> Any:
        w = self._controllable(address)
        hwnd = w.hwnd
        api = _api()

        def run() -> Any:
            if name == "state":
                state = str(value).strip().casefold()
                if state not in WINDOW_STATES:
                    raise NotSupported(
                        f"state must be one of {', '.join(WINDOW_STATES)}; got {value!r}."
                    )
                if state == w.state:
                    return state
                if state == "minimized":
                    api.ShowWindowAsync(hwnd, SW_MINIMIZE)
                elif state == "maximized":
                    api.ShowWindowAsync(hwnd, SW_MAXIMIZE)
                else:
                    self._place(
                        hwnd, w.normal, SW_SHOWNOACTIVATE, self._desk.monitors()
                    )
                return state
            if name == "monitor":
                monitors = self._desk.monitors()
                try:
                    target = int(float(str(value).strip()))
                except ValueError as e:
                    raise NotSupported(
                        f"monitor must be a display number; got {value!r}."
                    ) from e
                dst = monitor_numbered(target, monitors)
                if target == w.monitor:
                    return target
                src = monitor_of(w.normal, monitors)
                moved = map_rect_to_monitor(w.normal, src.work, dst.work)
                if w.state == "maximized":
                    # A maximized window stays maximized on its new monitor.
                    self._place(hwnd, moved, SW_SHOWNOACTIVATE, monitors)
                    _until(lambda: not api.IsZoomed(hwnd), 2.0)
                    api.ShowWindowAsync(hwnd, SW_MAXIMIZE)
                else:
                    show = (
                        SW_SHOWMINNOACTIVE
                        if w.state == "minimized"
                        else SW_SHOWNOACTIVATE
                    )
                    self._place(hwnd, moved, show, monitors)
                return target
            if name == "focused":
                want = _truthy(value)
                if want:
                    self._focus(hwnd)
                    return True
                if not w.focused:
                    return False
                others = [
                    o.hwnd
                    for o in self._desk.windows()
                    if o.hwnd != hwnd and eligible_for_focus(o)
                ]
                if not others:
                    raise NotSupported(
                        "The focus could not be moved: no other open window is one "
                        "GAIA may focus. Focus a specific window instead."
                    )
                self._focus(others[0])
                return False
            if name == "bounds":
                x, y, width, height = parse_bounds(value)
                if w.state == "normal":
                    api.SetWindowPos(
                        hwnd,
                        None,
                        x,
                        y,
                        width,
                        height,
                        SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS,
                    )
                else:
                    self._place(
                        hwnd,
                        (x, y, x + width, y + height),
                        SW_SHOWNOACTIVATE,
                        self._desk.monitors(),
                    )
                return format_bounds(x, y, width, height)
            raise NotSupported(
                f"{name!r} cannot be set on {address}. Settable: state, monitor, focused, bounds."
            )

        return _bounded(run, RESTORE_PASS_TIMEOUT, f"Changing {name} of {address}")

    def act(self, address: str, action: str, args: Dict[str, Any]) -> Dict[str, Any]:
        w = self._controllable(address)
        hwnd = w.hwnd
        api = _api()
        if action == "raise":
            _bounded(
                lambda: self._focus(hwnd), RESTORE_PASS_TIMEOUT, "Raising a window"
            )
            api.SetWindowPos(
                hwnd,
                HWND_TOP,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS,
            )
            ok = _until(lambda: self._read(lambda: self._in_front(hwnd)), 2.0, 0.05)
            return {
                "confirmed": ok,
                "detail": (
                    "" if ok else "Windows did not bring the window to the front."
                ),
            }
        if action == "close":
            timeout = float(args.get("timeout", CLOSE_TIMEOUT))
            timeout = max(0.5, min(timeout, 60.0))
            if not api.PostMessageW(hwnd, WM_CLOSE, 0, 0):
                raise ComputerError(
                    f"Windows could not send the close request to {address} "
                    f"(error {ctypes.get_last_error()})."
                )
            gone = _until(
                lambda: not api.IsWindow(hwnd) or not api.IsWindowVisible(hwnd),
                timeout,
                0.05,
            )
            if gone:
                return {"confirmed": True, "closed": w.app or "window"}
            return {
                "confirmed": False,
                "detail": f"The window is still open after {timeout:.0f} s; the app may be "
                "asking to save changes. Ask the user to look at it.",
            }
        raise NotSupported(
            f"{address} has no action {action!r}. Actions: raise, close."
        )

    # -- seeing --------------------------------------------------------------

    def capture_image(self, address: str) -> bytes:
        """A JPEG of one window, at most 1280 px wide, even when it is covered."""
        from PIL import Image

        image, _ = self.capture_frame(address)
        if image.width > CAPTURE_MAX_WIDTH:
            image = image.resize(
                (
                    CAPTURE_MAX_WIDTH,
                    round(image.height * CAPTURE_MAX_WIDTH / image.width),
                ),
                Image.Resampling.BILINEAR,
                reducing_gap=2.0,
            )
        out = io.BytesIO()
        image.save(out, "JPEG", quality=80)
        return out.getvalue()

    def capture_frame(self, address: str):
        """Return native pixels and their screen origin for local visual matching."""
        from PIL import Image

        hwnd = _hwnd_of(address)
        api = _api()

        def grab():
            if not api.IsWindow(hwnd):
                raise NotFound(address, "The window may have closed.")
            if api.IsIconic(hwnd):
                raise ComputerError(
                    f"{address} is minimized, so there is nothing to see. Set its state "
                    "to normal first."
                )
            frame, (width, height) = _print_area(api, self._desk, hwnd)
            hdc = api.GetWindowDC(hwnd)
            if not hdc:
                raise ComputerError(f"Windows gave no drawing surface for {address}.")
            mem = api.CreateCompatibleDC(hdc)
            bmp = api.CreateCompatibleBitmap(hdc, width, height)
            try:
                old = api.SelectObject(mem, bmp)
                ok = api.PrintWindow(hwnd, mem, PW_RENDERFULLCONTENT)
                api.SelectObject(mem, old)
                if not ok:
                    raise ComputerError(
                        f"Windows could not draw {address} for a capture "
                        f"(error {ctypes.get_last_error()})."
                    )
                bi = api.BITMAPINFOHEADER()
                bi.biSize = ctypes.sizeof(bi)
                bi.biWidth, bi.biHeight = width, -height
                bi.biPlanes, bi.biBitCount = 1, 32
                buf = ctypes.create_string_buffer(width * height * 4)
                lines = api.GetDIBits(mem, bmp, 0, height, buf, ctypes.byref(bi), 0)
                if lines != height:
                    raise ComputerError(f"Reading the capture of {address} failed.")
                if self._desk.rect(hwnd) != frame:
                    raise ComputerError(
                        "The window moved during capture. Read it again."
                    )
                return width, height, buf.raw, frame
            finally:
                api.DeleteObject(bmp)
                api.DeleteDC(mem)
                api.ReleaseDC(hwnd, hdc)

        width, height, raw, frame = _bounded(
            grab, RESTORE_PASS_TIMEOUT, "Capturing a window"
        )
        image = Image.frombuffer("RGB", (width, height), raw, "raw", "BGRX", 0, 1)
        extrema = image.getextrema()
        if all(lo == hi for lo, hi in extrema) or all(hi < 8 for _, hi in extrema):
            controllable = self._read(
                lambda: self._desk.controllable_pid(self._desk.pid_of(hwnd))
            )
            reason = (
                "it runs as administrator"
                if not controllable
                else "the app drew nothing (it may use hardware rendering that blocks capture)"
            )
            raise ComputerError(
                f"The capture of {address} came back blank: {reason}. Use pc_find with "
                "kind 'control' to read its controls as text instead."
            )
        left, top, right, bottom = frame
        physical = (right - left, bottom - top)
        if image.size != physical:
            image = image.resize(physical, Image.Resampling.BILINEAR)
        return image, (left, top)

    # -- layout --------------------------------------------------------------

    def capture(self, scope: str) -> Any:
        if scope != "layout":
            raise NotSupported(
                f"Windows can capture the 'layout' scope, not {scope!r}."
            )

        def snap() -> Dict[str, Any]:
            entries = []
            for w in self._desk.windows():
                p = self._desk.placement(w.hwnd)
                r = p.rcNormalPosition
                entries.append(
                    {
                        "hwnd": w.hwnd,
                        "pid": w.pid,
                        "app": w.app or "unknown",
                        "state": w.state,
                        "rect": w.rect,
                        "placement": (
                            p.flags,
                            p.showCmd,
                            (p.ptMinPosition.x, p.ptMinPosition.y),
                            (p.ptMaxPosition.x, p.ptMaxPosition.y),
                            (r.left, r.top, r.right, r.bottom),
                        ),
                        "controllable": w.controllable,
                        "topmost": w.topmost,
                    }
                )
            return {
                "windows": entries,
                "foreground": self._desk.foreground_root(),
                "taken": time.time(),
            }

        with self._lock:
            return self._read(snap)

    def restore(
        self,
        scope: str,
        state: Any,
        skip: Optional[Callable[[str], bool]] = None,
    ) -> Dict[str, Any]:
        """Put the saved layout back; windows *skip* names are left untouched."""
        if scope != "layout":
            raise NotSupported(
                f"Windows can restore the 'layout' scope, not {scope!r}."
            )
        if not isinstance(state, dict) or "windows" not in state:
            raise ComputerError(
                "That saved layout is not one this provider wrote; save the layout again."
            )
        with self._lock:
            restore = _LayoutRestore(self._desk, state, skip)
            what = "Restoring the layout"
            first = _bounded(restore.run, RESTORE_PASS_TIMEOUT, what, restore.abandoned)
            if not first["problems"]:
                return restore.result(first, retried=False)
            second = _bounded(
                restore.run, RESTORE_PASS_TIMEOUT, what, restore.abandoned
            )
            return restore.result(second, retried=True)


class _LayoutRestore:
    """One saved layout being put back: placement, then focus, then stacking order."""

    def __init__(
        self,
        desk: _Desktop,
        state: Dict[str, Any],
        skip: Optional[Callable[[str], bool]] = None,
    ) -> None:
        self.desk = desk
        self.abandoned = threading.Event()
        skip = skip or (lambda _address: False)

        def hands_off(entry: Dict[str, Any]) -> bool:
            app = entry.get("app") or ""
            return (
                not app
                or app == "unknown"
                or tier_of(app) == TIER_NEVER
                or skip(f"window:{entry['hwnd']}")
            )

        self.saved: List[Dict[str, Any]] = [
            e for e in state["windows"] if not hands_off(e)
        ]
        fg = int(state.get("foreground") or 0)
        kept = {e["hwnd"] for e in self.saved}
        known = {e["hwnd"] for e in state["windows"]}
        # Focus goes back only to a window restore may touch (or one never listed,
        # such as the window GAIA is talking through).
        self.foreground = (
            fg
            if fg in kept or (fg and fg not in known and not skip(f"window:{fg}"))
            else 0
        )

    def _check(self) -> None:
        if self.abandoned.is_set():
            raise _Abandoned()

    @staticmethod
    def _label(entry: Dict[str, Any]) -> str:
        return f"window:{entry['hwnd']} ({entry['app']})"

    def _live(self) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Saved windows that can be put back now, and why the others cannot."""
        api = _api()
        live, skipped = [], []
        for entry in self.saved:
            h = entry["hwnd"]
            if not api.IsWindow(h) or self.desk.pid_of(h) != entry["pid"]:
                skipped.append(
                    f"{self._label(entry)}: closed since the layout was saved"
                )
            elif not api.IsWindowVisible(h):
                skipped.append(
                    f"{self._label(entry)}: hidden since the layout was saved"
                )
            elif not entry["controllable"] or not self.desk.controllable_pid(
                entry["pid"]
            ):
                if self._placement_differs(entry):
                    skipped.append(
                        f"{self._label(entry)}: runs as administrator, so GAIA cannot move it"
                    )
            elif api.IsHungAppWindow(h):
                skipped.append(f"{self._label(entry)}: not responding, left as it is")
            elif self.desk.app_of_window(h, entry["pid"]) != entry["app"]:
                skipped.append(
                    f"{self._label(entry)}: its app can no longer be identified, "
                    "left as it is"
                )
            else:
                live.append(entry)
        return live, skipped

    def _placement_differs(self, entry: Dict[str, Any]) -> bool:
        h = entry["hwnd"]
        state = self.desk.state(h)
        if state != entry["state"]:
            return True
        if state == "normal":
            return not same_rect(self.desk.rect(h), entry["rect"])
        r = self.desk.placement(h).rcNormalPosition
        return not same_rect((r.left, r.top, r.right, r.bottom), entry["placement"][4])

    def _apply_placement(self, entry: Dict[str, Any]) -> None:
        self._check()
        api = _api()
        h = entry["hwnd"]
        now = self.desk.state(h)
        want = entry["state"]
        if want == "minimized":
            if now != "minimized":
                api.ShowWindowAsync(h, SW_SHOWMINNOACTIVE)
            return
        if want == "maximized":
            flags, _, pt_min, pt_max, normal = entry["placement"]
            r = self.desk.placement(h).rcNormalPosition
            if now == "maximized" and same_rect(
                (r.left, r.top, r.right, r.bottom), normal
            ):
                return
            p = api.WINDOWPLACEMENT()
            p.length = ctypes.sizeof(p)
            p.flags = (flags & ~WPF_ASYNCWINDOWPLACEMENT) | WPF_ASYNCWINDOWPLACEMENT
            p.showCmd = SW_MAXIMIZE
            p.ptMinPosition.x, p.ptMinPosition.y = pt_min
            p.ptMaxPosition.x, p.ptMaxPosition.y = pt_max
            rc = p.rcNormalPosition
            rc.left, rc.top, rc.right, rc.bottom = normal
            api.SetWindowPlacement(h, ctypes.byref(p))
            return
        # Restore first so a snapped window returns to its snap position.
        if now == "minimized":
            # Un-minimizing activates, which is how the saved focus comes back.
            show = SW_RESTORE if h == self.foreground else SW_SHOWNOACTIVATE
            api.ShowWindowAsync(h, show)
        elif now == "maximized":
            api.ShowWindowAsync(h, SW_RESTORE)

    def _fix_rect(self, entry: Dict[str, Any]) -> None:
        self._check()
        h = entry["hwnd"]
        if entry["state"] != "normal" or self.desk.state(h) != "normal":
            return
        if same_rect(self.desk.rect(h), entry["rect"]):
            return
        left, top, right, bottom = entry["rect"]
        _api().SetWindowPos(
            h,
            None,
            left,
            top,
            right - left,
            bottom - top,
            SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS,
        )

    def _order_ok(self, live: Sequence[Dict[str, Any]]) -> bool:
        wanted = [e["hwnd"] for e in live]
        return relative_order(wanted, self.desk.handles()) == wanted

    def _chain(self, live: Sequence[Dict[str, Any]]) -> None:
        """Place each window directly behind the one saved above it.

        Topmost and ordinary windows are chained separately: putting a topmost
        window behind an ordinary one would take away its always-on-top.
        """
        api = _api()
        for topmost in (True, False):
            prev = HWND_TOP
            for entry in live:
                h = entry["hwnd"]
                ex = api.GetWindowLongPtrW(h, GWL_EXSTYLE)
                if bool(ex & WS_EX_TOPMOST) is not topmost:
                    continue
                self._check()
                api.SetWindowPos(
                    h, prev, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
                )
                prev = h

    def _focus_ok(self) -> bool:
        return not self.foreground or self.desk.foreground_root() == self.foreground

    def _focus_blocked(self) -> str:
        """Why the focus cannot go back to the saved window, or ``""`` when it can."""
        api = _api()
        h = self.foreground
        if not h:
            return ""
        if not api.IsWindow(h):
            return "the window that had the focus has closed"
        if not self.desk.controllable_pid(self.desk.pid_of(h)):
            return "the focus was on an administrator window, which GAIA cannot focus"
        if api.IsHungAppWindow(h):
            return "the window that had the focus is not responding"
        app = self.desk.app_of_window(h, self.desk.pid_of(h))
        if not app or tier_of(app) == TIER_NEVER:
            return "the window that had the focus belongs to an app GAIA does not focus"
        return ""

    def run(self) -> Dict[str, Any]:
        """One pass: fix only what differs, then re-read everything."""
        api = _api()
        live, skipped = self._live()
        moved = [e for e in live if self._placement_differs(e)]
        # The window that had the focus goes last, so nothing takes it away after.
        for entry in sorted(moved, key=lambda e: e["hwnd"] == self.foreground):
            self._apply_placement(entry)
        if moved:
            _until(
                lambda: all(self.desk.state(e["hwnd"]) == e["state"] for e in moved),
                2.0,
            )
            for entry in moved:
                self._fix_rect(entry)
            _until(lambda: not any(self._placement_differs(e) for e in moved), 2.0)
        refocused = False
        focus_blocked = "" if self._focus_ok() else self._focus_blocked()
        if not focus_blocked and not self._focus_ok():
            self._check()
            _activate(self.foreground, reshow=False)
            refocused = True
            _until(self._focus_ok, 1.0)
        reordered = False
        if not self._order_ok(live):
            self._chain(live)
            reordered = True
            _until(lambda: self._order_ok(live), 1.0)
        problems = []
        live_now = [e for e in live if api.IsWindow(e["hwnd"])]
        for entry in live_now:
            if self._placement_differs(entry):
                problems.append(f"{self._label(entry)}: size or position not restored")
        if not self._order_ok(live_now):
            problems.append("the front-to-back order of the windows was not restored")
        if not self.foreground:
            focus = FOCUS_LEFT
        elif self._focus_ok():
            focus = FOCUS_RETURNED
        else:
            focus = f"not returned: {focus_blocked or 'Windows did not allow it'}"
        return {
            "skipped": skipped,
            "problems": problems,
            "focus": focus,
            "restored": len(live_now),
            "changed": {
                "placement": len(moved),
                "focus": refocused,
                "order": reordered,
            },
        }

    @staticmethod
    def result(outcome: Dict[str, Any], *, retried: bool) -> Dict[str, Any]:
        problems = outcome["problems"]
        detail = (
            "; ".join(problems)
            if problems
            else f"{outcome['restored']} windows back as saved"
            + (" after a second pass" if retried else "")
        )
        return {
            "confirmed": not problems,
            "focus": outcome["focus"],
            "skipped": outcome["skipped"],
            "detail": detail,
            "changed": outcome["changed"],
        }
