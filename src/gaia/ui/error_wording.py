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
            return "it did not answer in time"
        if isinstance(exc, requests.exceptions.ConnectionError):
            return "the connection was closed before it answered"
        if isinstance(exc, requests.exceptions.RequestException):
            return "the request to it failed"

    text = str(exc).strip()
    if text and not looks_like_raw_exception(text):
        return text
    logger.warning("chat error shown as its kind only: %r", exc)
    return f"an unexpected error ({type(exc).__name__}); the details are in GAIA's log"
