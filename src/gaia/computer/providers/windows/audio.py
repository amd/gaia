# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Audio devices on Windows, and the one helper every audio call goes through.

Speakers, headphones and microphones are ``device:audio/<id>`` resources whose
``default`` property can be switched. Volume and mute are settings (see
:mod:`.settings`); they reach the endpoint through :func:`read_endpoint` and
:func:`write_endpoint` here, so there is one COM path for audio, not two.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from gaia.computer.engine import same_value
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
from gaia.computer.providers.windows.settings import text_matches
from gaia.logger import get_logger

logger = get_logger(__name__)

#: Endpoint data flows, by the word the model sees.
FLOWS = {"output": 0, "input": 1}
#: Windows' "Set as default device" sets these roles: console and multimedia.
ROLES = (0, 1)
STATE_ACTIVE, STATE_UNPLUGGED = 0x1, 0x8
#: PKEY_Device_FriendlyName.
_FRIENDLY_NAME = ("{a45c254e-df1c-4efd-8020-67d146a850e0}", 14)
_E_NOTFOUND = 0x80070490
_TIMEOUT = 5.0
PREFIX = "audio/"


class NoAudioDevice(NotSupported):
    """There is no default device for that direction."""


# -- the COM helper ------------------------------------------------------------


def _enumerator():
    import comtypes
    from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
    from pycaw.constants import CLSID_MMDeviceEnumerator

    return comtypes.CoCreateInstance(
        CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER
    )


def _hresult(e: Exception) -> int:
    return (getattr(e, "hresult", 0) or 0) & 0xFFFFFFFF


def _default_device(flow: str, role: int = 0):
    import comtypes

    try:
        return _enumerator().GetDefaultAudioEndpoint(FLOWS[flow], role)
    except comtypes.COMError as e:
        if _hresult(e) == _E_NOTFOUND:
            raise NoAudioDevice(
                f"This PC has no default audio {flow} device. Connect or enable one "
                "in Settings > System > Sound."
            ) from e
        raise ComputerError(
            f"Windows could not read the default audio {flow} device: {e}"
        ) from e


def endpoint_identity(flow: str) -> str:
    """Capture the default endpoint before a volume or mute operation."""
    return COM.call(lambda: _default_device(flow).GetId(), _TIMEOUT)


def _volume_interface(flow: str, expected_id: str = ""):
    import comtypes
    from pycaw.api.endpointvolume import IAudioEndpointVolume

    device = _default_device(flow)
    if expected_id and device.GetId() != expected_id:
        raise ComputerError(
            "The default audio device changed. Check the original device "
            "before trying again."
        )
    iface = device.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
    return iface.QueryInterface(IAudioEndpointVolume)


_ENDPOINT_READ: Dict[str, Callable[[Any], Any]] = {
    "volume": lambda v: int(round(v.GetMasterVolumeLevelScalar() * 100)),
    "mute": lambda v: bool(v.GetMute()),
}
_ENDPOINT_WRITE: Dict[str, Callable[[Any, Any], Any]] = {
    "volume": lambda v, x: v.SetMasterVolumeLevelScalar(float(x) / 100.0, None),
    "mute": lambda v, x: v.SetMute(int(bool(x)), None),
}


def read_endpoint(flow: str, what: str, expected_id: str = "") -> Any:
    """``volume`` (0-100) or ``mute`` (bool) of the default *flow* device."""
    return COM.call(
        lambda: _ENDPOINT_READ[what](_volume_interface(flow, expected_id)), _TIMEOUT
    )


def write_endpoint(flow: str, what: str, value: Any, expected_id: str = "") -> None:
    """Set ``volume`` or ``mute`` on the default *flow* device."""
    COM.call(
        lambda: _ENDPOINT_WRITE[what](_volume_interface(flow, expected_id), value),
        _TIMEOUT,
    )


def has_default_endpoint(flow: str) -> bool:
    """Whether a default *flow* device exists right now."""
    try:
        COM.call(lambda: _default_device(flow), _TIMEOUT)
    except NoAudioDevice:
        return False
    return True


# -- devices -------------------------------------------------------------------


@dataclass(frozen=True)
class AudioDevice:
    """One endpoint, as read from Windows."""

    endpoint_id: str
    name: str
    flow: str
    default: bool
    connected: bool

    @property
    def key(self) -> str:
        return device_key(self.endpoint_id)


def device_key(endpoint_id: str) -> str:
    """The stable part of an endpoint id: ``{0.0.0.00000000}.{guid}`` -> ``guid``."""
    return endpoint_id.rsplit(".", 1)[-1].strip("{}").lower()


def _friendly_name(device) -> str:
    from comtypes import GUID
    from pycaw.api.mmdeviceapi import PROPERTYKEY

    store = device.OpenPropertyStore(0)
    key = PROPERTYKEY()
    key.fmtid = GUID(_FRIENDLY_NAME[0])
    key.pid = _FRIENDLY_NAME[1]
    value = store.GetValue(key)
    try:
        return str(value.GetValue() or "")
    finally:
        value.clear()


def _default_ids(enumerator, flow: str) -> Tuple[Optional[str], ...]:
    import comtypes

    ids = []
    for role in ROLES:
        try:
            ids.append(enumerator.GetDefaultAudioEndpoint(FLOWS[flow], role).GetId())
        except comtypes.COMError as e:
            if _hresult(e) != _E_NOTFOUND:
                raise
            ids.append(None)
    return tuple(ids)


def _list_devices() -> List[AudioDevice]:
    enumerator = _enumerator()
    out: List[AudioDevice] = []
    for flow, code in FLOWS.items():
        default = _default_ids(enumerator, flow)[0]
        collection = enumerator.EnumAudioEndpoints(code, STATE_ACTIVE | STATE_UNPLUGGED)
        for i in range(collection.GetCount()):
            device = collection.Item(i)
            endpoint_id = device.GetId()
            out.append(
                AudioDevice(
                    endpoint_id=endpoint_id,
                    name=_friendly_name(device),
                    flow=flow,
                    default=endpoint_id == default,
                    connected=device.GetState() == STATE_ACTIVE,
                )
            )
    return out


def list_devices() -> List[AudioDevice]:
    """Every connected or unplugged audio endpoint, outputs first."""
    return COM.call(_list_devices, _TIMEOUT)


def _set_default(endpoint_id: str, roles: Tuple[int, ...] = ROLES) -> None:
    import comtypes
    from pycaw.api.policyconfig import IPolicyConfig
    from pycaw.constants import CLSID_CPolicyConfigClient

    policy = comtypes.CoCreateInstance(
        CLSID_CPolicyConfigClient, IPolicyConfig, comtypes.CLSCTX_ALL
    )
    for role in roles:
        policy.SetDefaultEndpoint(endpoint_id, role)


def _current_defaults(flow: str) -> Tuple[Optional[str], ...]:
    return COM.call(lambda: _default_ids(_enumerator(), flow), _TIMEOUT)


#: Words people use for each direction, so "speakers" or "mic" finds them.
_FLOW_WORDS = {
    "output": "audio sound output speaker speakers headphones headset playback",
    "input": "audio sound input microphone mic recording headset",
}


class AudioProvider(Provider):
    """Speakers, headphones and microphones; switches the default device."""

    kinds = ("device",)
    level = Level.SYSTEM

    def __init__(self) -> None:
        self._lock = threading.Lock()
        #: The default endpoint ids per role before GAIA last switched, per flow.
        self._previous: Dict[str, Tuple[Optional[str], ...]] = {}

    def available(self) -> bool:
        import importlib.util
        import sys

        # Cheap on purpose: the first real call starts COM and reports any failure.
        return sys.platform == "win32" and all(
            importlib.util.find_spec(name) is not None for name in ("comtypes", "pycaw")
        )

    # -- reading ---------------------------------------------------------------

    def _devices(self) -> List[AudioDevice]:
        return list_devices()

    def _device(self, address: str) -> AudioDevice:
        kind, key = split_address(address)
        if kind != "device" or not key.startswith(PREFIX):
            raise NotFound(address)
        wanted = key[len(PREFIX) :].lower()
        for device in self._devices():
            if device.key == wanted:
                return device
        raise NotFound(address, "The device may have been unplugged or disabled.")

    @staticmethod
    def _resource(device: AudioDevice) -> Resource:
        note = ""
        if not device.connected:
            note = "Unplugged: connect it before making it the default."
        return Resource(
            address=f"device:{PREFIX}{device.key}",
            name=device.name,
            properties={
                "name": device.name,
                "type": device.flow,
                "default": device.default,
                "connected": device.connected,
            },
            settable=["default"] if device.connected else [],
            note=note,
        )

    def find(self, kind: str, query: str) -> List[Resource]:
        devices = self._devices()
        # A device named in the query beats every device of its direction.
        named = [d for d in devices if text_matches(query, d.name)]
        if not named:
            named = [
                d for d in devices if text_matches(query, d.name, _FLOW_WORDS[d.flow])
            ]
        return [self._resource(d) for d in named]

    def describe(self, address: str) -> Resource:
        return self._resource(self._device(address))

    def property_spec(self, address: str, name: str) -> Optional[PropertySpec]:
        device = self._device(address)
        if name == "default":
            return PropertySpec(
                "default",
                settable=device.connected,
                values=(True, False),
                risk=Risk.REVERSIBLE,
                description=f"Whether this is the default audio {device.flow} device.",
            )
        if name in ("name", "type", "connected"):
            return PropertySpec(name)
        return None

    def get(self, address: str, name: str) -> Any:
        resource = self.describe(address)
        if name not in resource.properties:
            raise NotSupported(f"{address} has no property {name!r}.")
        return resource.properties[name]

    # -- changing --------------------------------------------------------------

    def set(self, address: str, name: str, value: Any) -> Any:
        if name != "default":
            raise NotSupported(f"Only 'default' can be set on {address}.")
        want = coerce_bool(value)
        device = self._device(address)
        if not device.connected:
            raise NotSupported(
                f"{device.name} is unplugged; connect it before making it the default."
            )
        with self._lock:
            current = _current_defaults(device.flow)
            if want:
                if current[0] != device.endpoint_id:
                    self._previous[device.flow] = current
                    COM.call(lambda: _set_default(device.endpoint_id), _TIMEOUT)
                return True
            if current[0] != device.endpoint_id:
                return False
            previous = self._previous.get(device.flow)
            if not previous or not previous[0] or previous[0] == device.endpoint_id:
                raise NotSupported(
                    f"Windows always has one default audio {device.flow} device. "
                    "Set 'default' to true on the device that should take over instead."
                )
            self._restore_defaults(previous)
            self._previous.pop(device.flow, None)
            return False

    @staticmethod
    def _restore_defaults(previous: Tuple[Optional[str], ...]) -> None:
        def work() -> None:
            for role, endpoint_id in zip(ROLES, previous):
                if endpoint_id:
                    _set_default(endpoint_id, (role,))

        COM.call(work, _TIMEOUT)


def coerce_bool(value: Any) -> bool:
    """On/true/yes/1 -> True, off/false/no/0 -> False, as the engine reads them."""
    if same_value(value, True):
        return True
    if same_value(value, False):
        return False
    raise NotSupported(f"{value!r} is not on or off.")
