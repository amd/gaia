# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The interface snapshot is shared briefly, then looked up afresh."""

from __future__ import annotations

import psutil

from gaia.ui.devices import nics


def test_snapshot_is_reused_then_refreshed_after_expiry(monkeypatch):
    now = {"t": 100.0}
    calls = []
    monkeypatch.setattr(nics.time, "monotonic", lambda: now["t"])
    monkeypatch.setattr(nics, "SNAPSHOT_SECONDS", 1.5)
    monkeypatch.setattr(
        psutil, "net_if_addrs", lambda: calls.append("addrs") or {"en0": []}
    )
    monkeypatch.setattr(psutil, "net_if_stats", lambda: {})

    first = nics.interfaces()
    now["t"] += 1.0
    assert nics.interfaces() is first
    assert calls == ["addrs"]

    now["t"] += 1.0  # 2 s since the listing
    assert nics.interfaces() is not first
    assert calls == ["addrs", "addrs"]
