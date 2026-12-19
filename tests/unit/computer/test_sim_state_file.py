# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The simulated PC can start from a file and writes every change back to it."""

from __future__ import annotations

import json

import pytest

import gaia.computer.providers as providers
from gaia.computer.providers.sim import SimPC, sim_providers


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_every_change_reaches_the_state_file(tmp_path):
    path = tmp_path / "pc.json"
    pc, controls = sim_providers(state_file=str(path))
    assert _read(path)["settings"]["dark_mode"] == "off"
    pc.set("setting:dark_mode", "value", "on")
    assert _read(path)["settings"]["dark_mode"] == "on"
    pc.act("app:settings", "launch", {})
    assert _read(path)["apps"]["settings"]["running"] is True
    controls.act("control:settings/night_light", "toggle", {})
    assert _read(path)["settings"]["night_light"] == "on"
    saved = pc.capture("layout")
    pc.set("window:2", "state", "minimized")
    pc.restore("layout", saved)
    assert _read(path)["windows"]["2"]["state"] == "normal"


def test_a_second_pc_starts_where_the_first_stopped(tmp_path):
    path = tmp_path / "pc.json"
    first, _ = sim_providers(state_file=str(path))
    first.set("setting:volume", "value", "40")
    first.act("app:slack", "quit", {})
    second, _ = sim_providers(state_file=str(path))
    assert second.get("setting:volume", "value") == 40
    assert [r.address for r in second.find("window", "")] == [
        "window:1",
        "window:3",
        "window:4",
        "window:5",
    ]


def test_a_partial_file_is_laid_over_a_fresh_pc(tmp_path):
    path = tmp_path / "pc.json"
    path.write_text(json.dumps({"settings": {"wallpaper": "x.jpg"}}), encoding="utf-8")
    pc, _ = sim_providers(state_file=str(path))
    assert pc.get("setting:wallpaper", "value") == "x.jpg"
    assert len(pc.find("window", "")) == 5


@pytest.mark.parametrize("text", ["{not json", "[1, 2]"])
def test_a_broken_state_file_is_an_error(tmp_path, text):
    path = tmp_path / "pc.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="state file"):
        sim_providers(state_file=str(path))


def test_the_state_file_comes_from_the_environment_on_the_sim_only(
    tmp_path, monkeypatch
):
    path = tmp_path / "pc.json"
    monkeypatch.setenv(providers.SIM_STATE_ENV, str(path))
    monkeypatch.setenv(providers.BACKEND_ENV, "sim")
    pc = providers.platform_providers()[0]
    assert isinstance(pc, SimPC) and path.exists()
    path.unlink()
    monkeypatch.setattr(providers.sys, "platform", "linux")
    monkeypatch.delenv(providers.BACKEND_ENV)
    assert providers.platform_providers() == []
    assert not path.exists()


def test_without_a_state_file_nothing_is_written(tmp_path):
    pc, _ = sim_providers()
    pc.set("setting:dark_mode", "value", "on")
    assert list(tmp_path.iterdir()) == []
