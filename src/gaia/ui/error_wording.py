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

    An exception that carries a ``user_message`` says that. A transport failure,
    or a wrapper quoting one's repr, says what happened to the request. Any other exception whose text reads like
    a repr is logged in full and described by its kind only.
    """
    user_message = getattr(exc, "user_message", None)
    if isinstance(user_message, str) and user_message.strip():
        return user_message.strip()

    said = _transport_wording(exc)
    if said:
        return said
    text = str(exc).strip()
    if text and not looks_like_raw_exception(text):
        return text
    # A wrapper that quotes a transport failure's repr says what happened to the request.
    for cause in _causes(exc):
        said = _transport_wording(cause)
        if said:
            return said
    logger.warning("chat error shown without its text: %r", exc)
    return "an unexpected error; the details are in GAIA's log"


def connection_dropped(exc: BaseException) -> bool:
    """True when *exc* or its cause is a connection that was made and then closed."""
    return _was_dropped(exc)


def _transport_wording(exc: BaseException) -> str | None:
    try:
        import requests  # pylint: disable=import-outside-toplevel
    except ImportError:  # pragma: no cover - requests is a core dependency
        return None
    # Neutral about which process was called: the emit names it, and says what to do.
    if isinstance(exc, requests.exceptions.Timeout):
        return "the request timed out"
    if isinstance(exc, requests.exceptions.ConnectionError):
        if _was_dropped(exc):
            return "the connection was closed before an answer came"
        return "the connection was refused"
    if isinstance(exc, requests.exceptions.RequestException):
        return "the request failed"
    return None


def _causes(exc: BaseException):
    seen = {id(exc)}
    cur = exc.__cause__ or exc.__context__
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        cur = cur.__cause__ or cur.__context__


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
