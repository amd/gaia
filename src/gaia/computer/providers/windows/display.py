# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Displays on Windows: resolution, refresh rate, scale, primary, brightness.

Brightness is offered only where the hardware lets Windows change it: a
built-in panel through WMI, or an external monitor that answers DDC/CI. Every
other display says so in its note instead of pretending.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from gaia.computer.errors import ComputerError, NotFound, NotSupported
from gaia.computer.model import (
    Level,
    PropertySpec,
    Provider,
    Resource,
    Risk,
    split_address,
)
from gaia.computer.providers.windows._com import COM
from gaia.computer.providers.windows.settings import (
    Number,
    text_matches,
    timed_call,
)
from gaia.logger import get_logger

logger = get_logger(__name__)

ENUM_CURRENT_SETTINGS = -1
MONITORINFOF_PRIMARY = 1
EDD_GET_DEVICE_INTERFACE_NAME = 1
#: Per-monitor DPI awareness v2, set on the calling thread only.
_PER_MONITOR_V2 = -4
#: How long a monitor's brightness support is trusted before asking again.
SUPPORT_TTL = 60.0
# One DDC round trip can take 60 ms. Let discovery and the immediate display
# summary share the probe, without delaying live property reads or verification.
DDC_SUMMARY_TTL = 0.100
DDC_TIMEOUT = 5.0
WMI_TIMEOUT = 5.0
QDC_ONLY_ACTIVE_PATHS = 0x2
#: Output technologies of a panel built into the PC (internal, eDP, embedded UDI).
_BUILT_IN = (0x80000000, 11, 13)

NO_PANEL_BRIGHTNESS = (
    "Windows cannot change this built-in display's brightness through WMI. Use the "
    "brightness keys or Settings > System > Display."
)
NO_BRIGHTNESS = (
    "Windows cannot change this display's brightness: it is not a built-in panel "
    "and the monitor does not answer DDC/CI. Use the monitor's own buttons, or turn "
    "on DDC/CI in the monitor's menu."
)


class _MonitorInfoEx(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class _DisplayDevice(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("DeviceName", wintypes.WCHAR * 32),
        ("DeviceString", wintypes.WCHAR * 128),
        ("StateFlags", wintypes.DWORD),
        ("DeviceID", wintypes.WCHAR * 128),
        ("DeviceKey", wintypes.WCHAR * 128),
    ]


class _DevMode(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD),
        ("dmPosition", ctypes.c_long * 2),
        ("dmDisplayOrientation", wintypes.DWORD),
        ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD),
        ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD),
        ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD),
        ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD),
        ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD),
        ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD),
        ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD),
        ("dmPanningHeight", wintypes.DWORD),
    ]


class _Luid(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _PathInfo(ctypes.Structure):
    _fields_ = [
        ("sourceAdapter", _Luid),
        ("sourceId", ctypes.c_uint32),
        ("sourceMode", ctypes.c_uint32),
        ("sourceStatus", ctypes.c_uint32),
        ("targetAdapter", _Luid),
        ("targetId", ctypes.c_uint32),
        ("targetMode", ctypes.c_uint32),
        ("outputTechnology", ctypes.c_uint32),
        ("rotation", ctypes.c_uint32),
        ("scaling", ctypes.c_uint32),
        ("refreshRate", ctypes.c_uint32 * 2),
        ("scanLineOrdering", ctypes.c_uint32),
        ("targetAvailable", wintypes.BOOL),
        ("targetStatus", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
    ]


class _DeviceInfoHeader(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("size", ctypes.c_uint32),
        ("adapterId", _Luid),
        ("id", ctypes.c_uint32),
    ]


class _SourceName(ctypes.Structure):
    _fields_ = [("header", _DeviceInfoHeader), ("gdiName", wintypes.WCHAR * 32)]


class _TargetName(ctypes.Structure):
    _fields_ = [
        ("header", _DeviceInfoHeader),
        ("flags", ctypes.c_uint32),
        ("outputTechnology", ctypes.c_uint32),
        ("edidManufactureId", ctypes.c_uint16),
        ("edidProductCodeId", ctypes.c_uint16),
        ("connectorInstance", ctypes.c_uint32),
        ("friendlyName", wintypes.WCHAR * 64),
        ("devicePath", wintypes.WCHAR * 128),
    ]


class _PhysicalMonitor(ctypes.Structure):
    _fields_ = [
        ("hPhysicalMonitor", wintypes.HANDLE),
        ("szPhysicalMonitorDescription", wintypes.WCHAR * 128),
    ]


@dataclass
class Display:
    """One display, as read from Windows."""

    number: int
    device: str
    name: str
    width: int
    height: int
    refresh_hz: int
    scale: int
    primary: bool
    #: PnP path of the monitor, used to match it to WMI.
    interface: str = ""
    handle: int = 0
    built_in: bool = False


def display_number(device: str) -> int:
    """``\\\\.\\DISPLAY2`` -> 2."""
    digits = "".join(ch for ch in device.rsplit("DISPLAY", 1)[-1] if ch.isdigit())
    if not digits:
        raise ComputerError(f"Unexpected display device name {device!r}.")
    return int(digits)


def wmi_instance_prefix(interface: str) -> str:
    """``\\\\?\\DISPLAY#ABC0001#4&1&UID1#{guid}`` -> ``display\\abc0001\\4&1&uid1``."""
    parts = interface.split("#")
    if len(parts) < 3:
        return ""
    return "\\".join(
        p for p in (parts[0].rsplit("\\", 1)[-1], parts[1], parts[2])
    ).casefold()


@dataclass(frozen=True)
class Target:
    """What the display configuration says about the monitor behind a GDI device."""

    friendly_name: str
    device_path: str
    built_in: bool


def _targets() -> Dict[str, Target]:
    """GDI device name (e.g. ``DISPLAY1``) -> its monitor, for every active path."""
    user32 = ctypes.windll.user32
    paths_n, modes_n = ctypes.c_uint32(), ctypes.c_uint32()
    rc = user32.GetDisplayConfigBufferSizes(
        QDC_ONLY_ACTIVE_PATHS, ctypes.byref(paths_n), ctypes.byref(modes_n)
    )
    if rc:
        raise ComputerError(f"Windows did not size the display configuration ({rc}).")
    paths = (_PathInfo * max(1, paths_n.value))()
    modes = (ctypes.c_byte * (64 * max(1, modes_n.value)))()
    rc = user32.QueryDisplayConfig(
        QDC_ONLY_ACTIVE_PATHS,
        ctypes.byref(paths_n),
        paths,
        ctypes.byref(modes_n),
        modes,
        None,
    )
    if rc:
        raise ComputerError(f"Windows did not report the display configuration ({rc}).")
    out: Dict[str, Target] = {}
    for path in paths[: paths_n.value]:
        source = _SourceName(
            header=_DeviceInfoHeader(
                1, ctypes.sizeof(_SourceName), path.sourceAdapter, path.sourceId
            )
        )
        target = _TargetName(
            header=_DeviceInfoHeader(
                2, ctypes.sizeof(_TargetName), path.targetAdapter, path.targetId
            )
        )
        for info in (source, target):
            rc = user32.DisplayConfigGetDeviceInfo(ctypes.byref(info))
            if rc:
                raise ComputerError(f"Windows did not describe a display path ({rc}).")
        out[source.gdiName] = Target(
            friendly_name=target.friendlyName,
            device_path=target.devicePath,
            built_in=path.outputTechnology in _BUILT_IN,
        )
    return out


def _enumerate() -> List[Display]:
    user32 = ctypes.windll.user32
    shcore = ctypes.windll.shcore
    user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    previous = user32.SetThreadDpiAwarenessContext(_PER_MONITOR_V2)
    handles: List[int] = []
    proc = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        wintypes.LPARAM,
    )
    callback = proc(lambda h, _dc, _rc, _lp: handles.append(h) or True)
    targets = _targets()
    try:
        if not user32.EnumDisplayMonitors(None, None, callback, 0):
            raise ComputerError(
                f"Windows did not list the displays: {ctypes.WinError()}"
            )
        out = []
        for handle in handles:
            info = _MonitorInfoEx(cbSize=ctypes.sizeof(_MonitorInfoEx))
            if not user32.GetMonitorInfoW(handle, ctypes.byref(info)):
                raise ComputerError(
                    f"Windows did not describe a display: {ctypes.WinError()}"
                )
            mode = _DevMode(dmSize=ctypes.sizeof(_DevMode))
            if not user32.EnumDisplaySettingsW(
                info.szDevice, ENUM_CURRENT_SETTINGS, ctypes.byref(mode)
            ):
                raise ComputerError(
                    f"Windows did not report a display's mode: {ctypes.WinError()}"
                )
            dpi_x, dpi_y = ctypes.c_uint(), ctypes.c_uint()
            if shcore.GetDpiForMonitor(
                handle, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)
            ):
                raise ComputerError("Windows did not report a display's scale.")
            target = targets.get(info.szDevice)
            name, interface = "Display", ""
            if target is not None:
                name, interface = target.friendly_name or name, target.device_path
            else:
                monitor = _DisplayDevice(cb=ctypes.sizeof(_DisplayDevice))
                if user32.EnumDisplayDevicesW(
                    info.szDevice,
                    0,
                    ctypes.byref(monitor),
                    EDD_GET_DEVICE_INTERFACE_NAME,
                ):
                    name, interface = monitor.DeviceString or name, monitor.DeviceID
            out.append(
                Display(
                    number=display_number(info.szDevice),
                    device=info.szDevice,
                    name=name,
                    width=int(mode.dmPelsWidth),
                    height=int(mode.dmPelsHeight),
                    refresh_hz=int(mode.dmDisplayFrequency),
                    scale=int(round(dpi_x.value / 96 * 100)),
                    primary=bool(info.dwFlags & MONITORINFOF_PRIMARY),
                    interface=interface,
                    handle=int(handle),
                    built_in=bool(target and target.built_in),
                )
            )
        return sorted(out, key=lambda d: d.number)
    finally:
        user32.SetThreadDpiAwarenessContext(previous)


# -- brightness: DDC/CI for external monitors, WMI for built-in panels ---------


class Brightness:
    """How one display's brightness is read and changed."""

    def read(self) -> int:
        raise NotImplementedError

    def write(self, percent: int) -> int:
        """Apply *percent*; return the value a read-back will show."""
        raise NotImplementedError


def _with_physical(handle: int, fn):
    dxva2 = ctypes.windll.dxva2
    count = wintypes.DWORD()
    if not dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(
        wintypes.HMONITOR(handle), ctypes.byref(count)
    ):
        raise ComputerError(f"Windows could not reach the monitor: {ctypes.WinError()}")
    monitors = (_PhysicalMonitor * max(1, count.value))()
    if not dxva2.GetPhysicalMonitorsFromHMONITOR(
        wintypes.HMONITOR(handle), count.value, monitors
    ):
        raise ComputerError(f"Windows could not reach the monitor: {ctypes.WinError()}")
    try:
        return fn(monitors[0].hPhysicalMonitor)
    finally:
        dxva2.DestroyPhysicalMonitors(count.value, monitors)


def _ddc_range(physical) -> Tuple[int, int, int]:
    low, cur, high = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
    if not ctypes.windll.dxva2.GetMonitorBrightness(
        physical, ctypes.byref(low), ctypes.byref(cur), ctypes.byref(high)
    ):
        raise NotSupported(NO_BRIGHTNESS)
    return low.value, cur.value, high.value


def to_percent(low: int, current: int, high: int) -> int:
    """A monitor's raw brightness as 0-100."""
    if high <= low:
        return 100
    return int(round((current - low) * 100 / (high - low)))


def from_percent(low: int, high: int, percent: int) -> int:
    """0-100 as the monitor's raw brightness."""
    return low + int(round(percent * (high - low) / 100))


@dataclass
class DdcBrightness(Brightness):
    """An external monitor that answers DDC/CI."""

    handle: int
    _sample: Optional[Tuple[float, int]] = field(
        default=None, init=False, repr=False, compare=False
    )
    _lock: threading.RLock = field(
        default_factory=threading.RLock, init=False, repr=False, compare=False
    )

    def summary(self) -> int:
        with self._lock:
            if self._sample is not None:
                at, value = self._sample
                if time.monotonic() - at < DDC_SUMMARY_TTL:
                    return value
            return self.read()

    def read(self) -> int:
        def work() -> int:
            return to_percent(*_with_physical(self.handle, _ddc_range))

        with self._lock:
            self._sample = None
            value = timed_call(work, "reading the monitor's brightness", DDC_TIMEOUT)
            self._sample = time.monotonic(), value
            return value

    def write(self, percent: int) -> int:
        def work() -> int:
            def apply(physical) -> int:
                low, _, high = _ddc_range(physical)
                raw = from_percent(low, high, percent)
                if not ctypes.windll.dxva2.SetMonitorBrightness(physical, raw):
                    raise ComputerError(
                        f"The monitor refused the brightness change: {ctypes.WinError()}"
                    )
                # The monitor's steps may not land on every percent.
                return to_percent(low, raw, high)

            return _with_physical(self.handle, apply)

        with self._lock:
            # A refused or timed-out write can still change the monitor later.
            self._sample = None
            return timed_call(work, "changing the monitor's brightness", DDC_TIMEOUT)


def _wmi_rows(query: str) -> List[Any]:
    import comtypes.client

    locator = comtypes.client.CreateObject("WbemScripting.SWbemLocator", dynamic=True)
    rows = locator.ConnectServer(".", "root\\wmi").ExecQuery(query)
    return [rows.ItemIndex(i) for i in range(rows.Count)]


def _wql_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _prop(row: Any, name: str) -> Any:
    return row.Properties_.Item(name).Value


def wmi_panels() -> Dict[str, int]:
    """``{instance name: brightness}`` for built-in panels WMI can drive."""
    import comtypes

    def work() -> Dict[str, int]:
        try:
            rows = _wmi_rows(
                "SELECT InstanceName, CurrentBrightness FROM WmiMonitorBrightness"
            )
        except comtypes.COMError as e:
            # WMI's own reason, e.g. "Not supported", is in the exception details.
            details = e.args[2] if len(e.args) > 2 and e.args[2] else ()
            reason = str(details[0]).strip() if details and details[0] else str(e)
            raise ComputerError(f"WMI says: {reason}") from e
        return {
            str(_prop(r, "InstanceName")): int(_prop(r, "CurrentBrightness"))
            for r in rows
        }

    return COM.call(work, WMI_TIMEOUT)


@dataclass
class WmiBrightness(Brightness):
    """A built-in panel, through WMI."""

    instance: str

    def read(self) -> int:
        panels = wmi_panels()
        if self.instance not in panels:
            raise ComputerError("The built-in display no longer reports brightness.")
        return panels[self.instance]

    def write(self, percent: int) -> int:
        def work() -> None:
            rows = _wmi_rows(
                "SELECT * FROM WmiMonitorBrightnessMethods WHERE InstanceName='"
                f"{_wql_text(self.instance)}'"
            )
            if not rows:
                raise ComputerError("The built-in display no longer takes brightness.")
            method = rows[0].Methods_.Item("WmiSetBrightness")
            params = method.InParameters.SpawnInstance_()
            params.Properties_.Item("Timeout").Value = 1
            params.Properties_.Item("Brightness").Value = int(percent)
            rows[0].ExecMethod_("WmiSetBrightness", params)

        COM.call(work, WMI_TIMEOUT)
        return percent


class DisplayProvider(Provider):
    """Every display attached to the desktop."""

    kinds = ("display",)
    level = Level.SYSTEM

    def __init__(self) -> None:
        self._lock = threading.Lock()
        #: Per monitor: when checked, how to drive it (or None), and why not.
        self._support: Dict[
            Tuple[str, int, bool], Tuple[float, Optional[Brightness], str]
        ] = {}

    def available(self) -> bool:
        if sys.platform != "win32":
            return False
        return bool(_enumerate())

    # -- reading ---------------------------------------------------------------

    def _support_of(self, display: Display) -> Tuple[Optional[Brightness], str]:
        """How to drive the display's brightness, or None and why not."""
        key = (display.interface or display.device, display.handle, display.built_in)
        with self._lock:
            cached = self._support.get(key)
        if cached and time.monotonic() - cached[0] < SUPPORT_TTL:
            return cached[1], cached[2]
        found: Optional[Brightness] = None
        why = NO_BRIGHTNESS
        if display.built_in:
            # Only a built-in panel is worth asking WMI about.
            why = NO_PANEL_BRIGHTNESS
            prefix = wmi_instance_prefix(display.interface)
            try:
                for instance in wmi_panels():
                    if prefix and instance.casefold().startswith(prefix):
                        found = WmiBrightness(instance)
            except ComputerError as e:
                why = f"{NO_PANEL_BRIGHTNESS} ({e})"
        else:
            ddc = DdcBrightness(display.handle)
            try:
                ddc.read()
                found = ddc
            except NotSupported:
                found = None
        with self._lock:
            self._support[key] = (time.monotonic(), found, "" if found else why)
        return found, "" if found else why

    def _displays(self) -> List[Display]:
        return _enumerate()

    def _display(self, address: str) -> Display:
        kind, key = split_address(address)
        if kind == "display" and key.isdigit():
            for display in self._displays():
                if display.number == int(key):
                    return display
        raise NotFound(address, "pc_find kind 'display' lists the displays.")

    @staticmethod
    def _mode(display: Display) -> Dict[str, Any]:
        return {
            "name": display.name,
            "resolution": f"{display.width}x{display.height}",
            "refresh_hz": display.refresh_hz,
            "scale": display.scale,
            "primary": display.primary,
        }

    def _resource(self, display: Display) -> Resource:
        properties = self._mode(display)
        brightness, note = self._support_of(display)
        if brightness is not None:
            properties["brightness"] = (
                brightness.summary()
                if isinstance(brightness, DdcBrightness)
                else brightness.read()
            )
        return Resource(
            address=f"display:{display.number}",
            name=display.name,
            properties=properties,
            settable=["brightness"] if brightness is not None else [],
            note=note,
        )

    def find(self, kind: str, query: str) -> List[Resource]:
        out = []
        for display in self._displays():
            primary = "primary main" if display.primary else ""
            if text_matches(
                query, "display monitor screen", display.number, display.name, primary
            ):
                out.append(self._resource(display))
        return out

    def describe(self, address: str) -> Resource:
        return self._resource(self._display(address))

    def property_spec(self, address: str, name: str) -> Optional[PropertySpec]:
        display = self._display(address)
        if name == "brightness":
            brightness, why = self._support_of(display)
            return PropertySpec(
                "brightness",
                settable=brightness is not None,
                risk=Risk.REVERSIBLE,
                description="0-100." if brightness is not None else why,
            )
        if name in ("name", "resolution", "refresh_hz", "scale", "primary"):
            return PropertySpec(
                name,
                description=(
                    "Change it in Settings > System > Display."
                    if name != "name"
                    else ""
                ),
            )
        return None

    def get(self, address: str, name: str) -> Any:
        display = self._display(address)
        if name == "brightness":
            brightness, why = self._support_of(display)
            if brightness is None:
                raise NotSupported(why)
            return brightness.read()
        properties = self._mode(display)
        if name not in properties:
            raise NotSupported(f"{address} has no property {name!r}.")
        return properties[name]

    def set(self, address: str, name: str, value: Any) -> Any:
        display = self._display(address)
        if name != "brightness":
            raise NotSupported(
                f"{name!r} cannot be set on {address}; only brightness can, "
                "where the monitor allows it."
            )
        brightness, why = self._support_of(display)
        if brightness is None:
            raise NotSupported(why)
        return brightness.write(Number(0, 100).encode(value))
