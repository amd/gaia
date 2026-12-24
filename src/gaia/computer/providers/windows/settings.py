# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Windows settings, as a catalogue of data.

Each :class:`Setting` names where its value lives (a :class:`Source`: a
registry value, a SystemParametersInfo call, a power-scheme index, the audio
endpoint, ...) and how that raw value reads to a person (a :class:`Codec`).
The provider's verbs never mention a particular setting: adding one is adding
an entry to :data:`CATALOGUE`.

Settings Windows offers no API for are still listed, so they can be found,
with a note saying how to change them through the Settings app instead.
"""

from __future__ import annotations

import ctypes
import difflib
import ntpath
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from gaia.computer.engine import same_value
from gaia.computer.errors import (
    MUTE_NOT_VOLUME,
    ComputerError,
    NotFound,
    NotSupported,
)
from gaia.computer.model import (
    Level,
    PropertySpec,
    Provider,
    Resource,
    Risk,
    split_address,
)
from gaia.logger import get_logger

logger = get_logger(__name__)

#: Seconds an operating-system call gets before it is reported as hung.
OS_TIMEOUT = 10.0
#: How long a setting's availability probe is trusted.
PROBE_TTL = 30.0

HWND_BROADCAST = 0xFFFF
WM_SETTINGCHANGE = 0x001A
SPIF_UPDATEINIFILE = 0x01


# -- small helpers shared by the Windows providers -----------------------------


def timed_call(fn: Callable[[], Any], what: str, timeout: float = OS_TIMEOUT) -> Any:
    """Run *fn* on a throwaway thread; raise :class:`ComputerError` if it hangs."""
    future: "Future[Any]" = Future()

    def run() -> None:
        try:
            future.set_result(fn())
        except BaseException as e:  # noqa: BLE001 — handed to the caller's thread
            future.set_exception(e)

    threading.Thread(target=run, name="gaia-computer-os", daemon=True).start()
    try:
        return future.result(timeout=timeout)
    except TimeoutError as e:
        raise ComputerError(
            f"Windows did not finish {what} within {timeout:.0f} s. Try again; if it "
            "keeps happening, restart Windows Explorer or the PC."
        ) from e


def run_tool(args: List[str], what: str, timeout: float = OS_TIMEOUT) -> str:
    """Run a Windows command-line tool and return its output, or raise saying why."""
    try:
        done = subprocess.run(
            args,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as e:
        raise ComputerError(f"{what} did not finish within {timeout:.0f} s.") from e
    except OSError as e:
        raise ComputerError(f"{what} could not start: {e}") from e
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()[:200]
        raise ComputerError(f"{what} failed (exit {done.returncode}): {detail}")
    return done.stdout


_NOTIFY_BUFFERS: Dict[str, Any] = {}


def broadcast_setting_change(area: str = "", action: int = 0) -> None:
    """Tell running apps a setting changed, without waiting for any of them."""
    user32 = ctypes.windll.user32
    user32.SendNotifyMessageW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_void_p,
    ]
    lparam = None
    if area:
        buf = _NOTIFY_BUFFERS.setdefault(area, ctypes.create_unicode_buffer(area))
        lparam = ctypes.addressof(buf)
    if not user32.SendNotifyMessageW(HWND_BROADCAST, WM_SETTINGCHANGE, action, lparam):
        # The value is already stored and read back; apps pick it up on next start.
        logger.warning(
            "Could not notify apps of the %s change (error %s)",
            area or action,
            ctypes.GetLastError(),
        )


def has_battery() -> bool:
    """Whether this PC has a system battery."""
    status = _power_status()
    return not (status.BatteryFlag & 128) and status.BatteryFlag != 255


class _SystemPowerStatus(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


def _power_status() -> _SystemPowerStatus:
    status = _SystemPowerStatus()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        raise ComputerError(f"Windows did not report power status: {ctypes.WinError()}")
    return status


class _Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def of(cls, text: str) -> "_Guid":
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)

    def __str__(self) -> str:
        return str(uuid.UUID(bytes_le=bytes(self)))


def _check(rc: int, what: str) -> None:
    if rc == 0:
        return
    if rc == 5:
        raise ComputerError(
            f"Windows refused {what}: it needs administrator rights on this PC."
        )
    raise ComputerError(f"Windows refused {what}: {ctypes.FormatError(rc)} ({rc}).")


# -- sources: where a raw value lives ------------------------------------------


class Source:
    """Reads and writes one raw value through a single kind of OS call."""

    def available(self) -> bool:
        return True

    def read(self) -> Any:
        raise NotImplementedError

    def write(self, raw: Any) -> None:
        raise NotImplementedError


_HIVES = {"HKCU": "HKEY_CURRENT_USER", "HKLM": "HKEY_LOCAL_MACHINE"}
_ABSENT = object()


@dataclass(frozen=True)
class Registry(Source):
    """A registry value. *notify* is the WM_SETTINGCHANGE area sent after a write."""

    hive: str
    path: str
    name: str
    default: Any = _ABSENT
    notify: str = ""

    def _root(self):
        import winreg

        return getattr(winreg, _HIVES[self.hive])

    def available(self) -> bool:
        import winreg

        try:
            with winreg.OpenKey(self._root(), self.path):
                return True
        except FileNotFoundError:
            return self.default is not _ABSENT

    def read(self) -> Any:
        import winreg

        try:
            with winreg.OpenKey(self._root(), self.path) as key:
                return winreg.QueryValueEx(key, self.name)[0]
        except FileNotFoundError as e:
            if self.default is not _ABSENT:
                return self.default
            raise ComputerError(
                f"The registry value {self.hive}\\{self.path}\\{self.name} does not exist."
            ) from e

    def write(self, raw: Any) -> None:
        import winreg

        kind = winreg.REG_DWORD if isinstance(raw, int) else winreg.REG_SZ
        try:
            with winreg.CreateKeyEx(
                self._root(), self.path, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.SetValueEx(key, self.name, 0, kind, raw)
        except PermissionError as e:
            raise ComputerError(
                f"Windows refused writing {self.name}: it needs administrator rights."
            ) from e
        if self.notify:
            broadcast_setting_change(self.notify)


@dataclass(frozen=True)
class Together(Source):
    """Several sources read and written as one tuple, in order."""

    parts: Tuple[Source, ...]

    def available(self) -> bool:
        return all(p.available() for p in self.parts)

    def read(self) -> Tuple[Any, ...]:
        return tuple(p.read() for p in self.parts)

    def write(self, raw: Any) -> None:
        for index, (part, value) in enumerate(zip(self.parts, raw)):
            try:
                part.write(value)
            except (ComputerError, OSError) as exc:
                if not index:
                    raise
                raise ComputerError(
                    f"Only part of the setting was written. Check its current "
                    f"value before retrying. Part {index + 1} failed: {exc}"
                ) from exc


@dataclass(frozen=True)
class SystemParameter(Source):
    """A SystemParametersInfo value: ``"text"`` (a path) or ``"int"``."""

    get_action: int
    set_action: int
    type: str = "int"

    def read(self) -> Any:
        spi = ctypes.windll.user32.SystemParametersInfoW
        if self.type == "text":
            buf = ctypes.create_unicode_buffer(1024)
            ok = spi(self.get_action, len(buf), buf, 0)
            value: Any = buf.value
        else:
            num = ctypes.c_int()
            ok = spi(self.get_action, 0, ctypes.byref(num), 0)
            value = num.value
        if not ok:
            raise ComputerError(
                f"SystemParametersInfo({self.get_action:#x}) failed: {ctypes.WinError()}"
            )
        return value

    def write(self, raw: Any) -> None:
        spi = ctypes.windll.user32.SystemParametersInfoW
        param = (
            ctypes.c_wchar_p(str(raw))
            if self.type == "text"
            else ctypes.c_void_p(int(raw))
        )

        def call() -> None:
            if not spi(self.set_action, 0, param, SPIF_UPDATEINIFILE):
                raise ComputerError(
                    f"SystemParametersInfo({self.set_action:#x}) failed: {ctypes.WinError()}"
                )

        timed_call(call, "applying the setting")
        broadcast_setting_change(action=self.set_action)


@dataclass(frozen=True)
class Endpoint(Source):
    """Volume (0-100) or mute of the default audio device for *flow*."""

    flow: str
    what: str

    def available(self) -> bool:
        from gaia.computer.providers.windows.audio import has_default_endpoint

        return has_default_endpoint(self.flow)

    def read(self) -> Any:
        from gaia.computer.providers.windows.audio import read_endpoint

        return read_endpoint(self.flow, self.what, _bound_endpoint.get())

    def write(self, raw: Any) -> None:
        from gaia.computer.providers.windows.audio import write_endpoint

        write_endpoint(self.flow, self.what, raw, _bound_endpoint.get())


def _powrprof():
    return ctypes.windll.powrprof


def active_scheme() -> str:
    """The GUID of the active power plan."""
    ptr = ctypes.POINTER(_Guid)()
    _check(
        _powrprof().PowerGetActiveScheme(None, ctypes.byref(ptr)),
        "reading the power plan",
    )
    try:
        return str(ptr.contents)
    finally:
        ctypes.windll.kernel32.LocalFree(ptr)


@dataclass(frozen=True)
class PowerIndex(Source):
    """One value of the active power plan, on mains or on battery."""

    subgroup: str
    setting: str
    battery: bool = False

    def read(self) -> int:
        fn = "PowerReadDCValueIndex" if self.battery else "PowerReadACValueIndex"
        value = ctypes.c_ulong()
        scheme = _Guid.of(active_scheme())
        _check(
            getattr(_powrprof(), fn)(
                None,
                ctypes.byref(scheme),
                ctypes.byref(_Guid.of(self.subgroup)),
                ctypes.byref(_Guid.of(self.setting)),
                ctypes.byref(value),
            ),
            "reading a power setting",
        )
        return int(value.value)

    def write(self, raw: Any) -> None:
        fn = "PowerWriteDCValueIndex" if self.battery else "PowerWriteACValueIndex"
        scheme = _Guid.of(active_scheme())
        _check(
            getattr(_powrprof(), fn)(
                None,
                ctypes.byref(scheme),
                ctypes.byref(_Guid.of(self.subgroup)),
                ctypes.byref(_Guid.of(self.setting)),
                ctypes.c_ulong(int(raw)),
            ),
            "changing a power setting",
        )
        # Re-applying the plan is what makes the new value take effect.
        _check(
            _powrprof().PowerSetActiveScheme(None, ctypes.byref(scheme)),
            "applying the power plan",
        )


def power_plans() -> Dict[str, str]:
    """``{guid: friendly name}`` for every power plan on this PC."""
    lib = _powrprof()
    plans: Dict[str, str] = {}
    index = 0
    while True:
        guid = _Guid()
        size = ctypes.c_ulong(ctypes.sizeof(guid))
        rc = lib.PowerEnumerate(
            None, None, None, 16, index, ctypes.byref(guid), ctypes.byref(size)
        )
        if rc == 259:  # ERROR_NO_MORE_ITEMS
            return plans
        _check(rc, "listing power plans")
        size = ctypes.c_ulong(0)
        _check(
            lib.PowerReadFriendlyName(
                None, ctypes.byref(guid), None, None, None, ctypes.byref(size)
            ),
            "reading a power plan name",
        )
        buf = ctypes.create_string_buffer(size.value)
        _check(
            lib.PowerReadFriendlyName(
                None, ctypes.byref(guid), None, None, buf, ctypes.byref(size)
            ),
            "reading a power plan name",
        )
        plans[str(guid)] = buf.raw.decode("utf-16-le").rstrip("\x00")
        index += 1


class PowerPlan(Source):
    """The active power plan, as its GUID."""

    def available(self) -> bool:
        return len(power_plans()) > 0

    def read(self) -> str:
        return active_scheme()

    def write(self, raw: Any) -> None:
        _check(
            _powrprof().PowerSetActiveScheme(None, ctypes.byref(_Guid.of(str(raw)))),
            "switching the power plan",
        )


BALANCED_PLAN = "381b4222-f694-41f0-9685-ff5bb260df2e"


class PowerMode(Source):
    """The power-mode slider (an overlay on the Balanced plan), as its GUID."""

    def available(self) -> bool:
        lib = _powrprof()
        if not hasattr(lib, "PowerSetActiveOverlayScheme"):
            return False
        return active_scheme() == BALANCED_PLAN

    def read(self) -> str:
        guid = _Guid()
        _check(
            _powrprof().PowerGetActualOverlayScheme(ctypes.byref(guid)),
            "reading the power mode",
        )
        return str(guid)

    def write(self, raw: Any) -> None:
        fn = _powrprof().PowerSetActiveOverlayScheme
        fn.argtypes = [_Guid]
        _check(fn(_Guid.of(str(raw))), "changing the power mode")


class _AppBarData(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("hWnd", ctypes.c_void_p),
        ("uCallbackMessage", ctypes.c_uint),
        ("uEdge", ctypes.c_uint),
        ("rc", ctypes.c_long * 4),
        ("lParam", ctypes.c_ssize_t),
    ]


@dataclass(frozen=True)
class TaskbarFlag(Source):
    """One bit of the taskbar's state (1 = auto-hide)."""

    bit: int

    @staticmethod
    def _message(msg: int, lparam: int = 0) -> int:
        shell = ctypes.windll.shell32
        shell.SHAppBarMessage.restype = ctypes.c_size_t
        data = _AppBarData(cbSize=ctypes.sizeof(_AppBarData), lParam=lparam)
        return timed_call(
            lambda: shell.SHAppBarMessage(msg, ctypes.byref(data)),
            "talking to the taskbar",
        )

    def read(self) -> int:
        return 1 if self._message(4) & self.bit else 0

    def write(self, raw: Any) -> None:
        state = self._message(4)
        state = (state | self.bit) if int(raw) else (state & ~self.bit)
        self._message(10, state)


class _ReasonContext(ctypes.Structure):
    _fields_ = [
        ("Version", ctypes.c_ulong),
        ("Flags", ctypes.c_ulong),
        ("SimpleReasonString", ctypes.c_wchar_p),
        ("_pad", ctypes.c_byte * 16),
    ]


class KeepAwake(Source):
    """GAIA's own power request that keeps the PC and screen awake."""

    _lock = threading.Lock()
    _handle: Optional[int] = None
    _on = False

    def _request(self) -> int:
        if KeepAwake._handle is None:
            kernel32 = ctypes.windll.kernel32
            kernel32.PowerCreateRequest.restype = ctypes.c_void_p
            context = _ReasonContext(
                Version=0,
                Flags=1,
                SimpleReasonString="GAIA was asked to keep this PC awake",
            )
            handle = kernel32.PowerCreateRequest(ctypes.byref(context))
            if not handle or handle == ctypes.c_void_p(-1).value:
                raise ComputerError(
                    f"Windows did not create a power request: {ctypes.WinError()}"
                )
            KeepAwake._handle = handle
        return KeepAwake._handle

    def read(self) -> bool:
        return KeepAwake._on

    def write(self, raw: Any) -> None:
        kernel32 = ctypes.windll.kernel32
        call = kernel32.PowerSetRequest if raw else kernel32.PowerClearRequest
        call.argtypes = [ctypes.c_void_p, ctypes.c_int]
        with KeepAwake._lock:
            handle = self._request()
            # 0 keeps the display on, 1 keeps the system out of sleep.
            for kind in (0, 1):
                if not call(handle, kind):
                    raise ComputerError(
                        f"Windows refused the power request: {ctypes.WinError()}"
                    )
            KeepAwake._on = bool(raw)


class _SystemTime(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ushort) for n in "ymwdhMsS"]


class _DynamicTimeZone(ctypes.Structure):
    _fields_ = [
        ("Bias", ctypes.c_long),
        ("StandardName", ctypes.c_wchar * 32),
        ("StandardDate", _SystemTime),
        ("StandardBias", ctypes.c_long),
        ("DaylightName", ctypes.c_wchar * 32),
        ("DaylightDate", _SystemTime),
        ("DaylightBias", ctypes.c_long),
        ("TimeZoneKeyName", ctypes.c_wchar * 128),
        ("DynamicDaylightTimeDisabled", ctypes.c_ubyte),
    ]


_TZ_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Time Zones"


def time_zones() -> List[str]:
    """Every time zone id Windows knows, e.g. ``Pacific Standard Time``."""
    import winreg

    names = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _TZ_KEY) as key:
        index = 0
        while True:
            try:
                names.append(winreg.EnumKey(key, index))
            except OSError:
                return names
            index += 1


class TimeZone(Source):
    """The time zone, as its Windows id."""

    def read(self) -> str:
        tz = _DynamicTimeZone()
        fn = ctypes.windll.kernel32.GetDynamicTimeZoneInformation
        fn.restype = ctypes.c_ulong
        if fn(ctypes.byref(tz)) == 0xFFFFFFFF:
            raise ComputerError(
                f"Windows did not report the time zone: {ctypes.WinError()}"
            )
        return tz.TimeZoneKeyName

    def write(self, raw: Any) -> None:
        run_tool(["tzutil", "/s", str(raw)], "Changing the time zone")


def has_privilege(name: str) -> bool:
    """Whether this process's token holds privilege *name* (enabled or not)."""
    from ctypes import wintypes

    advapi32, kernel32 = ctypes.windll.advapi32, ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)
    ):
        raise ComputerError(
            f"Could not read this process's rights: {ctypes.WinError()}"
        )
    try:
        luid = ctypes.c_uint64()
        if not advapi32.LookupPrivilegeValueW(None, name, ctypes.byref(luid)):
            raise ComputerError(f"Unknown privilege {name}: {ctypes.WinError()}")
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, 3, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, 3, buf, size, ctypes.byref(size)):
            raise ComputerError(
                f"Could not read this process's rights: {ctypes.WinError()}"
            )
        count = int.from_bytes(buf.raw[:4], "little")
        for i in range(count):
            start = 4 + i * 12
            if int.from_bytes(buf.raw[start : start + 8], "little") == luid.value:
                return True
        return False
    finally:
        kernel32.CloseHandle(token)


# -- codecs: how a raw value reads to a person ---------------------------------


class Codec:
    """Turns a raw value into what the model sees, and back."""

    unit: str = ""

    def values(self) -> Tuple[Any, ...]:
        return ()

    def decode(self, raw: Any) -> Any:
        return raw

    def encode(self, value: Any) -> Any:
        return value


@dataclass(frozen=True)
class OnOff(Codec):
    """``"on"``/``"off"`` over two raw values."""

    on: Any = 1
    off: Any = 0

    def values(self) -> Tuple[Any, ...]:
        return ("on", "off")

    def decode(self, raw: Any) -> str:
        if raw == self.on:
            return "on"
        if raw == self.off:
            return "off"
        raise ComputerError(f"Windows reports an unexpected value {raw!r}.")

    def encode(self, value: Any) -> Any:
        if same_value(value, "on"):
            return self.on
        if same_value(value, "off"):
            return self.off
        raise NotSupported(f"{value!r} is not on or off.")


@dataclass(frozen=True)
class Number(Codec):
    """A whole number between *low* and *high*."""

    low: int = 0
    high: int = 100
    unit: str = ""

    def decode(self, raw: Any) -> int:
        return int(raw)

    def encode(self, value: Any) -> int:
        try:
            number = float(str(value).strip().rstrip("%"))
        except ValueError as e:
            raise NotSupported(f"{value!r} is not a number.") from e
        if not self.low <= number <= self.high:
            raise NotSupported(
                f"{value!r} is out of range; use {self.low} to {self.high}."
            )
        return int(round(number))


@dataclass(frozen=True)
class Minutes(Codec):
    """A timeout stored in seconds, shown in minutes. 0 means never."""

    unit: str = "minutes (0 = never)"

    def decode(self, raw: Any) -> Union[int, float]:
        minutes = int(raw) / 60
        return int(minutes) if minutes.is_integer() else round(minutes, 2)

    def encode(self, value: Any) -> int:
        text = str(value).strip().casefold()
        if text == "never":
            return 0
        try:
            minutes = float(text.removesuffix("minutes").removesuffix("min").strip())
        except ValueError as e:
            raise NotSupported(f"{value!r} is not a number of minutes.") from e
        if not 0 <= minutes <= 35_000_000:
            raise NotSupported(f"{value!r} minutes is out of range.")
        return int(round(minutes * 60))


def _label_key(text: Any) -> str:
    return str(text).strip().casefold().replace(" ", "_").replace("-", "_")


@dataclass(frozen=True)
class Choice(Codec):
    """One of a few named raw values. *labels* maps raw -> label, or builds it."""

    labels: Union[Dict[Any, str], Callable[[], Dict[Any, str]]] = field(
        default_factory=dict
    )

    def _labels(self) -> Dict[Any, str]:
        return self.labels() if callable(self.labels) else self.labels

    def values(self) -> Tuple[Any, ...]:
        return tuple(self._labels().values())

    def decode(self, raw: Any) -> Any:
        labels = self._labels()
        if raw in labels:
            return labels[raw]
        raise ComputerError(f"Windows reports a value GAIA does not know: {raw!r}.")

    def encode(self, value: Any) -> Any:
        wanted = _label_key(value)
        for raw, label in self._labels().items():
            if _label_key(label) == wanted:
                return raw
        raise NotSupported(
            f"{value!r} is not a choice. Choices: {', '.join(self.values())}."
        )


_IMAGE_TYPES = (
    ".jpg",
    ".jpeg",
    ".jpe",
    ".jfif",
    ".png",
    ".bmp",
    ".dib",
    ".gif",
    ".tif",
    ".tiff",
    ".wdp",
    ".heic",
    ".webp",
    ".avif",
)


#: Largest picture accepted as a background.
MAX_PICTURE_BYTES = 64 * 1024 * 1024
DRIVE_REMOVABLE, DRIVE_FIXED = 2, 3
#: Links followed while resolving a path, before giving up.
_MAX_LINK_HOPS = 16
_DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]+:")


def drive_type(root: str) -> int:
    """GetDriveTypeW for a drive root such as ``C:\\``. Reads no file."""
    fn = ctypes.windll.kernel32.GetDriveTypeW
    fn.argtypes = [ctypes.c_wchar_p]
    fn.restype = ctypes.c_uint
    return int(fn(root))


def check_local_path_text(text: str, types: Tuple[str, ...]) -> str:
    """Refuse anything but an absolute path on a drive letter, from the text alone.

    No file is opened here: a UNC or device path would make Windows connect to
    the server (and offer the user's credentials) the moment it is touched.
    """
    if not text or "\x00" in text:
        raise NotSupported("Give the full path to a picture on this PC.")
    if text.startswith(("\\\\", "//", "\\/", "/\\")):
        raise NotSupported(
            "Network and device paths are not accepted; give a picture on a drive "
            "of this PC, e.g. C:\\Users\\you\\Pictures\\beach.jpg."
        )
    if _SCHEME.match(text):
        raise NotSupported("URLs are not accepted; give a picture on this PC.")
    if not _DRIVE_PATH.match(text):
        raise NotSupported(
            "Give a full path starting with a drive letter, e.g. "
            "C:\\Users\\you\\Pictures\\beach.jpg."
        )
    if ":" in text[2:]:
        raise NotSupported(f"{text!r} names a file stream, not a picture.")
    path = ntpath.normpath(text)
    if not path.lower().endswith(types):
        raise NotSupported(
            f"{text!r} is not a picture Windows can use ({', '.join(types)})."
        )
    return path


def _check_drive(path: str, kind_of: Callable[[str], int]) -> None:
    root = path[:2].upper() + "\\"
    if kind_of(root) not in (DRIVE_FIXED, DRIVE_REMOVABLE):
        raise NotSupported(
            f"{root} is not a local disk of this PC (network, optical or unknown); "
            "copy the picture to a local drive first."
        )


def _link_target(path: str) -> Optional[str]:
    """Where a symbolic link or junction at *path* points, without following it."""
    try:
        info = os.lstat(path)
    except FileNotFoundError as e:
        raise NotSupported(f"There is no file at {path!r}.") from e
    if not getattr(info, "st_file_attributes", 0) & 0x400:  # reparse point
        return None
    # Symbolic links and junctions (mount points); other reparse kinds are files.
    if getattr(info, "st_reparse_tag", 0) not in (0xA000000C, 0xA0000003):
        return None
    return os.readlink(path)


def resolve_local_picture(
    value: Any,
    *,
    types: Tuple[str, ...],
    kind_of: Callable[[str], int] = drive_type,
    link_target: Callable[[str], Optional[str]] = _link_target,
    is_file: Callable[[str], bool] = os.path.isfile,
    size_of: Callable[[str], int] = os.path.getsize,
    max_bytes: int = MAX_PICTURE_BYTES,
) -> str:
    """A validated, link-free path to a local picture, or :class:`NotSupported`.

    Each part of the path is checked before it is touched, and every link is
    re-checked as text before it is followed, so no step reaches a network share.
    """
    path = check_local_path_text(str(value).strip(), types)
    _check_drive(path, kind_of)
    hops = 0
    done = path[:3]
    rest = [p for p in path[3:].split("\\") if p]
    while rest:
        here = ntpath.join(done, rest.pop(0))
        target = link_target(here)
        if target is None:
            done = here
            continue
        hops += 1
        if hops > _MAX_LINK_HOPS:
            raise NotSupported(f"{value!r} goes through too many links.")
        for prefix in ("\\\\?\\", "\\??\\"):
            if target.startswith(prefix) and not target[4:].upper().startswith("UNC"):
                target = target[4:]
        if not ntpath.isabs(target):
            target = ntpath.join(ntpath.dirname(here), target)
        target = check_local_path_text(
            ntpath.normpath(target), ("",) if rest else types
        )
        _check_drive(target, kind_of)
        done = target[:3]
        rest = [p for p in target[3:].split("\\") if p] + rest
    if not is_file(done):
        raise NotSupported(f"There is no picture at {value!r}.")
    size = size_of(done)
    if size > max_bytes:
        raise NotSupported(
            f"{value!r} is {size // 1_048_576} MB; pictures over "
            f"{max_bytes // 1_048_576} MB are not accepted."
        )
    return done


@dataclass(frozen=True)
class ImageFile(Codec):
    """A picture on a local drive of this PC, checked before any file is opened."""

    unit: str = "full path to a picture on this PC"
    kind_of: Callable[[str], int] = drive_type
    link_target: Callable[[str], Optional[str]] = _link_target

    def encode(self, value: Any) -> str:
        return resolve_local_picture(
            value,
            types=_IMAGE_TYPES,
            kind_of=self.kind_of,
            link_target=self.link_target,
        )


@dataclass(frozen=True)
class Named(Codec):
    """One of a long list of names (shown on request, not listed up front)."""

    names: Callable[[], List[str]] = list
    unit: str = ""

    def encode(self, value: Any) -> str:
        names = self.names()
        wanted = str(value).strip().casefold()
        for name in names:
            if name.casefold() == wanted:
                return name
        close = difflib.get_close_matches(str(value), names, n=5, cutoff=0.4)
        hint = f" Did you mean: {', '.join(close)}?" if close else ""
        raise NotSupported(f"{value!r} is not a name Windows knows.{hint}")


@dataclass(frozen=True)
class Profiles(Codec):
    """A tuple of on/off flags, one per named profile."""

    names: Tuple[str, ...] = ()

    def decode(self, raw: Any) -> str:
        if all(raw):
            return "on"
        if not any(raw):
            return "off"
        return ", ".join(f"{n} {'on' if v else 'off'}" for n, v in zip(self.names, raw))


# -- the catalogue -------------------------------------------------------------


def _always() -> bool:
    return True


def _restorable() -> str:
    return ""


@dataclass(frozen=True)
class Setting:
    """One catalogue entry. Data only: the provider's verbs read these fields."""

    id: str
    name: str
    aliases: Tuple[str, ...] = ()
    #: ``None`` when Windows has no API for it; then ``note`` says what to do.
    source: Optional[Source] = None
    codec: Codec = field(default_factory=Codec)
    settable: bool = True
    risk: Union[Risk, Callable[[], Risk]] = Risk.REVERSIBLE
    #: Returns why setting the old value back would not restore it, or "".
    unrestorable: Callable[[], str] = _restorable
    #: Extra check that this entry works on this machine.
    probe: Callable[[], bool] = _always
    note: Union[str, Callable[[], str]] = ""
    description: str = ""

    def risk_now(self) -> Risk:
        return self.risk() if callable(self.risk) else self.risk

    def note_now(self) -> str:
        return self.note() if callable(self.note) else self.note


PERSONALIZE = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
SUB_VIDEO = "7516b95f-f776-4464-8c53-06167f40cc99"
VIDEO_IDLE = "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e"
SUB_SLEEP = "238c9fa8-0aad-41ed-83f4-97be242c8f20"
STANDBY_IDLE = "29f6c1db-86da-48c5-9fdb-f2b67b1f44da"
POWER_MODES = {
    "961cc777-2547-4f9d-8174-7d86181b8a7a": "best_power_efficiency",
    "00000000-0000-0000-0000-000000000000": "balanced",
    "ded574b5-45a0-4f42-8737-46345c09c238": "best_performance",
}
_BACKGROUNDS = {1: "a solid colour", 2: "a slideshow", 3: "Windows Spotlight"}


def background_type() -> int:
    """0 picture, 1 solid colour, 2 slideshow, 3 Windows Spotlight."""
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Wallpapers",
        ) as key:
            return int(winreg.QueryValueEx(key, "BackgroundType")[0])
    except FileNotFoundError:
        return 0


def _wallpaper_unrestorable() -> str:
    kind = background_type()
    if kind == 0:
        return ""
    what = _BACKGROUNDS.get(kind, "not a plain picture")
    return (
        f"The background is {what}. Setting a picture replaces it, and Windows has no "
        "call that switches it back; the user would have to choose it again in "
        "Settings > Personalization > Background."
    )


def _time_zone_risk() -> Risk:
    return Risk.REVERSIBLE if has_privilege("SeTimeZonePrivilege") else Risk.ADMIN


def _time_zone_note() -> str:
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Services\tzautoupdate",
        ) as key:
            automatic = winreg.QueryValueEx(key, "Start")[0] == 3
    except FileNotFoundError:
        automatic = False
    note = "Use a Windows time zone id, e.g. 'Pacific Standard Time'."
    if automatic:
        note += " 'Set time zone automatically' is on, so Windows may change it back."
    return note


def _settings_app(uri: str, what: str) -> str:
    return (
        f"Windows has no API for {what}. Change it through the Settings app's own "
        f"control: launch the Settings app at {uri}, then pc_find kind 'control' and "
        "operate it there; the user is asked to approve each step in Settings."
    )


def _security(uri: str) -> str:
    return (
        "Security settings stay with the user; GAIA reads them but never changes them. "
        f"The user can change it in {uri}."
    )


CATALOGUE: Tuple[Setting, ...] = (
    Setting(
        "dark_mode",
        "Dark mode",
        (
            "dark theme",
            "light mode",
            "light theme",
            "colour mode",
            "color mode",
            "theme",
        ),
        Together(
            (
                Registry("HKCU", PERSONALIZE, "AppsUseLightTheme"),
                Registry(
                    "HKCU",
                    PERSONALIZE,
                    "SystemUsesLightTheme",
                    notify="ImmersiveColorSet",
                ),
            )
        ),
        Choice(
            {
                (0, 0): "on",
                (1, 1): "off",
                (0, 1): "apps_only",
                (1, 0): "windows_only",
            }
        ),
        description="Dark colours for apps and for Windows itself (taskbar, Start).",
    ),
    Setting(
        "wallpaper",
        "Desktop background",
        ("wallpaper", "background picture", "desktop picture", "desktop image"),
        SystemParameter(0x0073, 0x0014, "text"),
        ImageFile(),
        unrestorable=_wallpaper_unrestorable,
    ),
    Setting(
        "volume",
        "Volume",
        ("sound level", "speaker volume", "loudness", "audio"),
        Endpoint("output", "volume"),
        Number(0, 100, "%"),
        note=MUTE_NOT_VOLUME,
        description="Volume of the default output device.",
    ),
    Setting(
        "mute",
        "Mute",
        ("sound", "silence", "speaker mute", "audio"),
        Endpoint("output", "mute"),
        OnOff(True, False),
    ),
    Setting(
        "microphone_volume",
        "Microphone volume",
        ("mic level", "input volume", "recording level", "mic"),
        Endpoint("input", "volume"),
        Number(0, 100, "%"),
    ),
    Setting(
        "microphone_mute",
        "Microphone mute",
        ("mic mute", "mute mic", "input mute", "mic"),
        Endpoint("input", "mute"),
        OnOff(True, False),
    ),
    Setting(
        "screen_timeout",
        "Turn off the screen after (plugged in)",
        ("display timeout", "screen off", "monitor timeout", "screen sleep"),
        PowerIndex(SUB_VIDEO, VIDEO_IDLE),
        Minutes(),
    ),
    Setting(
        "screen_timeout_battery",
        "Turn off the screen after (on battery)",
        ("display timeout", "screen off", "monitor timeout", "battery"),
        PowerIndex(SUB_VIDEO, VIDEO_IDLE, battery=True),
        Minutes(),
        probe=has_battery,
    ),
    Setting(
        "sleep_timeout",
        "Sleep after (plugged in)",
        ("sleep timer", "standby", "go to sleep", "idle sleep"),
        PowerIndex(SUB_SLEEP, STANDBY_IDLE),
        Minutes(),
    ),
    Setting(
        "sleep_timeout_battery",
        "Sleep after (on battery)",
        ("sleep timer", "standby", "go to sleep", "battery"),
        PowerIndex(SUB_SLEEP, STANDBY_IDLE, battery=True),
        Minutes(),
        probe=has_battery,
    ),
    Setting(
        "taskbar_autohide",
        "Automatically hide the taskbar",
        ("hide taskbar", "taskbar auto hide", "auto-hide"),
        TaskbarFlag(1),
        OnOff(1, 0),
    ),
    Setting(
        "transparency",
        "Transparency effects",
        ("transparent", "acrylic", "blur effects"),
        Registry("HKCU", PERSONALIZE, "EnableTransparency", notify="ImmersiveColorSet"),
        OnOff(1, 0),
    ),
    Setting(
        "mouse_speed",
        "Mouse pointer speed",
        ("pointer speed", "cursor speed", "mouse sensitivity"),
        SystemParameter(0x0070, 0x0071, "int"),
        Number(1, 20),
        description="1 (slowest) to 20 (fastest); Windows' default is 10.",
    ),
    Setting(
        "power_mode",
        "Power mode",
        ("performance", "battery saver", "efficiency", "power slider"),
        PowerMode(),
        Choice(POWER_MODES),
    ),
    Setting(
        "power_plan",
        "Power plan",
        ("power scheme", "power options", "high performance"),
        PowerPlan(),
        Choice(power_plans),
    ),
    Setting(
        "keep_awake",
        "Keep the PC awake",
        ("stay awake", "prevent sleep", "no sleep", "caffeine", "keep screen on"),
        KeepAwake(),
        OnOff(True, False),
        note="Applies while GAIA is running; read back from GAIA's own power request.",
        description="Stops the PC and screen from sleeping while GAIA runs.",
    ),
    Setting(
        "time_zone",
        "Time zone",
        ("timezone", "clock", "time"),
        TimeZone(),
        Named(time_zones, "Windows time zone id"),
        risk=_time_zone_risk,
        note=_time_zone_note,
    ),
    Setting(
        "text_scale",
        "Text size",
        ("font size", "bigger text", "make text bigger", "accessibility"),
        Registry("HKCU", r"Software\Microsoft\Accessibility", "TextScaleFactor", 100),
        Number(100, 225, "%"),
        settable=False,
        note=_settings_app("ms-settings:easeofaccess-display", "applying text size"),
    ),
    Setting(
        "night_light",
        "Night light",
        ("blue light", "warm screen", "night mode", "eye comfort"),
        note=_settings_app("ms-settings:nightlight", "night light"),
        settable=False,
    ),
    Setting(
        "do_not_disturb",
        "Do not disturb",
        ("notifications", "focus", "quiet hours", "dnd", "silence notifications"),
        note=_settings_app("ms-settings:notifications", "do not disturb"),
        settable=False,
    ),
    Setting(
        "firewall",
        "Windows Firewall",
        ("security", "network protection", "defender firewall"),
        Together(
            tuple(
                Registry(
                    "HKLM",
                    r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters"
                    rf"\FirewallPolicy\{profile}",
                    "EnableFirewall",
                )
                for profile in ("DomainProfile", "StandardProfile", "PublicProfile")
            )
        ),
        Profiles(("domain", "private", "public")),
        risk=Risk.REFUSED,
        note=_security("Windows Security (windowsdefender:)"),
    ),
    Setting(
        "user_account_control",
        "User Account Control",
        ("uac", "security", "admin prompts"),
        Registry(
            "HKLM",
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System",
            "EnableLUA",
        ),
        OnOff(1, 0),
        risk=Risk.REFUSED,
        note=_security("Control Panel > User Account Control settings"),
    ),
)


# -- the provider --------------------------------------------------------------

_STOP_WORDS = frozenset(
    "a an the my of to for on off in at turn set change switch make please is it "
    "this pc computer setting settings".split()
)


def query_words(query: str) -> List[str]:
    """The words of *query* that say what is wanted."""
    words = str(query or "").casefold().replace("_", " ").replace("-", " ").split()
    return [w for w in words if w not in _STOP_WORDS]


def text_matches(query: str, *texts: Any) -> bool:
    """Whether every meaningful word of *query* appears in *texts*."""
    words = query_words(query)
    if not words:
        return True
    hay = " ".join(str(t) for t in texts).casefold()
    hay = hay.replace("_", " ").replace("-", " ")
    return all(w in hay for w in words)


def matches(entry: Setting, query: str) -> bool:
    """Whether *query* names the entry by its id, name or aliases."""
    return text_matches(query, entry.id, entry.name, *entry.aliases)


_bound_endpoint: ContextVar[str] = ContextVar("bound_audio_endpoint", default="")


class SettingsProvider(Provider):
    """Windows settings, from :data:`CATALOGUE`."""

    kinds = ("setting",)
    level = Level.SYSTEM

    def __init__(
        self,
        catalogue: Optional[Tuple[Setting, ...]] = None,
        probe_ttl: float = PROBE_TTL,
    ) -> None:
        self._custom = catalogue is not None
        self._entries: Dict[str, Setting] = {
            s.id: s for s in (CATALOGUE if catalogue is None else catalogue)
        }
        self._probe_ttl = probe_ttl
        self._probed: Dict[str, Tuple[float, bool]] = {}
        self._lock = threading.Lock()

    def available(self) -> bool:
        return self._custom or sys.platform == "win32"

    # -- the catalogue ---------------------------------------------------------

    def _usable(self, entry: Setting) -> bool:
        with self._lock:
            cached = self._probed.get(entry.id)
        if cached and time.monotonic() - cached[0] < self._probe_ttl:
            return cached[1]
        try:
            ok = bool(entry.probe()) and (
                entry.source is None or bool(entry.source.available())
            )
        except (ComputerError, OSError) as e:
            logger.info("Setting %s is not offered on this PC: %s", entry.id, e)
            ok = False
        with self._lock:
            self._probed[entry.id] = (time.monotonic(), ok)
        return ok

    def _entry(self, address: str) -> Setting:
        kind, key = split_address(address)
        entry = self._entries.get(key) if kind == "setting" else None
        if entry is None or not self._usable(entry):
            raise NotFound(address, "pc_find kind 'setting' lists what this PC offers.")
        return entry

    def identity(self, address: str) -> str:
        source = self._entry(address).source
        if isinstance(source, Endpoint):
            from gaia.computer.providers.windows.audio import endpoint_identity

            return endpoint_identity(source.flow)
        return ""

    @contextmanager
    def bind_target(self, address: str, identity: str):
        token = _bound_endpoint.set(identity)
        try:
            yield
        finally:
            _bound_endpoint.reset(token)

    def _read(self, entry: Setting) -> Any:
        if entry.source is None:
            raise NotSupported(entry.note_now())
        return entry.codec.decode(entry.source.read())

    def _settable(self, entry: Setting) -> bool:
        return entry.settable and entry.source is not None

    def _resource(self, entry: Setting) -> Resource:
        notes = [entry.note_now()]
        properties: Dict[str, Any] = {}
        if entry.source is not None:
            try:
                properties["value"] = self._read(entry)
            except (ComputerError, OSError) as e:
                logger.warning("Reading setting %s failed: %s", entry.id, e)
                notes.append(f"Reading it failed: {e}")
        if entry.codec.unit:
            properties["unit"] = entry.codec.unit
        choices = entry.codec.values() if entry.source is not None else ()
        if choices and choices != ("on", "off"):
            properties["choices"] = list(choices)
        settable = self._settable(entry) and entry.risk_now() is not Risk.REFUSED
        if settable:
            notes.append(entry.unrestorable())
        return Resource(
            address=f"setting:{entry.id}",
            name=entry.name,
            properties=properties,
            settable=["value"] if settable else [],
            note=" ".join(n for n in notes if n),
        )

    # -- verbs -----------------------------------------------------------------

    def find(self, kind: str, query: str) -> List[Resource]:
        return [
            self._resource(entry)
            for entry in self._entries.values()
            if matches(entry, query) and self._usable(entry)
        ]

    def describe(self, address: str) -> Resource:
        return self._resource(self._entry(address))

    def property_spec(self, address: str, name: str) -> Optional[PropertySpec]:
        entry = self._entry(address)
        if name in ("unit", "choices"):
            return PropertySpec(name)
        if name != "value":
            return None
        if not self._settable(entry):
            return PropertySpec("value", description=entry.note_now())
        reason = entry.unrestorable()
        return PropertySpec(
            "value",
            settable=True,
            values=entry.codec.values(),
            risk=entry.risk_now(),
            restorable=not reason,
            description=" ".join(
                x for x in (entry.description or entry.name, reason) if x
            ),
        )

    def get(self, address: str, name: str) -> Any:
        entry = self._entry(address)
        if name == "value":
            return self._read(entry)
        resource = self._resource(entry)
        if name not in resource.properties:
            raise NotSupported(f"{address} has no property {name!r}.")
        return resource.properties[name]

    def set(self, address: str, name: str, value: Any) -> Any:
        entry = self._entry(address)
        if name != "value" or not self._settable(entry):
            raise NotSupported(f"{address} cannot be set. {entry.note_now()}".strip())
        raw = entry.codec.encode(value)
        entry.source.write(raw)
        return entry.codec.decode(raw)

    def close(self) -> None:
        if KeepAwake._on:
            KeepAwake().write(False)
