# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Slack bridge's files: who it serves, and whether it is running.

* ``bridge.json``: written each time the bridge connects. While it names a
  member, automations also go to that member's DM. ``gaia slack decline``
  removes it. Never holds a token.
* ``bridge.lock``: held while the bridge runs (:mod:`gaia.messaging.bridge_lock`).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from pathlib import Path

from gaia.automations.files import StateFileError, read_json, write_json
from gaia.messaging.bridge_lock import BridgeLock

_REMEDY = "Start the Slack bridge again to rewrite it."


@dataclass
class BridgeConfig:
    #: The one Slack member the bridge answers.
    member_id: str = ""
    team_id: str = ""
    #: The bot's DM with that member, once Slack has named it.
    dm_channel_id: str = ""

    @property
    def linked(self) -> bool:
        return bool(self.member_id)


def slack_dir() -> Path:
    from gaia.home import gaia_home

    return gaia_home() / "slack"


def config_path() -> Path:
    return slack_dir() / "bridge.json"


def load_config() -> BridgeConfig:
    data = read_json(config_path(), _REMEDY) or {}
    values = {f.name: data[f.name] for f in fields(BridgeConfig) if f.name in data}
    if not all(isinstance(v, str) for v in values.values()):
        raise StateFileError(f"{config_path()} is not usable. {_REMEDY}")
    return BridgeConfig(**values)


def save_config(config: BridgeConfig) -> None:
    write_json(config_path(), asdict(config))


def clear_config() -> None:
    config_path().unlink(missing_ok=True)


def lock_path() -> Path:
    return slack_dir() / "bridge.lock"


def bridge_lock() -> BridgeLock:
    return BridgeLock(lock_path(), "Slack")


def is_running() -> bool:
    """True while a connected Slack bridge delivers automations."""
    return lock_path().exists() and bridge_lock().held()
