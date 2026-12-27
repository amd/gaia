# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Delete from Memory the turns a resent question's new answer replaced.

The chat keeps the replaced messages until this has run (see
:meth:`ChatDatabase.replaced_for_good`), so a Memory that is busy or broken now
is tried again by the next sweep instead of leaving the old answer searchable.
"""

from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

from .database import ChatDatabase

logger = logging.getLogger(__name__)


def _stored_time(stamp: str) -> datetime:
    """A message's stored time; the database's own default is naive UTC."""
    dt = datetime.fromisoformat(stamp)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def memory_turns(
    messages: List[Dict[str, Any]],
) -> List[Tuple[str, List[str], datetime]]:
    """*messages* as ``MemoryStore.delete_turns`` matches them."""
    from gaia.agents.base.memory import MemoryMixin

    # A question with no saved answer has no turn end to match against.
    return [
        (
            m["role"],
            [MemoryMixin._mask_credentials(m["content"] or ""), m["content"] or ""],
            _stored_time(m["turn_ended_at"]),
        )
        for m in messages
        if m["turn_ended_at"]
    ]


def forget_replaced_turns(db: ChatDatabase) -> None:
    """Delete every replaced message for good, from Memory first."""
    by_chat = defaultdict(list)
    for message in db.replaced_for_good():
        by_chat[message["session_id"]].append(message)
    if not by_chat:
        return
    from .routers.memory import _get_store

    for session_id, messages in by_chat.items():
        try:
            turns = memory_turns(messages)
            if turns:
                _get_store().delete_turns(session_id, turns)
        except (sqlite3.Error, OSError) as exc:
            logger.error(
                "Could not delete the replaced answers of chat %s from Memory; "
                "trying again at the next sweep: %s",
                session_id[:8],
                exc,
            )
            continue
        db.forget_replaced([m["message_id"] for m in messages])
