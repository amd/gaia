# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A short-lived snapshot of this PC's network interfaces.

Peer screening runs on every accepted connection and every request, on the
backend's event loop; listing adapters is slow on hosts with many virtual
ones. A second or two of reuse keeps a DHCP or Wi-Fi change effective at once
for people, while a burst of requests shares one listing.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

#: How long a snapshot is reused, in seconds.
SNAPSHOT_SECONDS = 1.5

Snapshot = Tuple[Dict[str, List[Any]], Dict[str, Any]]

_cached: Optional[Tuple[float, Snapshot]] = None


def interfaces() -> Snapshot:
    """``(net_if_addrs, net_if_stats)``, reused for :data:`SNAPSHOT_SECONDS`."""
    global _cached
    now = time.monotonic()
    if _cached is not None and now - _cached[0] < SNAPSHOT_SECONDS:
        return _cached[1]
    import psutil

    snapshot = (psutil.net_if_addrs(), psutil.net_if_stats())
    _cached = (now, snapshot)
    return snapshot
