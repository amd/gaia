# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``gaia discord ...`` as typed, and as the terminal app sends it."""

import json

import pytest

from gaia.messaging.discord import cli as discord_cli
from gaia.messaging.discord import state


@pytest.fixture
def bridge(monkeypatch):
    """Record what would touch Discord or a process; ``stops`` is stop()'s answer."""

    class Bridge:
        stops = True

    b = Bridge()
    b.calls = []

    def record(name, result=0):
        def fake(*_args, **kwargs):
            b.calls.append((name, kwargs))
            return result

        monkeypatch.setattr(discord_cli, name, fake)

    for name in ("start_detached", "run_foreground", "run_connect", "ensure_started"):
        record(name)
    record("reset_pairing", None)
    record("disconnect", None)
    monkeypatch.setattr(
        discord_cli, "stop", lambda **_: b.calls.append(("stop", {})) or b.stops
    )
    return b


def _gaia(*argv):
    from gaia.cli import main as gaia_main

    with pytest.raises(SystemExit) as exit_info:
        gaia_main(["discord", *argv])
    return exit_info.value.code


# The argv in tui/internal/ui/chat/discord_commands_test.go, so the two sides agree.
def test_starting_from_the_terminal_app_runs_a_background_bridge(bridge):
    assert _gaia("start", "--detach", "--model", "m") == 0
    [(name, kwargs)] = bridge.calls
    assert name == "start_detached"
    assert (kwargs["model"], kwargs["take_over"]) == ("m", False)


@pytest.mark.parametrize("extra,take_over", [([], False), (["--take-over"], True)])
def test_restart_stops_first_and_takes_over_only_when_asked(bridge, extra, take_over):
    assert _gaia("restart", "--model", "m", *extra) == 0
    assert [name for name, _ in bridge.calls] == ["stop", "start_detached"]
    assert bridge.calls[1][1]["take_over"] is take_over
    assert bridge.calls[1][1]["model"] == "m"


def test_a_new_pairing_stops_the_bridge_and_forgets_the_old_account(bridge):
    assert _gaia("pair") == 0
    assert [name for name, _ in bridge.calls] == [
        "stop",
        "reset_pairing",
        "start_detached",
    ]


@pytest.mark.parametrize("command", ["pair", "restart"])
def test_a_bridge_that_will_not_stop_keeps_its_pairing(bridge, capsys, command):
    bridge.stops = False
    assert _gaia(command) == 1
    assert [name for name, _ in bridge.calls] == ["stop"]
    assert "did not stop" in capsys.readouterr().out


def test_a_background_bridge_refuses_limits_it_would_drop(bridge, capsys):
    assert _gaia("start", "--detach", "--deny-gated-tools") == 2
    assert bridge.calls == []
    assert "--deny-gated-tools" in capsys.readouterr().err
    assert _gaia("start", "--deny-gated-tools") == 0
    assert bridge.calls[0][0] == "run_foreground"
    assert bridge.calls[0][1]["deny_gated_tools"] is True


def test_disconnect_says_so_only_when_it_worked(bridge, capsys, monkeypatch):
    assert _gaia("disconnect") == 0
    assert "Disconnected Discord" in capsys.readouterr().out

    def stuck():
        raise RuntimeError("the bridge would not stop")

    monkeypatch.setattr(discord_cli, "disconnect", stuck)
    assert _gaia("disconnect") == 1
    out = capsys.readouterr().out
    assert "would not stop" in out and "Disconnected" not in out


def test_status_json_is_what_the_apps_read(capsys, monkeypatch):
    monkeypatch.setattr(discord_cli, "detect_discord", lambda: True)
    assert _gaia("status", "--json") == 0
    status = json.loads(capsys.readouterr().out)
    assert status["connected"] is False and status["should_offer_setup"] is True


@pytest.mark.parametrize("argv", [["decline"], ["decline", "--never"]])
def test_declining_stops_the_offer(capsys, monkeypatch, argv):
    monkeypatch.setattr(discord_cli, "detect_discord", lambda: True)
    assert _gaia(*argv) == 0
    capsys.readouterr()
    _gaia("status", "--json")
    assert json.loads(capsys.readouterr().out)["should_offer_setup"] is False


def test_forgetting_always_allowed_answers_clears_them(capsys):
    state.remember_always("42", ["shell:git status"], "git status")
    assert _gaia("always-allowed") == 0
    assert json.loads(capsys.readouterr().out)
    assert _gaia("always-allowed", "--forget") == 0
    assert "Forgot 1" in capsys.readouterr().out
    assert state.always_labels() == []
