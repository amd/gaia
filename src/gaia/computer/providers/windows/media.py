# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What is playing on Windows, through the system media controls.

Each app that shares its playback with Windows (the media flyout) is a
``media:<app id>`` resource. Play, pause, next and previous are confirmed by
reading the playback state or the track back, never assumed.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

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
from gaia.computer.providers.windows.settings import text_matches, timed_call
from gaia.logger import get_logger

logger = get_logger(__name__)

READ_TIMEOUT = 5.0
#: How long an action gets to show up in the playback state or track.
CONFIRM_SECONDS = 3.0
PLAYING, PAUSED = 4, 5
ACTIONS = ("play", "pause", "next", "previous")
#: The control that must be enabled for each action, and the call that does it.
_CONTROLS = {
    "play": ("is_play_enabled", "try_play_async"),
    "pause": ("is_pause_enabled", "try_pause_async"),
    "next": ("is_next_enabled", "try_skip_next_async"),
    "previous": ("is_previous_enabled", "try_skip_previous_async"),
}


@dataclass(frozen=True)
class Playing:
    """One media session, as read from Windows."""

    key: str
    app: str
    title: str
    artist: str
    status: int
    enabled: Tuple[str, ...]

    @property
    def playing(self) -> bool:
        return self.status == PLAYING


def app_name(app_id: str) -> str:
    """``Spotify.exe`` -> ``Spotify``; ``Microsoft.ZuneMusic_8w..!Microsoft.ZuneMusic`` -> ``ZuneMusic``."""
    name = app_id.rsplit("!", 1)[-1]
    if name.lower().endswith(".exe"):
        name = name[:-4]
    return name.rsplit(".", 1)[-1] or app_id


def session_keys(app_ids: List[str]) -> List[str]:
    """Stable keys for sessions in order; a second session of one app gets ``#2``."""
    seen: Dict[str, int] = {}
    keys = []
    for app_id in app_ids:
        seen[app_id] = seen.get(app_id, 0) + 1
        keys.append(app_id if seen[app_id] == 1 else f"{app_id}#{seen[app_id]}")
    return keys


def _in_new_thread(
    make: Callable[[], Awaitable[Any]], what: str, timeout: float
) -> Any:
    def run() -> Any:
        from winrt.runtime import MTA, init_apartment

        init_apartment(MTA)
        return asyncio.run(asyncio.wait_for(make(), timeout))

    try:
        return timed_call(run, what, timeout + 2.0)
    except asyncio.TimeoutError as e:
        raise ComputerError(
            f"Windows did not finish {what} within {timeout:.0f} s. The media app may be busy."
        ) from e


async def _sessions() -> List[Tuple[str, Any]]:
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as Manager,  # pylint: disable=no-name-in-module
    )

    manager = await Manager.request_async()
    sessions = list(manager.get_sessions())
    keys = session_keys([s.source_app_user_model_id for s in sessions])
    return list(zip(keys, sessions))


async def _read(key: str, session: Any) -> Playing:
    info = session.get_playback_info()
    controls = info.controls
    title = artist = ""
    try:
        props = await session.try_get_media_properties_async()
        title, artist = props.title or "", props.artist or ""
    except OSError as e:
        logger.info("A media app did not share what is playing: %s", e)
    return Playing(
        key=key,
        app=app_name(session.source_app_user_model_id),
        title=title,
        artist=artist,
        status=int(info.playback_status),
        enabled=tuple(
            a for a, (flag, _) in _CONTROLS.items() if getattr(controls, flag)
        ),
    )


async def _read_all() -> List[Playing]:
    return [await _read(key, session) for key, session in await _sessions()]


async def _find(key: str) -> Any:
    for k, session in await _sessions():
        if k == key:
            return session
    return None


def is_done(action: str, before: Playing, now: Optional[Playing]) -> bool:
    """Whether *now* shows *action* took effect, compared with *before*."""
    if now is None:
        return False
    if action == "play":
        return now.status == PLAYING
    if action == "pause":
        return now.status == PAUSED
    return (now.title, now.artist) != (before.title, before.artist)


async def _act(key: str, action: str, before: Playing) -> Dict[str, Any]:
    session = await _find(key)
    if session is None:
        return {"confirmed": False, "detail": "the media session ended"}
    accepted = await getattr(session, _CONTROLS[action][1])()
    if not accepted:
        return {"confirmed": False, "detail": f"the app refused {action}"}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CONFIRM_SECONDS
    now: Optional[Playing] = None
    while loop.time() < deadline:
        session = await _find(key)
        now = await _read(key, session) if session is not None else None
        if is_done(action, before, now):
            return {
                "confirmed": True,
                "playing": now.playing,
                "title": now.title,
                "artist": now.artist,
            }
        await asyncio.sleep(0.15)
    detail = (
        "the playback state did not change"
        if action in ("play", "pause")
        else "the track did not change"
    )
    return {"confirmed": False, "detail": detail}


class MediaProvider(Provider):
    """System media sessions: what is playing, and play/pause/next/previous."""

    kinds = ("media",)
    level = Level.SYSTEM

    def available(self) -> bool:
        if sys.platform != "win32":
            return False
        # A spec lookup, not an import: start-up stays fast.
        return importlib.util.find_spec("winrt.windows.media.control") is not None

    def _all(self) -> List[Playing]:
        return _in_new_thread(_read_all, "reading media sessions", READ_TIMEOUT)

    def _one(self, address: str) -> Playing:
        kind, key = split_address(address)
        if kind == "media":
            for item in self._all():
                if item.key == key:
                    return item
        raise NotFound(
            address, "The app may have stopped playing; pc_find kind 'media'."
        )

    @staticmethod
    def _resource(item: Playing) -> Resource:
        note = "" if item.title else "The app does not share what is playing."
        return Resource(
            address=f"media:{item.key}",
            name=item.title or item.app,
            properties={
                "app": item.app,
                "title": item.title,
                "artist": item.artist,
                "playing": item.playing,
            },
            actions=list(item.enabled),
            note=note,
        )

    def find(self, kind: str, query: str) -> List[Resource]:
        out = []
        for item in self._all():
            if text_matches(
                query, "media music video playing", item.app, item.title, item.artist
            ):
                out.append(self._resource(item))
        return out

    def describe(self, address: str) -> Resource:
        return self._resource(self._one(address))

    def property_spec(self, address: str, name: str) -> Optional[PropertySpec]:
        self._one(address)
        if name in ("app", "title", "artist", "playing"):
            return PropertySpec(
                name,
                description=(
                    "Use the play or pause action." if name == "playing" else ""
                ),
            )
        return None

    def action_spec(self, address: str, name: str) -> Optional[ActionSpec]:
        item = self._one(address)
        if name not in ACTIONS or name not in item.enabled:
            return None
        return ActionSpec(name, Risk.REVERSIBLE, description=f"{name} {item.app}")

    def get(self, address: str, name: str) -> Any:
        resource = self.describe(address)
        if name not in resource.properties:
            raise NotSupported(f"{address} has no property {name!r}.")
        return resource.properties[name]

    def act(self, address: str, action: str, args: Dict[str, Any]) -> Dict[str, Any]:
        before = self._one(address)
        if action not in before.enabled:
            raise NotSupported(
                f"{before.app} does not offer {action} right now. "
                f"It offers: {', '.join(before.enabled) or 'nothing'}."
            )
        return _in_new_thread(
            lambda: _act(before.key, action, before),
            f"{action} in {before.app}",
            CONFIRM_SECONDS + READ_TIMEOUT,
        )
