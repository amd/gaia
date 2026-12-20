# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""An "always allow" covering several commands: later turns load it, revoke ends it now."""

import pytest

from gaia.ui import permissions
from gaia.ui.sse_handler import SSEOutputHandler

MULTI = ("run_shell_command", {"command": "git status && ls -la"})
MULTI_KEY = "run_shell_command:git status + run_shell_command:ls"
GIT_ONLY = ("run_shell_command", {"command": "git status"})
LS_ONLY = ("run_shell_command", {"command": "ls"})


@pytest.fixture(autouse=True)
def _fresh_registry():
    permissions.reset_all()
    yield
    permissions.reset_all()


def _granted_in_turn(perms, call):
    """The user answers "always" to *call* mid-turn, as the confirm route does."""
    handler = SSEOutputHandler()
    perms.attach(handler)
    handler.grant_call_for_session(*call)
    perms.grant(*call)
    return handler


def test_the_grant_is_listed_under_its_combined_key():
    perms = permissions.SessionPermissions()
    perms.grant(*MULTI)
    assert [g["key"] for g in perms.grants()] == [MULTI_KEY]
    assert perms.grants()[0]["label"] == "git status, ls"


def test_a_later_turn_still_honours_a_multi_command_grant():
    perms = permissions.SessionPermissions()
    perms.grant(*MULTI)
    later = SSEOutputHandler()
    perms.attach(later)
    assert later.call_is_granted(*MULTI)
    assert later.call_is_granted(*GIT_ONLY)
    assert later.call_is_granted(*LS_ONLY)


def test_revoke_ends_the_grant_inside_the_running_turn():
    perms = permissions.SessionPermissions()
    handler = _granted_in_turn(perms, MULTI)
    assert handler.call_is_granted(*MULTI)

    assert perms.revoke(MULTI_KEY) == 1
    assert not handler.call_is_granted(*MULTI)
    assert not handler.call_is_granted(*GIT_ONLY)
    assert not handler.call_is_granted(*LS_ONLY)
    assert MULTI_KEY not in handler.session_grant_scopes()


def test_revoke_all_ends_a_multi_command_grant_inside_the_turn():
    perms = permissions.SessionPermissions()
    handler = _granted_in_turn(perms, MULTI)
    assert perms.revoke() == 1
    assert handler.session_grants() == set()


def test_revoke_keeps_a_command_another_grant_still_covers():
    perms = permissions.SessionPermissions()
    handler = _granted_in_turn(perms, MULTI)
    handler.grant_call_for_session(*GIT_ONLY)
    perms.grant(*GIT_ONLY)

    perms.revoke(MULTI_KEY)
    assert handler.call_is_granted(*GIT_ONLY)
    assert not handler.call_is_granted(*LS_ONLY)
    assert not handler.call_is_granted(*MULTI)


def test_revoking_the_single_grant_keeps_the_multi_command_one():
    perms = permissions.SessionPermissions()
    handler = _granted_in_turn(perms, MULTI)
    perms.grant(*GIT_ONLY)
    perms.revoke("run_shell_command:git status")
    assert handler.call_is_granted(*MULTI)
    assert handler.call_is_granted(*GIT_ONLY)


def test_a_revoked_grant_does_not_come_back_next_turn():
    perms = permissions.SessionPermissions()
    _granted_in_turn(perms, MULTI)
    perms.revoke(MULTI_KEY)
    later = SSEOutputHandler()
    perms.attach(later)
    assert not later.call_is_granted(*MULTI)
    assert later.session_grants() == set()


def test_revoking_a_family_key_alone_is_not_a_grant_key():
    # Only listed keys revoke; a family name is not one and changes nothing.
    perms = permissions.SessionPermissions()
    handler = _granted_in_turn(perms, MULTI)
    assert perms.revoke("run_shell_command:ls") == 0
    assert handler.call_is_granted(*MULTI)
