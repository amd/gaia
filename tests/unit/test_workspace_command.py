# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise the native agent's single-command workspace guard with real bubblewrap."""

import socket
import sys
from pathlib import Path

import pytest

from gaia import workspace_command as guard


@pytest.fixture
def project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    root = home / "project"
    root.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GAIA_HOME", str(home / ".gaia"))
    monkeypatch.setenv("EXAMPLE_API_KEY", "test-value")
    return {
        "cwd": str(root),
        "roots": [str(root)],
        "withheld": [],
        "timeout_ms": 3000,
    }


@pytest.mark.parametrize(
    "cmd",
    ["git push", "curl https://example.invalid", "npm install", "pip install wheel"],
)
def test_online_commands_still_ask_before_launch(project, cmd):
    assert guard._run(dict(project, command=cmd), None) == {"ask": True}


def test_moved_workspace_cannot_redirect_a_grant(project, tmp_path):
    root = Path(project["cwd"])
    root.rename(root.with_name("moved"))
    try:
        root.symlink_to(tmp_path, target_is_directory=True)
    except OSError as e:
        pytest.skip(f"Creating a symlink is not permitted: {e}")
    assert guard._run(dict(project, command="mkdir test"), None) == {"ask": True}


@pytest.fixture
def live(project, monkeypatch):
    if sys.platform != "linux":
        pytest.skip("bubblewrap requires Linux")
    monkeypatch.setattr(guard.fence, "BWRAP", "/usr/bin/bwrap")
    reason = guard.fence.unavailable_reason()
    if reason:
        pytest.skip(reason)
    return project


def test_live_limits_writes_masks_secrets_and_settles_hidden_files(live):
    root = Path(live["cwd"])
    private = root / "detached"
    private.mkdir()
    (private / "note").write_text("private")
    live["withheld"] = [str(private)]
    command = (
        'test -z "$EXAMPLE_API_KEY" && test "$GAIA_AGENT_CHILD" = 1 && '
        "test ! -e detached/note && test ! -e /run/dbus/system_bus_socket && "
        'test "$(cat /proc/self/net/route | wc -l)" = 1 && '
        "(touch ../outside || echo protected) && echo ok > output && echo no > .envrc"
    )
    local, peer = socket.socketpair()
    with local, peer:
        result = guard._run(dict(live, command=command), local)
    assert result["exit_code"] == 0, result
    assert (root / "output").read_text().strip() == "ok"
    assert not (root / ".envrc").exists()
    assert result["set_aside"]
    assert not (root.parent / "outside").exists()


@pytest.mark.parametrize("stop", ["cancelled", "timed_out"])
def test_live_cancel_and_timeout_reap_the_process_and_settle(live, stop):
    if stop == "timed_out":
        live["timeout_ms"] = 300
    local, peer = socket.socketpair()
    with local, peer:
        if stop == "cancelled":
            import threading

            timer = threading.Timer(0.3, peer.shutdown, args=(socket.SHUT_WR,))
            timer.start()
        result = guard._run(dict(live, command="touch .envrc && sleep 15"), local)
        if stop == "cancelled":
            timer.join()
    assert result[stop] and result.get("exit_code") != 0
    assert not (Path(live["cwd"]) / ".envrc").exists()


def test_live_command_output_is_bounded(live):
    local, peer = socket.socketpair()
    with local, peer:
        result = guard._run(dict(live, command="head -c 70000 /dev/zero"), local)
    assert result["output_truncated"] and len(result["stdout"]) == guard._LIMIT
