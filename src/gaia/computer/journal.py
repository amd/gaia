# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A record of every change computer use made, so any of them can be undone.

The journal is generic: it stores the address, the property and the value that
was there before, and knows nothing about what the property means.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, List, Optional

from gaia.logger import get_logger

logger = get_logger(__name__)


@dataclass
class Entry:
    """One thing that happened: a ``set``, an ``act``, or an ``undo``."""

    verb: str
    address: str
    name: str
    old: Any = None
    new: Any = None
    confirmed: bool = True
    #: False when setting ``old`` back would not restore the previous state.
    restorable: bool = True
    undone: bool = False
    #: True once the user has been told this entry cannot be undone.
    dismissed: bool = False
    at: float = 0.0
    #: Position in the journal, set when recorded.
    seq: int = 0
    # Only used by this live session to avoid restoring a different device.
    target_identity: str = ""

    @property
    def open(self) -> bool:
        """Still a candidate for undo."""
        return (
            self.verb in ("set", "act")
            and self.confirmed
            and not self.undone
            and not self.dismissed
        )

    @property
    def undoable(self) -> bool:
        return self.verb == "set" and self.restorable


class Journal:
    """Changes in the order they were made. Thread-safe."""

    def __init__(self, log_path: Optional[Path] = None) -> None:
        self._entries: List[Entry] = []
        self._lock = threading.Lock()
        self._log_path = log_path

    def record(self, entry: Entry) -> int:
        """Append *entry* and write it to the action log; return its position."""
        entry.at = entry.at or time.time()
        with self._lock:
            self._entries.append(entry)
            position = entry.seq = len(self._entries)
            self._write(entry)
        return position

    def mark(self) -> int:
        """The current position, to undo back to later."""
        with self._lock:
            return len(self._entries)

    def open_entries(self, since: int = 0) -> List[Entry]:
        """Entries after *since* that have not been undone, newest first."""
        with self._lock:
            return [e for e in reversed(self._entries[since:]) if e.open]

    def pending(self, since: int = 0) -> List[Entry]:
        """Changes after *since* that can still be put back, newest first."""
        return [e for e in self.open_entries(since) if e.undoable]

    def entries(self) -> List[Entry]:
        with self._lock:
            return list(self._entries)

    def _write(self, entry: Entry) -> None:
        if self._log_path is None:
            return
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as f:
                record = asdict(entry)
                del record["target_identity"]
                f.write(json.dumps(record, default=str) + "\n")
        except OSError as e:
            # The action log is the user's record of what GAIA did; losing it
            # silently would hide exactly the thing it exists to show.
            raise OSError(
                f"Could not write the computer-use action log at {self._log_path}: "
                f"{e}. Check that the folder is writable."
            ) from e
