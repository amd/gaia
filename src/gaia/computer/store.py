# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Where a person's saved computer-use level lives: the OS credential store.

Imported by the agent harness, the CLI and the MCP server alike, so it depends
on nothing above :mod:`gaia.computer`. The credential store is reached through
:mod:`gaia.connectors.keyring_access`, imported on first use, so a weak keyring
backend is refused here as it is for every other GAIA secret.

The CLI saves the level after interactive confirmation. The MCP server
cannot raise it. GAIA's file tools and ``gaia config set`` cannot edit this
credential. The helper below detects literal references for callers that
choose to check them. Neither the shell nor ``run_python`` enforces it.

Any program running as this user can write its own credential
store. Code the user lets run (``run_python`` or the shell under Full access, or
anything outside GAIA) could write it directly. Locking computer
use off with ``GAIA_COMPUTER_USE=off`` holds whatever is saved.
"""

from __future__ import annotations

import re

from gaia.computer.errors import ComputerError
from gaia.computer.gate import CapabilityStore
from gaia.computer.model import Level
from gaia.logger import get_logger

logger = get_logger(__name__)

#: Where the saved level lives in the OS credential store.
KEYRING_SERVICE = "gaia-computer-use"
KEYRING_LEVEL_KEY = "level"

_TOUCHES_LEVEL = re.compile(
    re.escape(KEYRING_SERVICE) + r"|computer-use\s+enable", re.IGNORECASE
)


def touches_saved_level(text: str) -> bool:
    """Whether a command line or a script names the saved level's credential."""
    return bool(_TOUCHES_LEVEL.search(str(text or "")))


#: Suggested explanation for callers that reject direct credential edits.
SAVED_LEVEL_REFUSAL = (
    "Refused: this would change whether GAIA may control this PC, which only the "
    "user decides. Ask them to choose a computer-use level."
)


def clear_saved_level() -> None:
    """Remove the shared level on a full purge of the default GAIA home."""
    from gaia.connectors import keyring_access

    if keyring_access.read_for_delete(KEYRING_SERVICE, KEYRING_LEVEL_KEY) is not None:
        keyring_access.delete(KEYRING_SERVICE, KEYRING_LEVEL_KEY)


class KeyringCapabilityStore(CapabilityStore):
    """The saved level, kept in the OS credential store.

    Written only on a person's answer (see the module docstring for what is
    and is not protected). Reading fails closed: a credential store that cannot
    be read is off.
    """

    def load(self) -> Level:
        try:
            return self.read_saved()
        except ComputerError as exc:
            logger.error("%s Computer use stays off.", exc)
            return Level.OFF

    def read_saved(self) -> Level:
        from gaia.connectors import keyring_access
        from gaia.connectors.errors import ConnectorsError

        try:
            raw = keyring_access.read(KEYRING_SERVICE, KEYRING_LEVEL_KEY)
        except (keyring_access.errors.KeyringError, ConnectorsError) as e:
            raise ComputerError(
                "Could not read the saved computer-use level from the OS credential "
                "store. Check that the credential store is available, then run "
                "`gaia computer-use status`."
            ) from e
        if raw is None:
            return Level.OFF
        try:
            return Level(raw)
        except ValueError as exc:
            raise ComputerError(
                "The saved computer-use level is invalid. Run "
                "`gaia computer-use disable` to replace it."
            ) from exc

    def save(self, level: Level) -> None:
        from gaia.connectors import keyring_access
        from gaia.connectors.errors import ConnectorsError

        try:
            keyring_access.write(KEYRING_SERVICE, KEYRING_LEVEL_KEY, level.value)
        except (keyring_access.errors.KeyringError, ConnectorsError) as e:
            raise ComputerError(
                f"Could not save the computer-use level in the OS credential store: "
                f"{e}. Check that the credential store is available."
            ) from e
