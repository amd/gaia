# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A messaging bridge runs the GAIA agent the user chose, and reads its results."""

from pathlib import Path

import pytest

import gaia.messaging.bridge as bridge
from gaia.daemon.sidecars import fetch, native_launch
from gaia.daemon.sidecars.errors import IntegrityError
from gaia.messaging.bridge import AgentChannel, AgentChannelError, tool_failed
from gaia.print_mode import PrintModeError

GAIACPP = Path("/opt/gaia/gaiacpp")


@pytest.fixture
def gaiacpp_chosen(monkeypatch):
    monkeypatch.setattr(fetch, "pinned_flagship", lambda: None)
    monkeypatch.setattr(fetch, "chosen_flagship", lambda: fetch.NATIVE_FLAGSHIP)
    monkeypatch.setattr(fetch, "verified_native_flagship", lambda: GAIACPP)
    monkeypatch.setattr(native_launch, "settings_flags", lambda binary: ([], ()))
    monkeypatch.setattr(native_launch, "external_key_env", lambda: {})
    monkeypatch.setattr(
        native_launch, "toolhost_env", lambda: {"GAIA_TOOLHOST_PYTHON": "/py"}
    )


@pytest.fixture
def started(monkeypatch):
    """Every child the channel starts, and whether the model server was started first."""
    seen = []
    servers = []

    class _Proc:
        stdin = stdout = None

    def popen(argv, **kwargs):
        seen.append((argv, kwargs["env"], len(servers)))
        return _Proc()

    monkeypatch.setattr(bridge.subprocess, "Popen", popen)
    monkeypatch.setattr(
        "gaia.print_mode._start_server",
        lambda model, url, preload=True: servers.append(preload),
    )
    return seen


def _channel(**kwargs):
    return AgentChannel(on_event=lambda event, turn: None, **kwargs)


def test_gaiacpp_is_started_when_it_is_the_chosen_agent(gaiacpp_chosen, started):
    _channel(model="m1", env={"PATH": "/x"})._default_spawn()

    argv, env, servers_before = started[0]
    assert argv == [str(GAIACPP), "--stdio", "--model", "m1"]
    assert env == {
        "PATH": "/x",
        "GAIA_TOOLHOST_PYTHON": "/py",
        "GAIA_AGENT_SURFACE": "messaging",
    }
    assert servers_before == 1, "gaiacpp does not start the model server itself"


def test_the_folder_shared_files_land_in_is_open_to_gaiacpp(
    gaiacpp_chosen, started, tmp_path
):
    inbox = tmp_path / "slack" / "inbox"
    _channel(inbox=inbox)._default_spawn()
    assert started[0][0] == [str(GAIACPP), "--stdio", "--allow-dir", str(inbox)]
    assert inbox.is_dir(), "gaiacpp refuses to start on a folder that does not exist"


def test_the_settings_the_daemon_passes_reach_the_bridges_gaiacpp(
    gaiacpp_chosen, started, monkeypatch
):
    monkeypatch.setattr(
        native_launch, "settings_flags", lambda binary: (["--no-web"], ("memory",))
    )
    monkeypatch.setattr(
        native_launch, "external_key_env", lambda: {"LEMONADE_API_KEY": "k"}
    )
    _channel()._default_spawn()
    argv, env, _ = started[0]
    assert argv == [str(GAIACPP), "--stdio", "--no-web"]
    assert env["LEMONADE_API_KEY"] == "k"


def test_a_restarted_channel_follows_a_changed_choice(
    gaiacpp_chosen, started, monkeypatch
):
    channel = _channel()
    channel._default_spawn()
    monkeypatch.setattr(fetch, "chosen_flagship", lambda: fetch.PYTHON_FLAGSHIP)
    monkeypatch.setattr(fetch, "hub_installed_binary", lambda name: Path("/hub/agent"))
    channel._default_spawn()
    assert started[0][0] == [str(GAIACPP), "--stdio"]
    assert started[1][0] == [str(Path("/hub/agent"))]
    assert "GAIA_TOOLHOST_PYTHON" not in started[1][1]
    assert started[1][2] == 1, "the Python agent starts the server itself"


def test_the_program_a_terminal_moved_the_agent_onto_wins(gaiacpp_chosen, monkeypatch):
    monkeypatch.setattr(fetch, "pinned_flagship", lambda: fetch.PYTHON_FLAGSHIP)
    monkeypatch.setattr(fetch, "hub_installed_binary", lambda name: Path("/hub/agent"))
    assert bridge.resolve_agent_argv() == [str(Path("/hub/agent"))]


def test_a_command_of_the_users_own_is_run_as_given(gaiacpp_chosen, started):
    _channel(argv=["my-agent", "--x"], model="m1")._default_spawn()
    argv, env, servers_before = started[0]
    assert argv == ["my-agent", "--x", "--model", "m1"]
    assert servers_before == 0


def test_a_missing_gaiacpp_is_an_error_not_the_python_agent(
    gaiacpp_chosen, started, monkeypatch
):
    monkeypatch.setattr(fetch, "verified_native_flagship", lambda: None)
    with pytest.raises(AgentChannelError) as excinfo:
        _channel()._default_spawn()
    message = str(excinfo.value)
    assert "gaiacpp" in message and "Settings" in message
    assert "gaia init" not in message, "the fix is in the app, not a command"
    assert started == []


def test_a_tampered_gaiacpp_is_refused(gaiacpp_chosen, started, monkeypatch):
    def tampered():
        raise IntegrityError("does not match")

    monkeypatch.setattr(fetch, "verified_native_flagship", tampered)
    with pytest.raises(AgentChannelError, match="does not match"):
        _channel()._default_spawn()
    assert started == []


def test_a_model_server_that_is_down_does_not_keep_the_bridge_from_starting(
    gaiacpp_chosen, started, monkeypatch
):
    """It may come up later, and until then the agent answers with the reason."""

    def down(model, url, preload=True):
        raise PrintModeError("not answering", kind="model_unreachable")

    monkeypatch.setattr("gaia.print_mode._start_server", down)
    logged = []
    monkeypatch.setattr(bridge.log, "error", lambda *args: logged.append(args))
    _channel()._default_spawn()
    assert len(started) == 1
    assert "not answering" in str(logged[0][-1])


@pytest.mark.parametrize(
    "data, failed",
    [
        ({"error": "old_string was not found"}, True),
        ({"error": "denied", "status": "denied"}, True),
        ({"success": False}, True),
        ({"status": "error"}, True),
        ({"success": True, "path": "a.md"}, False),
        ({"success": True, "error": "", "path": "a.md"}, False),
        ({"path": "a.md", "bytes_written": 3}, False),
        ("text", False),
        (None, False),
    ],
)
def test_a_failure_is_recognised_in_either_agents_shape(data, failed):
    assert tool_failed(data) is failed


@pytest.mark.parametrize("tool", ["file_write", "file_edit"])
def test_gaiacpps_file_tools_name_the_file_they_write(tool):
    assert bridge.written_file_path(tool, {"path": "notes.md"}) == "notes.md"
