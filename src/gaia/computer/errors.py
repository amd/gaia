# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Errors for computer use.

Each message says what failed and what to do next, because the reader is
usually the model deciding its next step.
"""

from __future__ import annotations


class ComputerError(Exception):
    """Base for every computer-use failure."""


class CapabilityOff(ComputerError):
    """Computer use is switched off, or switched to a lower level than needed."""

    #: How a level is asked for where the host offers a tool for it.
    ASK = "call request_computer_use with what you need it for, and they will be asked."

    def __init__(self, needed: str, current: str, how: str = "") -> None:
        self.needed, self.current = needed, current
        super().__init__(
            f"Computer use is {'off' if current == 'off' else f'limited to {current!r}'}; "
            f"this needs the {needed!r} level. Only the user can turn it on: "
            f"{how or self.ASK}"
        )


#: How an app is asked for. Every refusal a grant would lift ends with it.
ASK_FOR_APP = "To ask the user, call request_app_access with the app and a reason."

#: Shown with the volume setting, so "mute" is not done by losing the level.
MUTE_NOT_VOLUME = "To silence the sound, set setting:mute to on; that keeps this level."

#: How a refusal no grant would lift ends.
NOT_FOR_ASKING = "Asking the user will not change that; tell them it was not done."


class AppNotGranted(ComputerError):
    """The app this call touches is not granted, or never can be.

    *askable* says a grant would lift the refusal; a bare refusal always is.
    """

    def __init__(self, app: str, reason: str = "", askable: bool = False) -> None:
        self.app = app
        self.askable = askable or not reason
        super().__init__(
            f"The app {app!r} is not available to control"
            + (
                f": {reason}."
                if reason
                else ". The user has not granted it this session."
            )
            + " "
            + (ASK_FOR_APP if self.askable else NOT_FOR_ASKING)
        )


class NotFound(ComputerError):
    """No resource at that address."""

    def __init__(self, address: str, hint: str = "") -> None:
        super().__init__(
            f"No resource at {address!r}. Addresses come from pc_find; do not guess them."
            + (f" {hint}" if hint else "")
        )


class NotSupported(ComputerError):
    """The resource exists but cannot do what was asked."""


class NotConfirmed(ComputerError):
    """A change was sent but reading it back did not show the new value."""

    def __init__(self, address: str, name: str, wanted, got) -> None:
        self.wanted, self.got = wanted, got
        super().__init__(
            f"Changing {name!r} on {address!r} was not confirmed: asked for {wanted!r}, "
            f"it reads {got!r}. Do not report this as done."
        )


class ApprovalNeeded(ComputerError):
    """The call needs a person's approval and none was given for it."""

    def __init__(self, what: str, risk: str) -> None:
        self.risk = risk
        super().__init__(
            f"{what} needs the user's approval ({risk}) and has not been approved. "
            "Nothing was changed."
        )


class Refused(ComputerError):
    """GAIA will not do this for anyone."""


class UserInterrupted(Refused):
    """Desktop input returned to the user. Retire previously issued controls."""


class Cancelled(ComputerError):
    """The user stopped the task."""

    def __init__(self) -> None:
        super().__init__("Stopped by the user.")
