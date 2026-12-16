# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Whether a chat's text may still be saved to disk while its turn starts.

Loading a model can take a minute. A chat deleted, edited or made private in
that time has no turn the daemon knows of yet, so the turn checks here instead.
"""

from collections import Counter

from gaia.daemon.client import forget_saved_chat

_forgotten: Counter = Counter()


def forget(session_id: str) -> int:
    """Delete what is saved of a chat, also for a turn about to begin.

    Raises:
        DaemonError, OSError: See :func:`gaia.daemon.client.forget_saved_chat`.
    """
    _forgotten[session_id] += 1
    return forget_saved_chat(session_id)


class Savable:
    """Asks whether the chat read when this was made is still the one to save."""

    def __init__(self, db, session_id: str):
        self._db = db
        self._session_id = session_id
        self._seen = _forgotten[session_id]

    def __call__(self) -> bool:
        session = self._db.get_session(self._session_id)
        return (
            session is not None
            and not session.get("private", 0)
            and _forgotten[self._session_id] == self._seen
        )
