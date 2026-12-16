# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The tool host's fence: gaiacpp's workspace mode, sandboxed by the Python rules."""

from __future__ import annotations

import io
import json
import subprocess
import sys

import pytest

from gaia.agents.base import workspace_sandbox
from gaia.toolhost import ToolHost, fence_host
from gaia.toolhost.server import serve

live = pytest.mark.skipif(
    not sys.platform.startswith("linux")
    or workspace_sandbox.unavailable_reason() is not None,
    reason="needs bubblewrap that can start a sandbox on this PC",
)


def _exchange(*requests):
    """The replies to *requests*, after the initialize gaiacpp sends first."""
    host = ToolHost(builtin="fence")
    sent = [("initialize", {})] + list(requests)
    reader = io.StringIO(
        "".join(
            json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": p}) + "\n"
            for i, (m, p) in enumerate(sent)
        )
    )
    writer = io.StringIO()
    serve(host, reader, writer)
    return [json.loads(line) for line in writer.getvalue().splitlines()][1:]


class _Guard:
    """Stands in for WorkspaceGuard: settles with what the test planted."""

    planted: list = []
    left: list = []

    def __init__(self, roots):
        self.roots = tuple(roots)
        self.unverified = []

    def settle(self):
        self.unverified = list(self.left)
        return list(self.planted), "/home/me/.gaia/set-aside/1"


@pytest.fixture
def fenced(monkeypatch):
    monkeypatch.setattr(workspace_sandbox, "_unavailable", lambda: None)
    monkeypatch.setattr(workspace_sandbox, "WorkspaceGuard", _Guard)
    monkeypatch.setattr(workspace_sandbox, "usable_roots", tuple)
    seen = {}

    def _argv(command, cwd, roots, withheld=(), scratch=None, guard=None):
        seen.update(command=command, cwd=cwd, roots=list(roots), guard=guard)
        seen.update(withheld=list(withheld), scratch=scratch)
        return ["bwrap", "--", "/bin/sh", "-c", command]

    monkeypatch.setattr(workspace_sandbox, "command_argv", _argv)
    _Guard.planted, _Guard.left = [], []
    return seen


def test_the_status_says_why_commands_ask(monkeypatch):
    monkeypatch.setattr(
        workspace_sandbox, "_unavailable", lambda: ("blocked", "bwrap is blocked")
    )
    (reply,) = _exchange(("gaia/fence/status", {}))
    assert reply["result"] == {"commands_ask": "blocked", "reason": "bwrap is blocked"}


def test_with_a_sandbox_the_status_is_null(fenced):
    (reply,) = _exchange(("gaia/fence/status", {}))
    assert reply["result"] == {"commands_ask": None, "reason": None}


def test_no_folder_is_fenced_without_a_sandbox(monkeypatch, tmp_path):
    monkeypatch.setattr(workspace_sandbox, "_unavailable", lambda: ("blocked", "no"))
    (reply,) = _exchange(
        ("gaia/fence/folder", {"cwd": str(tmp_path), "roots": [str(tmp_path)]})
    )
    assert reply["result"] == {"folder": None}


def test_begin_gives_the_sandboxed_argv_and_a_made_up_token_settles_nothing(
    fenced, tmp_path
):
    begun, settled = _exchange(
        (
            "gaia/fence/begin",
            {
                "command": "make",
                "cwd": str(tmp_path),
                "roots": [str(tmp_path)],
                "withheld": [str(tmp_path / "taken-back")],
            },
        ),
        ("gaia/fence/settle", {"token": "made-up"}),
    )
    assert begun["result"]["argv"] == ["bwrap", "--", "/bin/sh", "-c", "make"]
    assert begun["result"]["token"]
    assert fenced["withheld"] == [str(tmp_path / "taken-back")]
    assert isinstance(fenced["guard"], _Guard), "the argv mounts what the guard found"
    assert "no fenced run" in settled["error"]["message"]


def test_settle_reports_what_was_set_aside_and_what_could_not_be_checked(
    fenced, tmp_path
):
    _Guard.planted = [str(tmp_path / ".envrc")]
    _Guard.left = [str(tmp_path / ".git" / "hooks")]
    host = fence_host.FenceHost()
    begun = host.begin(
        {"command": "make", "cwd": str(tmp_path), "roots": [str(tmp_path)]}
    )
    settled = host.settle({"token": begun["token"]})
    assert settled == {
        "set_aside": [str(tmp_path / ".envrc")],
        "set_aside_to": "/home/me/.gaia/set-aside/1",
        "unverified": [str(tmp_path / ".git" / "hooks")],
    }
    with pytest.raises(ValueError, match="no fenced run"):
        host.settle({"token": begun["token"]})


def test_a_command_that_cannot_be_fenced_gets_an_error_not_an_argv(
    fenced, monkeypatch, tmp_path
):
    def _refuse(*_args, **_kwargs):
        raise workspace_sandbox.FenceUnavailable("the folder is too large to guard")

    monkeypatch.setattr(workspace_sandbox, "command_argv", _refuse)
    (reply,) = _exchange(
        (
            "gaia/fence/begin",
            {"command": "make", "cwd": str(tmp_path), "roots": [str(tmp_path)]},
        )
    )
    assert reply["result"] == {"error": "the folder is too large to guard"}


@pytest.mark.parametrize(
    "params",
    [
        {"cwd": "/w", "roots": ["/w"]},
        {"command": "", "cwd": "/w", "roots": ["/w"]},
        {"command": "ls", "cwd": "/w", "roots": "/w"},
        {"command": "ls", "cwd": "/w", "roots": ["/w"], "withheld": [1]},
    ],
)
def test_a_malformed_request_is_refused(fenced, params):
    (reply,) = _exchange(("gaia/fence/begin", params))
    assert "error" in reply, reply


def test_runs_never_settled_are_dropped_oldest_first(fenced, tmp_path):
    host = fence_host.FenceHost()
    request = {"command": "ls", "cwd": str(tmp_path), "roots": [str(tmp_path)]}
    first = host.begin(request)["token"]
    for _ in range(fence_host._MAX_OPEN):
        host.begin(request)
    assert len(host._open) == fence_host._MAX_OPEN
    with pytest.raises(ValueError):
        host.settle({"token": first})


def test_the_host_serves_no_tools():
    (reply,) = _exchange(("tools/list", {}))
    assert reply["result"]["tools"] == []


@live
def test_a_real_fenced_command_writes_the_folder_only_and_leaves_no_hook(tmp_path):
    """The argv runs in bubblewrap: the folder is writable, home is not, and a
    planted file that runs code on its own is moved out once the run settles."""
    root = tmp_path / "proj"
    root.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    host = fence_host.FenceHost()
    command = f"echo ok > made.txt; echo bad > {outside}/escaped.txt; echo x > .envrc"
    begun = host.begin({"command": command, "cwd": str(root), "roots": [str(root)]})
    assert "argv" in begun, begun
    subprocess.run(begun["argv"], cwd=root, check=False, timeout=60)
    settled = host.settle({"token": begun["token"]})
    assert (root / "made.txt").read_text().strip() == "ok"
    assert not (outside / "escaped.txt").exists()
    assert not (root / ".envrc").exists()
    assert [p for p in settled["set_aside"] if p.endswith(".envrc")]
    assert settled["unverified"] == []
