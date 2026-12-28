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
that reaches the credential or ``computer-use enable``, however it is quoted
or split (:func:`touches_saved_level`).

What is not: any program running as this user can write its own credential
store. Code the user lets run (``run_python`` or the shell under Full access, or
anything outside GAIA) could write it under another spelling. Locking computer
use off with ``GAIA_COMPUTER_USE=off`` holds whatever is saved.
"""

from __future__ import annotations

import os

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

# -- the shell guard -----------------------------------------------------------
#
# A tripwire against the model's own direct attempts, not a sandbox: code run as
# the user can write the user's credential store however the line is spelled.
# gaiacpp's shellComputerUseLevelRefusal is the same check, word for word; both
# run tests/fixtures/computer_use_level_guard_cases.json.

#: Marks a process an agent started; the CLI and the terminal app refuse under it.
AGENT_SHELL_ENV = "GAIA_AGENT_SHELL"

_COMMAND_NAMES = ("computer-use", "computer_use")
_ENABLE = "enable"
_ENABLE_START = "en"
_CLI_MODULE = "computer_use_cli"
_MAIN_MODULE = "gaia.cli"
_PROGRAM = "gaia"
_PROGRAM_EXE = "gaia.exe"
_SUBJECT = "computer"
_SETTER = "set_level"
_CODE_NAMES = ("keyringcapabilitystore", "personapproval")
_SLASH_COMMAND = "/computer-use"

#: What a shell drops, or a caller can use to split a word.
_DROPPED_PAIRS = ("\\\r\n", "\\\n", "^\r\n", "^\n", "`\r\n", "`\n", "$'", '$"')
_DROPPED_CHARS = "'\"\\^`"
_SPACES = " \t\n\v\f\r"
#: Marks of a word put together when the line runs.
_BUILT = "$%({"
_BEFORE_SLASH = " =:"
_PATH_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789._/-"
_ASCII_LOWER = {c: c + 32 for c in range(ord("A"), ord("Z") + 1)}


def _plain(text: str) -> str:
    """*text* as a shell would read its words: lower case, unquoted, one space apart."""
    plain = text.translate(_ASCII_LOWER)
    for pair in _DROPPED_PAIRS:
        plain = plain.replace(pair, "")
    out = []
    for ch in plain:
        if ch in _DROPPED_CHARS:
            continue
        if ch in _SPACES:
            if out and out[-1] != " ":
                out.append(" ")
            continue
        out.append(ch)
    return "".join(out).strip(" ")


def _built(word: str) -> bool:
    return any(ch in _BUILT for ch in word)


def _names_command(word: str) -> bool:
    return any(name in word for name in _COMMAND_NAMES)


def _slash_command(plain: str) -> bool:
    at = plain.find(_SLASH_COMMAND)
    while at != -1:
        end = at + len(_SLASH_COMMAND)
        before = at == 0 or plain[at - 1] in _BEFORE_SLASH
        after = end == len(plain) or plain[end] not in _PATH_CHARS
        if before and after:
            return True
        at = plain.find(_SLASH_COMMAND, at + 1)
    return False


def touches_saved_level(text: object) -> bool:
    """Whether a command line, a script or typed input reaches the saved level."""
    plain = _plain(text) if isinstance(text, str) else ""
    if not plain:
        return False
    command = _names_command(plain)
    if KEYRING_SERVICE in plain or AGENT_SHELL_ENV.lower() in plain:
        return True
    if command and (_ENABLE in plain or _MAIN_MODULE in plain):
        return True
    if _CLI_MODULE in plain or any(name in plain for name in _CODE_NAMES):
        return True
    if _SETTER in plain and (_PROGRAM in plain or _SUBJECT in plain):
        return True
    if _slash_command(plain):
        return True
    words = plain.split(" ")
    for at, word in enumerate(words):
        after = words[at + 1] if at + 1 < len(words) else ""
        then = words[at + 2] if at + 2 < len(words) else ""
        # A subcommand that is, or could become, "enable".
        if _PROGRAM in plain and _names_command(word):
            if after.startswith(_ENABLE_START) or _built(after):
                return True
        # gaia <built word> <enable, or another built word>
        if word.endswith((_PROGRAM, _PROGRAM_EXE)) and _built(after):
            if then.startswith(_ENABLE_START) or _built(then):
                return True
    return False


#: What a shell tool says when it refuses such a line.
SAVED_LEVEL_REFUSAL = (
    "Refused: this would change whether GAIA may control this PC, which only the "
    "user decides. No approval changes that, and nothing ran."
)
#: What it tells the model to do next.
SAVED_LEVEL_HINT = (
    "Tell the user that only they can turn computer use on: in GAIA's Settings "
    "under Computer use, or `/computer-use` in the terminal app. Don't reach it "
    "another way."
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
