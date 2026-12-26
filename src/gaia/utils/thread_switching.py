# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Keep a server answering while CPU-bound Python runs on another thread.

At the interpreter's default 5 ms thread switch, a request thread waits up to
5 ms each time it takes the GIL back after disk or SQLite I/O, so a request
that does a few hundred of those takes seconds while indexing runs.
"""

from __future__ import annotations

import sys
import threading
from contextlib import contextmanager
from typing import Iterator, Optional

INDEXING_SWITCH_INTERVAL_S = 0.0005

_lock = threading.Lock()
_running = 0
_saved: Optional[float] = None


@contextmanager
def fast_thread_switching() -> Iterator[None]:
    """Switch threads every ``INDEXING_SWITCH_INTERVAL_S`` while any index runs.

    The interval is process-wide. The one in force when the first index
    started is put back when the last one ends, overwriting any change made
    to it while an index ran.
    """
    global _running, _saved  # pylint: disable=global-statement
    with _lock:
        if _running == 0:
            _saved = sys.getswitchinterval()
            sys.setswitchinterval(min(_saved, INDEXING_SWITCH_INTERVAL_S))
        _running += 1
    try:
        yield
    finally:
        with _lock:
            _running -= 1
            if _running == 0:
                sys.setswitchinterval(_saved)
                _saved = None
