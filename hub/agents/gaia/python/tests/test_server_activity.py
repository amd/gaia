# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``GET /v1/gaia/activity`` counts a run from the moment its request is accepted.

Another app reads the count before it restarts the sidecar. A run whose agent
is still being built is not in the run table yet, and counting only the table
would let that restart cut the run off.
"""

from __future__ import annotations

import pytest

pytest.importorskip("gaiapy")

from gaiapy import server  # noqa: E402


def test_a_run_still_being_set_up_counts_as_active():
    registry = server._RunRegistry()
    assert registry.active() == 0
    registry.setup_started()
    assert (
        registry.active() == 1
    ), "its agent is being built: a restart would cut it off"
    registry.setup_ended()
    assert registry.active() == 0


def test_activity_route_reports_the_registry_count(monkeypatch):
    import asyncio

    registry = server._RunRegistry()
    registry.setup_started()
    monkeypatch.setattr(server, "_registry", registry)
    assert asyncio.run(server.activity()) == {"active_runs": 1}
