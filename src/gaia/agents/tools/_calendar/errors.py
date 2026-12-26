# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Calendar errors shared by every provider backend."""

from __future__ import annotations

from typing import Iterable, Tuple

import httpx


class CalendarError(RuntimeError):
    """A calendar request failed in a way the caller should surface verbatim.

    ``connect`` names the connectors that signing in fixes, and ``reconnect``
    those of them that are connected already. ``setup`` marks a call stopped
    by how accounts are set up right now, before it reached the calendar.
    """

    def __init__(
        self,
        *args,
        connect: Iterable[str] = (),
        reconnect: Iterable[str] = (),
        setup: bool = False,
    ):
        super().__init__(*args)
        self.connect: Tuple[str, ...] = tuple(connect)
        self.reconnect: Tuple[str, ...] = tuple(reconnect)
        self.setup = setup


class CalendarAuthError(CalendarError):
    """The calendar rejected our credentials; triggers one backend re-resolve."""


class CalendarEventGone(CalendarError):
    """The event was deleted (410, or Google's ``cancelled`` status)."""


class CalendarEventNotFound(CalendarError):
    """404: the event is gone or the id is wrong, and the provider can't say which."""


class CalendarOutcomeUnknown(CalendarError):
    """A write may have reached the calendar without a conclusive reply."""


def request_failure(provider, method, where, cause):
    """Only a write sent without an answer needs checking before a retry."""
    reason = str(cause) if isinstance(cause, int) else type(cause).__name__
    message = f"{provider} request failed ({reason}) on {where}."
    if method != "GET" and not isinstance(
        cause, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
    ):
        return CalendarOutcomeUnknown(
            f"{message} Check the calendar before retrying. The change may have gone through."
        )
    return CalendarError(message)


class CalendarWriteUnreadable(CalendarError):
    """A write returned 2xx and its reply couldn't be read. The write did happen."""


__all__ = [
    "CalendarAuthError",
    "CalendarError",
    "CalendarEventGone",
    "CalendarEventNotFound",
    "CalendarOutcomeUnknown",
    "CalendarWriteUnreadable",
    "request_failure",
]
