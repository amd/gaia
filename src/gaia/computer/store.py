# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Where a person's saved computer-use level lives: the OS credential store.

Imported by the agent harness, the CLI and the MCP server alike, so it depends
on nothing above :mod:`gaia.computer`. The credential store is reached through
:mod:`gaia.connectors.keyring_access`, imported on first use, so a weak keyring
backend is refused here as it is for every other GAIA secret.

Four things write it, each only on a real person's answer: ``gaia computer-use
enable`` at an interactive terminal (typed confirmation),
``request_computer_use(keep=true)`` when the person approves a prompt that says
it keeps computer use on, the desktop app's main process after its own native
dialog (``apps/webui/services/computer-use.cjs``), and the terminal app after a
typed ``/computer-use confirm`` (``tui/internal/computeruse``). The Agent UI's
HTTP API only lowers it (``gaia.ui.routers.computer_use``).

What is protected: it is not a file, so GAIA's file tools cannot write it, and
``gaia config set`` has no key for it. The shell tool refuses a command line
that names the credential or ``computer-use enable``, and ``run_python``
refuses code that names the credential (:func:`touches_saved_level`).

What is not: any program running as this user can write its own credential
store. Code the user lets run (``run_python`` or the shell under Full access, or
anything outside GAIA) could write it under another spelling. Locking computer
use off with ``GAIA_COMPUTER_USE=off`` holds whatever is saved.
"""

from __future__ import annotations

import os
import re

from gaia.computer.errors import ComputerError
from gaia.computer.gate import CapabilityStore
from gaia.computer.model import Level
from gaia.computer.providers import simulated
from gaia.logger import get_logger

logger = get_logger(__name__)

#: Where the saved level lives in the OS credential store.
KEYRING_SERVICE = "gaia-computer-use"
KEYRING_LEVEL_KEY = "level"
#: The simulated PC's level (off, system or apps). Read only while the
#: simulated PC is what this process drives; the real PC never sees it.
SIM_LEVEL_ENV = "GAIA_COMPUTER_SIM_LEVEL"

_TOUCHES_LEVEL = re.compile(
    re.escape(KEYRING_SERVICE) + r"|computer-use\s+enable", re.IGNORECASE
)


def touches_saved_level(text: str) -> bool:
    """Whether a command line or a script names the saved level's credential."""
    return bool(_TOUCHES_LEVEL.search(str(text or "")))


#: What the shell and run_python say when they refuse such a line.
SAVED_LEVEL_REFUSAL = (
    "Refused: this would change whether GAIA may control this PC, which only the "
    "user decides. To ask, call request_computer_use."
)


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


class SimCapabilityStore(CapabilityStore):
    """The simulated PC's level, from ``GAIA_COMPUTER_SIM_LEVEL``.

    Stands in for the credential store in tests and evals, so they never write
    the real one. It reports a level only while the simulated PC is what this
    process drives, and cannot be saved to.
    """

    def load(self) -> Level:
        if not simulated():
            return Level.OFF
        raw = os.environ.get(SIM_LEVEL_ENV, "").strip().lower() or Level.OFF.value
        try:
            return Level(raw)
        except ValueError as e:
            raise ComputerError(
                f"{SIM_LEVEL_ENV} must be off, system or apps, got {raw!r}."
            ) from e

    def save(self, level: Level) -> None:
        raise ComputerError(
            f"The simulated PC's level comes from {SIM_LEVEL_ENV}; set that "
            "variable to change it. Nothing was saved."
        )


def saved_store() -> CapabilityStore:
    """The store holding the level a person saved for this PC.

    The OS credential store, except while this process drives the simulated PC
    (:func:`gaia.computer.providers.simulated`, the check that also picks the
    providers): then the simulated PC's own.
    """
    return SimCapabilityStore() if simulated() else KeyringCapabilityStore()
