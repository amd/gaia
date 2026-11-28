# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Tell gaiacpp which chats were deleted, so it forgets what was said in them.

gaiacpp keeps what a chat said in its own file, ``conversations-cpp.db``, so it
can find a turn again once it drops out of the model's view. The Agent UI owns
the chats, and may delete one while gaiacpp is not running. So a deleted chat's
id is appended to ``conversations-cpp.deleted`` beside that file, and gaiacpp
applies the list before it reads or writes anything (``ConversationStore`` in
``cpp/src/conversation_store.cpp``).
"""

import os
from pathlib import Path

STORE_NAME = "conversations-cpp.db"
PENDING_NAME = "conversations-cpp.deleted"


def _home() -> Path:
    from gaia.config import gaia_home

    return gaia_home()


#: The line that stands for every chat.
EVERYTHING = "*"


def forget_everything() -> bool:
    """Queue every kept turn for removal; False when gaiacpp keeps none."""
    return _queue(EVERYTHING)


def forget_session(session_id: str) -> bool:
    """Queue *session_id*'s turns for removal; False when gaiacpp keeps none.

    Raises ``OSError`` when the list cannot be written: the caller must not
    report the chat as deleted while its turns can still be searched.
    """
    if not session_id or session_id == EVERYTHING:
        raise ValueError(f"Not a session id: {session_id!r}")
    return _queue(session_id)


def _queue(session_id: str) -> bool:
    home = _home()
    if not (home / STORE_NAME).is_file():
        return False
    if any(c in session_id for c in "\r\n"):
        raise ValueError(f"Not a session id: {session_id!r}")
    # Appended in one write, so a list gaiacpp is taking aside never holds half an id.
    fd = os.open(home / PENDING_NAME, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, (session_id + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    return True
