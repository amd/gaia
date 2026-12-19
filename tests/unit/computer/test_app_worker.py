# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Test the same app dispatch path used by the interactive C++ host."""

import pytest

from gaia.computer.app_worker import AppSession
from gaia.computer.engine import Computer
from gaia.computer.errors import ComputerError
from gaia.computer.gate import Gate, PersonApproval
from gaia.computer.model import Level
from gaia.computer.providers.sim import sim_providers


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    gate = Gate()
    approval = PersonApproval("test prompt")
    gate.set_level(Level.APPS, approval, keep=False)
    session = AppSession(Computer(sim_providers(), gate=gate))

    def run(operation, target="app:settings", **kwargs):
        try:
            return session.dispatch(
                dict(operation=operation, app=target, **kwargs), approval
            )
        finally:
            assert not gate.granted()

    yield run
    session.pc.close()


def test_discover_launch_interact_and_read_back(app):
    result = app("find", query="settings")
    assert result["results"][0]["address"] == "app:settings"
    assert app("launch")["confirmed"]
    row = app("controls", query="night light")["results"][0]
    assert row["properties"]["value"] == "off"
    assert app("toggle", control=row["address"])["confirmed"]
    assert (
        app("controls", query="night light")["results"][0]["properties"]["value"]
        == "on"
    )


def test_wrong_app_and_unlisted_controls_refused(app):
    with pytest.raises(ComputerError):
        app("launch")
    app("find")
    app("launch")
    control = "control:settings/night_light"
    with pytest.raises(ComputerError):
        app("toggle", control=control)
    control = app("controls")["results"][0]["address"]
    with pytest.raises(ComputerError):
        app("toggle", target="app:notepad", control=control)
    with pytest.raises(ComputerError):
        app("type", control=control, value="text")
    assert (
        app("controls", query="night light")["results"][0]["properties"]["value"]
        == "off"
    )


@pytest.mark.parametrize(
    "target", ["app:../settings", "window:1", "", "setting:volume", "app:settings\n"]
)
def test_malformed_app_target(app, target):
    with pytest.raises(ComputerError):
        app("launch", target)


def test_admin_lock_during_chat(app, monkeypatch):
    app("find")
    app("launch")
    row = app("controls")["results"][0]
    monkeypatch.setenv("GAIA_COMPUTER_USE", "off")
    with pytest.raises(ComputerError):
        app("toggle", control=row["address"])


def test_single_hop_open_and_scoped_lookup(app):
    assert app("open", query="Settings")["confirmed"]
    page = app("controls", target="Settings", query="night light")
    assert page["app"] == "app:settings"
    ref = page["results"][0]["address"]
    assert "Night Light" in ref
    with pytest.raises(ComputerError):
        app("toggle", control=ref.replace("Night Light", "Something Else"))
    assert app("toggle", control=ref)["confirmed"]


@pytest.mark.parametrize("name", ["", "note", "PowerPoint", "Settings\nNotepad"])
def test_no_fuzzy_launch(app, name):
    with pytest.raises(ComputerError):
        app("open", query=name)
    assert not app("find", query="notepad")["results"][0]["properties"]["running"]


def test_reference_is_private_to_the_worker(monkeypatch):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")

    def start():
        gate = Gate()
        proof = PersonApproval("test prompt")
        gate.set_level(Level.APPS, proof, keep=False)
        session = AppSession(Computer(sim_providers(), gate=gate))
        session.dispatch({"operation": "open", "query": "Settings"}, proof)
        row = session.dispatch({"operation": "controls", "app": "Settings"}, proof)[
            "results"
        ][0]
        return session, proof, row["address"]

    first, _, stale = start()
    first.pc.close()
    second, approval, current = start()
    assert stale != current
    with pytest.raises(ComputerError):
        second.dispatch(
            {"operation": "toggle", "app": "app:settings", "control": stale}, approval
        )
    assert not second.pc.gate.granted()
    second.pc.close()


def test_successful_toggle_invalidates_every_old_alias(app):
    app("open", query="Settings")
    first = app("controls", query="night light")["results"][0]["address"]
    alias = app("controls", query="night light")["results"][0]["address"]
    assert app("toggle", control=first)["now"] == "on"
    for ref in (first, alias):
        with pytest.raises(ComputerError):
            app("toggle", control=ref)
    assert (
        app("controls", query="night light")["results"][0]["properties"]["value"]
        == "on"
    )


def test_user_change_prevents_stale_toggle(monkeypatch):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    gate = Gate()
    proof = PersonApproval("test prompt")
    gate.set_level(Level.APPS, proof, keep=False)
    providers = sim_providers()
    session = AppSession(Computer(providers, gate=gate))
    session.dispatch({"operation": "open", "query": "Settings"}, proof)
    row = session.dispatch(
        {"operation": "controls", "app": "Settings", "query": "night light"}, proof
    )["results"][0]
    providers[0].state["settings"]["night_light"] = "on"
    with pytest.raises(ComputerError, match="switch changed"):
        session.dispatch(
            {"operation": "toggle", "app": "app:settings", "control": row["address"]},
            proof,
        )
    assert providers[0].state["settings"]["night_light"] == "on"
    session.pc.close()


def test_view_only_controls_offer_no_mutations(app, monkeypatch):
    from gaia.computer import gate

    app("open", query="Settings")
    monkeypatch.setattr(gate, "tier_of", lambda _: gate.TIER_VIEW)
    page = app("controls", query="night light")
    assert "View only" in page["access"]
    row = page["results"][0]
    assert row["actions"] == []
    with pytest.raises(ComputerError, match="available action"):
        app("toggle", control=row["address"])


def test_managed_browser_discovery_is_scoped_to_this_session(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    session = AppSession(Computer(sim_providers(), gate=Gate()))
    session.site = SimpleNamespace(hwnd=None, owns=lambda hwnd, pid: pid == 7)
    session.controls = SimpleNamespace(win=SimpleNamespace(pid=lambda hwnd: 7))
    request = {"operation": "find", "query": "Managed Chrome"}
    proof = PersonApproval("test prompt")
    try:
        result = session.dispatch(request, proof)
        assert result["results"][0]["actions"] == ["open"]
        assert not result["results"][0]["running"]
        assert not session.apps
        session.site.hwnd = 42
        assert session.dispatch(request, proof)["results"][0]["actions"] == ["controls"]
        assert not session.dispatch(dict(request, offset=1), proof)["results"]
    finally:
        session.pc.close()
