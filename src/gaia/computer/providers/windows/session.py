# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Windows session: battery, power source, uptime, and lock/sleep/restart.

``session:current`` is the one resource. Restart, shut down and sign out are
consequential: the engine asks a person before any of them, every time.
"""

from __future__ import annotations

import ctypes
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from gaia.computer.errors import ComputerError, NotFound, NotSupported
from gaia.computer.model import (
    ActionSpec,
    Level,
    PropertySpec,
    Provider,
    Resource,
    Risk,
    split_address,
)
from gaia.computer.providers.windows.settings import text_matches
from gaia.logger import get_logger

logger = get_logger(__name__)

ADDRESS = "session:current"
LOCK_CONFIRM_SECONDS = 3.0
EWX_LOGOFF, EWX_SHUTDOWN, EWX_REBOOT, EWX_POWEROFF = 0x0, 0x1, 0x2, 0x8
#: SHTDN_REASON_MAJOR_OTHER | SHTDN_REASON_MINOR_OTHER | SHTDN_REASON_FLAG_PLANNED.
_REASON = 0x80000000
_RESTART_KEYS = (
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired",
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending",
)


# -- reading -------------------------------------------------------------------


def battery_text(flag: int, percent: int) -> str:
    """What GetSystemPowerStatus says about the battery, in words."""
    if flag == 255 or flag & 128:
        return "no battery"
    if percent == 255:
        return "unknown"
    return f"{percent}%" + (" (charging)" if flag & 8 else "")


def on_mains_value(ac_line: int) -> Optional[bool]:
    """1 -> True, 0 -> False, 255 (unknown) -> None."""
    return {0: False, 1: True}.get(ac_line)


def _pending_restart() -> bool:
    import winreg

    for path in _RESTART_KEYS:
        try:
            winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path).Close()
            return True
        except FileNotFoundError:
            continue
    return False


def _uptime_hours() -> float:
    kernel32 = ctypes.windll.kernel32
    kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    return round(kernel32.GetTickCount64() / 3_600_000, 1)


def read_state() -> Dict[str, Any]:
    """The session's properties, read fresh."""
    from gaia.computer.providers.windows.settings import _power_status

    status = _power_status()
    return {
        "battery": battery_text(status.BatteryFlag, status.BatteryLifePercent),
        "on_mains": on_mains_value(status.ACLineStatus),
        "uptime_hours": _uptime_hours(),
        "pending_restart": _pending_restart(),
    }


def is_locked() -> bool:
    """Whether the workstation is locked (the input desktop is not the user's)."""
    user32 = ctypes.windll.user32
    user32.OpenInputDesktop.restype = ctypes.c_void_p
    desktop = user32.OpenInputDesktop(0, False, 0x0001)
    if not desktop:
        return True
    try:
        name = ctypes.create_unicode_buffer(256)
        needed = ctypes.c_ulong()
        if not user32.GetUserObjectInformationW(
            ctypes.c_void_p(desktop), 2, name, ctypes.sizeof(name), ctypes.byref(needed)
        ):
            raise ComputerError(
                f"Could not read the input desktop: {ctypes.WinError()}"
            )
        return name.value.casefold() != "default"
    finally:
        user32.CloseDesktop(ctypes.c_void_p(desktop))


# -- acting --------------------------------------------------------------------


def _enable_shutdown_privilege() -> None:
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.AdjustTokenPrivileges.argtypes = [
        wintypes.HANDLE,
        wintypes.BOOL,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    token = wintypes.HANDLE()
    # TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), 0x0020 | 0x0008, ctypes.byref(token)
    ):
        raise ComputerError(
            f"Could not read this process's rights: {ctypes.WinError(ctypes.get_last_error())}"
        )

    class _Privileges(ctypes.Structure):
        _pack_ = 4
        _fields_ = [
            ("Count", wintypes.DWORD),
            ("Luid", ctypes.c_uint64),
            ("Attributes", wintypes.DWORD),
        ]

    try:
        luid = ctypes.c_uint64()
        if not advapi32.LookupPrivilegeValueW(
            None, "SeShutdownPrivilege", ctypes.byref(luid)
        ):
            raise ComputerError(
                "Could not look up the shutdown right: "
                f"{ctypes.WinError(ctypes.get_last_error())}"
            )
        # SE_PRIVILEGE_ENABLED
        privileges = _Privileges(Count=1, Luid=luid.value, Attributes=0x2)
        ok = advapi32.AdjustTokenPrivileges(
            token, False, ctypes.byref(privileges), 0, None, None
        )
        if not ok or ctypes.get_last_error() != 0:
            raise ComputerError(
                "This account may not shut down or restart the PC (it lacks the "
                "shutdown right). Ask the user to do it from the Start menu."
            )
    finally:
        kernel32.CloseHandle(token)


def _exit_windows(flags: int, what: str) -> Dict[str, Any]:
    if flags != EWX_LOGOFF:
        _enable_shutdown_privilege()
    if not ctypes.windll.user32.ExitWindowsEx(flags, _REASON):
        raise ComputerError(f"Windows refused to {what}: {ctypes.WinError()}")
    return {
        "confirmed": True,
        "detail": f"Windows accepted the request to {what}. Apps with unsaved work may "
        "ask the user first.",
    }


def lock() -> Dict[str, Any]:
    if not ctypes.windll.user32.LockWorkStation():
        raise ComputerError(f"Windows refused to lock: {ctypes.WinError()}")
    deadline = time.monotonic() + LOCK_CONFIRM_SECONDS
    while time.monotonic() < deadline:
        if is_locked():
            return {"confirmed": True, "locked": True}
        time.sleep(0.1)
    return {"confirmed": False, "detail": "the screen did not lock"}


def sleep() -> Dict[str, Any]:
    started = time.monotonic()
    # Returns only after the PC wakes up again.
    if not ctypes.windll.powrprof.SetSuspendState(False, False, False):
        raise ComputerError(f"Windows refused to sleep: {ctypes.WinError()}")
    return {
        "confirmed": True,
        "detail": f"The PC slept and woke after {time.monotonic() - started:.0f} s.",
    }


def restart() -> Dict[str, Any]:
    return _exit_windows(EWX_REBOOT, "restart")


def shut_down() -> Dict[str, Any]:
    return _exit_windows(EWX_SHUTDOWN | EWX_POWEROFF, "shut down")


def sign_out() -> Dict[str, Any]:
    return _exit_windows(EWX_LOGOFF, "sign out")


@dataclass(frozen=True)
class SessionAction:
    """One thing the session can do."""

    risk: Risk
    run: Callable[[], Dict[str, Any]]
    description: str


ACTIONS: Dict[str, SessionAction] = {
    "lock": SessionAction(
        Risk.REVERSIBLE, lock, "Lock the screen; the user signs back in."
    ),
    "sleep": SessionAction(
        Risk.REVERSIBLE, sleep, "Put the PC to sleep; any key wakes it."
    ),
    "restart": SessionAction(
        Risk.CONSEQUENTIAL,
        restart,
        "Restart the PC. Closes every app; unsaved work can be lost.",
    ),
    "shut_down": SessionAction(
        Risk.CONSEQUENTIAL,
        shut_down,
        "Turn the PC off. Closes every app; unsaved work can be lost.",
    ),
    "sign_out": SessionAction(
        Risk.CONSEQUENTIAL,
        sign_out,
        "Sign the user out. Closes every app; unsaved work can be lost.",
    ),
}
PROPERTIES = ("battery", "on_mains", "uptime_hours", "pending_restart")


class SessionProvider(Provider):
    """The signed-in Windows session."""

    kinds = ("session",)
    level = Level.SYSTEM

    def __init__(self, read: Callable[[], Dict[str, Any]] = read_state) -> None:
        self._read = read

    def available(self) -> bool:
        return sys.platform == "win32"

    def _check(self, address: str) -> None:
        kind, key = split_address(address)
        if kind != "session" or key != "current":
            raise NotFound(address, f"The session is {ADDRESS}.")

    def find(self, kind: str, query: str) -> List[Resource]:
        hay = "session current pc computer battery power uptime restart lock sleep"
        if not text_matches(query, hay, *ACTIONS):
            return []
        return [self.describe(ADDRESS)]

    def describe(self, address: str) -> Resource:
        self._check(address)
        return Resource(
            address=ADDRESS,
            name="This Windows session",
            properties=self._read(),
            actions=list(ACTIONS),
        )

    def property_spec(self, address: str, name: str) -> Optional[PropertySpec]:
        self._check(address)
        return PropertySpec(name) if name in PROPERTIES else None

    def action_spec(self, address: str, name: str) -> Optional[ActionSpec]:
        self._check(address)
        action = ACTIONS.get(name)
        if action is None:
            return None
        return ActionSpec(name, action.risk, description=action.description)

    def get(self, address: str, name: str) -> Any:
        self._check(address)
        state = self._read()
        if name not in state:
            raise NotSupported(f"{address} has no property {name!r}.")
        return state[name]

    def act(self, address: str, action: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self._check(address)
        if action not in ACTIONS:
            raise NotSupported(
                f"{address} cannot {action}. Actions: {', '.join(ACTIONS)}."
            )
        logger.info("Session action %s requested", action)
        return ACTIONS[action].run()
