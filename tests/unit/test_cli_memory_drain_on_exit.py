# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The native process owns turn shutdown and memory extraction."""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from gaia import cli, harness_cli


@pytest.mark.parametrize("query", [None, "hi"])
@pytest.mark.parametrize("status", [0, 1, 130])
def test_chat_waits_for_native_shutdown(monkeypatch, tmp_path, query, status):
    process = MagicMock()
    process.wait.return_value = status
    launch = MagicMock(return_value=process)
    monkeypatch.setenv("GAIA_HARNESS_RAM_GB", "64")
    monkeypatch.setenv("GAIA_HOST_KEYCHAIN_SECRET_FILE", str(tmp_path / "secret"))
    monkeypatch.setattr(harness_cli, "resolve_gaiacpp", lambda: tmp_path / "gaiacpp")
    monkeypatch.setattr(harness_cli, "subprocess", SimpleNamespace(Popen=launch))
    monkeypatch.setitem(sys.modules, "gaiapy.agent", None)
    assert cli.run_cli("chat", query=query, no_lemonade_check=True) == status
    launch.assert_called_once()
    argv = launch.call_args.args[0]
    assert argv[0] == str(tmp_path / "gaiacpp")
    if query is None:
        assert "-p" not in argv
    else:
        assert "-p" in argv and argv[-2:] == ["--", query]
    assert "GAIA_HOST_KEYCHAIN_SECRET_FILE" not in launch.call_args.kwargs["env"]
    process.wait.assert_called_once_with()
