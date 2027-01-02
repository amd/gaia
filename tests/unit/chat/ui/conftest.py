# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
import logging
import time
from unittest.mock import AsyncMock, patch

import pytest

import gaia.logger
from gaia.ui import _chat_helpers as helpers
from gaia.ui.database import ChatDatabase
from gaia.ui.run_manager import RunManager


@pytest.fixture
def register_in_process_agent(monkeypatch):
    """Give route tests an agent that supports both JSON and streamed replies.

    Call after TestClient has entered its lifespan and populated the registry.
    These tests supply a cached agent or intercept the call before creation.
    """
    from gaia.agents.registry import AgentRegistration
    from gaia.ui._chat_helpers import get_agent_registry

    def register(agent_id):
        registration = AgentRegistration(
            id=agent_id,
            name="In-process test agent",
            description="",
            source="installed",
            conversation_starters=[],
            factory=lambda **kw: pytest.fail("unexpected agent construction"),
            agent_dir=None,
            models=[],
        )
        monkeypatch.setitem(get_agent_registry()._agents, agent_id, registration)

    return register


@pytest.fixture
def settled_document():
    """The row of an added document once it is no longer being read."""

    def settled(client, response, timeout_s=60.0):
        assert response.status_code == 200, response.text
        doc_id = response.json()["id"]
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            rows = client.get("/api/documents").json()["documents"]
            row = next(d for d in rows if d["id"] == doc_id)
            if row["indexing_status"] not in ("pending", "indexing"):
                return row
            time.sleep(0.05)
        raise AssertionError(f"still being read: {row}")

    return settled


@pytest.fixture(autouse=True)
def _isolate_gaia_logging(monkeypatch):
    """Undo a ``configure()`` made by a test that runs ``server_main()``.

    ``configure()`` is process-wide and idempotent, so its console handler stays
    bound to the first caller's capsys stream, which pytest closes after that test.
    """
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    monkeypatch.setattr(gaia.logger, "log_manager", gaia.logger.log_manager)
    yield
    for handler in root.handlers:
        if handler not in saved_handlers:
            handler.close()
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)


@pytest.fixture(autouse=True)
def _no_interface_cache(monkeypatch):
    """Tests change the fake interfaces mid-test; only the cache test keeps it."""
    from gaia.ui.devices import nics

    monkeypatch.setattr(nics, "SNAPSHOT_SECONDS", 0.0)
    monkeypatch.setattr(nics, "_cached", None)


@pytest.fixture
def chat_runtime():
    """An in-memory chat database wired to a run manager of its own."""
    db = ChatDatabase(":memory:")
    manager = RunManager()
    helpers._agent_cache.clear()
    with (
        patch("gaia.ui.run_manager.run_manager", manager),
        patch.object(helpers, "_agent_registry", None),
        patch.object(helpers, "_maybe_load_expected_model"),
        patch.object(helpers, "_maybe_update_session_title", AsyncMock()),
    ):
        yield db
    helpers._agent_cache.clear()
    db.close()
