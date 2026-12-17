# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
import logging

import pytest

import gaia.logger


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
