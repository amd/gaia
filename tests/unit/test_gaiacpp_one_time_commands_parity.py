# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Which commands get no "always", on the Python agent and on gaiacpp."""

import json
from pathlib import Path

import pytest

from gaia.agents.tools.shell_tools import (
    TIER_CONFIRM,
    TIER_CONFIRM_ONCE,
    TIER_REFUSE,
    ShellToolsMixin,
)

_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "one_time_commands.json"
_LISTS = json.loads(_FIXTURE.read_text(encoding="utf-8"))


def _tier(command):
    argv = command.split()
    verdict = ShellToolsMixin._validate_command(
        argv[0], argv, command, granted_binaries=frozenset({"gh", "git"})
    )
    return verdict["tier"] if verdict else None


@pytest.mark.parametrize("command", _LISTS["once"])
def test_a_call_outside_the_policy_is_never_a_standing_grant(command):
    assert _tier(command) in (TIER_CONFIRM_ONCE, TIER_REFUSE)


@pytest.mark.parametrize("command", _LISTS["covered"])
def test_a_call_inside_the_policy_may_be_granted(command):
    assert _tier(command) in (None, TIER_CONFIRM)


@pytest.mark.parametrize("command", _LISTS["only_gaiapy_asks_once"])
def test_gaiacpp_keeps_always_where_this_agent_asks_once(command):
    assert _tier(command) in (TIER_CONFIRM_ONCE, TIER_REFUSE)
