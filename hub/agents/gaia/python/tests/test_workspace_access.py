# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Workspace access on both transports: ``--workspace`` and the ``workspace``
verb over stdio, and ``/sessions/{id}/workspace`` over HTTP (contract 2.35)."""

import json
import os
import uuid

import pytest
from gaia_reference import stdio
from test_server_query import _body, built  # noqa: F401 - fixture

from gaia.agents.base import workspace_sandbox
from gaia.ui.sse_handler import SSEOutputHandler

# ── stdio ──────────────────────────────────────────────────────────────────


def test_the_launch_flag_starts_in_workspace_mode():
    args = stdio.build_parser().parse_args(["--workspace"])
    assert args.workspace_access is True
    assert stdio.build_parser().parse_args([]).workspace_access is False


def test_the_verb_turns_it_on_and_off_on_the_running_turn(tmp_path):
    state = stdio.PermissionState(edit_roots=(str(tmp_path),))
    handler = SSEOutputHandler()
    state.attach(handler)
    on = {stdio.CONTROL_KEY: stdio.CONTROL_WORKSPACE, "enabled": True}
    stdio.apply_control(on, state)
    assert handler.workspace_access is True
    # The TUI's workspace is the folder the session was opened in.
    assert handler.edit_roots == (str(tmp_path),)
    assert handler.full_access is False
    stdio.apply_control({**on, "enabled": False}, state)
    assert handler.workspace_access is False


def test_roots_passed_with_it_replace_the_workspace(tmp_path):
    state = stdio.PermissionState(edit_roots=("/elsewhere",))
    state.set_workspace_access(True, (str(tmp_path),))
    handler = SSEOutputHandler()
    state.attach(handler)
    assert handler.workspace_access is True
    assert handler.edit_roots == (str(tmp_path),)


def test_the_agent_names_the_modes_it_offers():
    assert stdio.PERMISSION_MODES == (
        "ask",
        "accept_edits",
        "workspace",
        "full_access",
    )
    wire = os.path.join(
        os.path.dirname(__file__), *[".."] * 5, "tests", "fixtures", "stdio"
    )
    with open(os.path.join(wire, "gaia_stdio_wire.json"), encoding="utf-8") as f:
        status = json.load(f)["events"]["status"]["stdio_extension"]
    assert {"permission_modes", "commands_ask"} <= set(status)


# ── HTTP ───────────────────────────────────────────────────────────────────


def _session(client):
    session_id = f"s-{uuid.uuid4()}"
    assert (
        client.post("/v1/gaia/query", json=_body(session_id=session_id)).status_code
        == 200
    )
    return session_id


def test_the_route_covers_the_chats_folders_and_leaves_the_shell_gated(
    built, tmp_path  # noqa: F811
):
    client, agents = built
    session_id = _session(client)

    r = client.post(
        f"/v1/gaia/sessions/{session_id}/workspace",
        json={"enabled": True, "folders": [str(tmp_path)]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["folders"] == [os.path.realpath(tmp_path)]
    assert body["commands_ask"] == workspace_sandbox.unavailable_code()

    client.post("/v1/gaia/query", json=_body(session_id=session_id))
    console = agents[0].console
    assert console.workspace_access is True
    assert console.edit_roots == (os.path.realpath(tmp_path),)
    assert console.full_access is False
    assert console.auto_approve_gated_tools is False

    r = client.post(
        f"/v1/gaia/sessions/{session_id}/workspace", json={"enabled": False}
    )
    assert r.status_code == 200, r.text
    client.post("/v1/gaia/query", json=_body(session_id=session_id))
    assert agents[0].console.workspace_access is False


@pytest.mark.parametrize(
    "folders, reason",
    [
        ([], "folders is empty"),
        (["relative/dir"], "not an absolute path"),
        ([os.path.expanduser("~")], "home folder or a drive root"),
    ],
)
def test_turning_it_on_needs_real_narrow_folders(built, folders, reason):  # noqa: F811
    client, _ = built
    session_id = _session(client)
    r = client.post(
        f"/v1/gaia/sessions/{session_id}/workspace",
        json={"enabled": True, "folders": folders},
    )
    assert r.status_code == 422
    assert reason in r.text


def test_an_unknown_session_is_a_404(built, tmp_path):  # noqa: F811
    client, _ = built
    r = client.post(
        "/v1/gaia/sessions/no-such-session/workspace",
        json={"enabled": True, "folders": [str(tmp_path)]},
    )
    assert r.status_code == 404


# ── /query's workspace_folders ─────────────────────────────────────────────


def test_the_first_query_carries_it_so_its_first_tool_is_covered(
    built, tmp_path  # noqa: F811
):
    """A client with no session yet (the TUI over the daemon) sends the folders
    on /query: the turn's handler has them before its first gated tool."""
    client, agents = built
    session_id = f"s-{uuid.uuid4()}"
    r = client.post(
        "/v1/gaia/query",
        json=_body(session_id=session_id, workspace_folders=[str(tmp_path)]),
    )
    assert r.status_code == 200, r.text
    console = agents[0].console
    assert console.workspace_access is True
    assert console.edit_roots == (os.path.realpath(tmp_path),)
    assert console.full_access is False

    # Omitted: the session keeps it.
    client.post("/v1/gaia/query", json=_body(session_id=session_id))
    assert agents[0].console.workspace_access is True

    # Empty: off.
    client.post(
        "/v1/gaia/query", json=_body(session_id=session_id, workspace_folders=[])
    )
    assert agents[0].console.workspace_access is False


@pytest.mark.parametrize(
    "folders, status, reason",
    [
        (["relative/dir"], 422, "absolute paths"),
        ([os.path.expanduser("~")], 422, "home folder or a drive root"),
    ],
)
def test_the_query_field_refuses_what_the_route_refuses(
    built, folders, status, reason  # noqa: F811
):
    client, agents = built
    r = client.post(
        "/v1/gaia/query",
        json=_body(session_id=f"s-{uuid.uuid4()}", workspace_folders=folders),
    )
    assert r.status_code == status
    assert reason in r.text


def test_the_query_field_needs_a_session(built, tmp_path):  # noqa: F811
    client, _ = built
    r = client.post("/v1/gaia/query", json=_body(workspace_folders=[str(tmp_path)]))
    assert r.status_code == 422
    assert "needs session_id" in r.text
