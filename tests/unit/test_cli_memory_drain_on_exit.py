# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The native process owns turn shutdown and memory extraction."""

import sys
from unittest.mock import MagicMock

import pytest

from gaia import cli, harness_cli


@pytest.mark.allow_network
@pytest.mark.parametrize("query", [None, "hi"])
@pytest.mark.parametrize("status", [0, 1, 130])
def test_chat_waits_for_native_shutdown(monkeypatch, tmp_path, query, status):
    process = MagicMock()
    process.wait.return_value = status
    monkeypatch.setattr(harness_cli, "resolve_gaiacpp", lambda: tmp_path / "gaiacpp")
    monkeypatch.setattr(harness_cli.subprocess, "Popen", lambda argv: process)
    monkeypatch.setitem(sys.modules, "gaiapy.agent", None)
    assert cli.run_cli("chat", query=query, no_lemonade_check=True) == status
    process.wait.assert_called_once_with()
