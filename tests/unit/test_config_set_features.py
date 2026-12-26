# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Output of `gaia config set harness_mode|harness_parts`.

These commands only save to the config file. The printed notice says a
restart is needed for the change to reach a running agent (#11673).
"""

from types import SimpleNamespace

from gaia.cli import handle_config_command


def _run(key, value, config_file):
    handle_config_command(
        SimpleNamespace(
            config=str(config_file),
            config_action="set",
            key=key,
            value=value,
        )
    )


def test_harness_mode_set_prints_restart_notice(tmp_path, capsys):
    config_file = tmp_path / "config.json"
    _run("harness_mode", "light", config_file)
    out = capsys.readouterr().out
    assert "✅ Set harness_mode = light" in out
    assert f"   Saved to {config_file}" in out
    assert "Restart GAIA for this change to take effect." in out


def test_harness_parts_set_prints_restart_notice(tmp_path, capsys):
    config_file = tmp_path / "config.json"
    _run("harness_parts", '{"memory": true}', config_file)
    out = capsys.readouterr().out
    assert "✅ Set harness_parts = {'memory': True}" in out
    assert f"   Saved to {config_file}" in out
    assert "Restart GAIA for this change to take effect." in out
