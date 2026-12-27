# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The sidecar is spawned by the Mac app with the app's stripped PATH, so its
entry point repairs the PATH before it serves anything."""

import sys
import types

import pytest
from gaiapy import entry


def _stop_after_path_repair(monkeypatch):
    """Make main() return as soon as the transport is chosen."""
    monkeypatch.setattr(
        entry, "selects_print", lambda argv: (_ for _ in ()).throw(SystemExit(0))
    )


def test_the_path_is_repaired_before_a_transport_is_chosen(monkeypatch):
    order = []
    monkeypatch.setattr(
        "gaia.login_path.apply_login_path", lambda: order.append("path")
    )
    monkeypatch.setattr(
        entry,
        "selects_http",
        lambda argv: order.append("dispatch") or (_ for _ in ()).throw(SystemExit(0)),
    )
    with pytest.raises(SystemExit):
        entry.main([])
    assert order == ["path", "dispatch"]


@pytest.mark.parametrize("args", [[], ["--serve"], ["--host", "127.0.0.1"]])
def test_an_older_core_without_the_repair_warns_on_stderr_and_still_runs(
    monkeypatch, capsys, args
):
    monkeypatch.setitem(
        sys.modules, "gaia.login_path", types.ModuleType("gaia.login_path")
    )
    monkeypatch.setitem(sys.modules, "gaia.tls", types.ModuleType("gaia.tls"))
    _stop_after_path_repair(monkeypatch)
    with pytest.raises(SystemExit):
        entry.main(args)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cannot read your login PATH" in captured.err
    assert "system certificate store" in captured.err
    if args:
        assert "Update GAIA" in captured.err and "pip" not in captured.err
    else:
        assert "pip install --upgrade amd-gaia" in captured.err
