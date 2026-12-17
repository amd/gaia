# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Plain words for an exception that is about to be shown in a chat bubble.

An ``agent_error`` event's ``content`` is what the user reads. A transport
exception's text is a Python repr (``('Connection aborted.',
RemoteDisconnected(...))``), which reached a bubble in v0.28.1-rc8. Every emit
that quotes an exception goes through :func:`plain_error`;
``tests/unit/chat/ui/test_agent_error_wording.py`` holds the emit sites to it.
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

# A Python traceback, a ``SomeError(...)`` or ``SomeError: ...`` fragment, a
# tuple repr, or a class repr: text written for a developer, not a user.
_RAW_EXCEPTION = re.compile(
    r"Traceback \(most recent call last\)"
    r"|\b[A-Z][A-Za-z0-9_]*(?:Error|Exception|Disconnected|Timeout)\s*[(:]"
    r"|^\(.*\)$"
    r"|<class '"
)


def looks_like_raw_exception(text: str) -> bool:
    """True when *text* reads like an exception repr or a traceback."""
    return bool(_RAW_EXCEPTION.search(text.strip()))


def plain_error(exc: BaseException) -> str:
    """One plain sentence for *exc*, never its repr.

    An exception that carries a ``user_message`` says that. A transport failure
    says what happened to the request. Any other exception whose text reads like
    a repr is logged in full and described by its kind only.
    """
    user_message = getattr(exc, "user_message", None)
    if isinstance(user_message, str) and user_message.strip():
        return user_message.strip()

    try:
        import requests  # pylint: disable=import-outside-toplevel
    except ImportError:  # pragma: no cover - requests is a core dependency
        requests = None  # type: ignore[assignment]
    if requests is not None:
        if isinstance(exc, requests.exceptions.Timeout):
            return "the model server did not answer in time"
        if isinstance(exc, requests.exceptions.ConnectionError):
            if _was_dropped(exc):
                return (
                    "the model server closed the connection before it answered; "
                    "it may be busy or restarting"
                )
            return (
                "the model server could not be reached; check that it is running, "
                "then send the message again"
            )
        if isinstance(exc, requests.exceptions.RequestException):
            return "the request to the model server failed"

    text = str(exc).strip()
    if text and not looks_like_raw_exception(text):
        return text
    logger.warning("chat error shown without its text: %r", exc)
    return "an unexpected error; the details are in GAIA's log"


def _was_dropped(exc: BaseException) -> bool:
    """True when a connection was made and then closed, not refused or unresolved."""
    seen = set()
    stack = [exc]
    while stack:
        cur = stack.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        if (
            "RemoteDisconnected" in type(cur).__name__
            or "ConnectionReset" in type(cur).__name__
        ):
            return True
        # urllib3 wraps the cause as ("Connection aborted.", RemoteDisconnected(...)).
        for arg in cur.args:
            for item in arg if isinstance(arg, tuple) else (arg,):
                if isinstance(item, BaseException):
                    stack.append(item)
        for link in (cur.__cause__, cur.__context__):
            if link is not None:
                stack.append(link)
    return False
