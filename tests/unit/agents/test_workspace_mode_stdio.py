# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Workspace permission mode over the gaiapy stdio transport."""

import pytest

from gaia.ui.sse_handler import SSEOutputHandler

stdio = pytest.importorskip("gaia_reference.stdio")


def test_the_launch_flag_starts_in_workspace_mode():
    assert stdio.build_parser().parse_args(["--workspace"]).workspace_access is True
    assert stdio.build_parser().parse_args([]).workspace_access is False


def test_the_verb_turns_workspace_mode_on_and_off(tmp_path):
    state = stdio.PermissionState(edit_roots=(str(tmp_path),))
    handler = SSEOutputHandler()
    state.attach(handler)
    on = {stdio.CONTROL_KEY: stdio.CONTROL_WORKSPACE, "enabled": True}

    stdio.apply_control(on, state)
    assert handler.workspace_access is True
    assert handler.edit_roots == (str(tmp_path),)
    assert handler.full_access is False

    stdio.apply_control({**on, "enabled": False}, state)
    assert handler.workspace_access is False


def test_roots_given_with_it_replace_the_workspace(tmp_path):
    state = stdio.PermissionState(edit_roots=("/elsewhere",))
    state.set_workspace_access(True, (str(tmp_path),))
    handler = SSEOutputHandler()
    state.attach(handler)
    assert handler.workspace_access is True
    assert handler.edit_roots == (str(tmp_path),)


def test_workspace_is_one_of_the_offered_modes():
    assert "workspace" in stdio.PERMISSION_MODES
