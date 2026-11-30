# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""`gaia eval` hints name commands and flags that exist."""

import sys

import pytest

from gaia import cli


def _run_main(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["gaia", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return 0 if exc.code is None else exc.code
    return 0


@pytest.mark.parametrize("command", ["code", "sessions"])
def test_missing_tui_names_the_shipped_tui_binary(
    command, monkeypatch, capsys, tmp_path
):
    control = tmp_path / "control.json"
    monkeypatch.setattr(
        sys, "argv", ["gaia", "eval", command, "--control", str(control)]
    )
    with pytest.raises(FileNotFoundError) as excinfo:
        cli.main()
    message = str(excinfo.value)
    assert "gaia-cli run gaia --control-port 8817" in message
    assert "gaia-drive" not in message


def test_eval_agent_has_no_device_flag(monkeypatch, capsys):
    assert _run_main(monkeypatch, "eval", "agent", "--device", "gpu") == 2
    assert "unrecognized arguments: --device" in capsys.readouterr().err
