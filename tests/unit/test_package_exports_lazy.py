# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The daemon imports gaia packages that only need small helpers; the agent
framework (chat SDK, Lemonade client) must load only when someone asks for it."""

import subprocess
import sys

import pytest

HEAVY = ("gaia.agents.base.agent", "gaia.chat.sdk", "gaia.llm.lemonade_client")


@pytest.mark.parametrize(
    "module",
    ["gaia", "gaia.database", "gaia.agents.base", "gaia.daemon.scheduler.clock"],
)
def test_importing_leaves_the_agent_framework_unloaded(module):
    code = f"import sys, {module}; print([m for m in {HEAVY!r} if m in sys.modules])"
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip().splitlines()[-1] == "[]"


def test_package_exports_still_resolve():
    import gaia
    import gaia.agents.base
    import gaia.database
    from gaia.agents.base.agent import Agent
    from gaia.agents.base.goal_store import GoalStore
    from gaia.agents.base.mcp_agent import MCPAgent
    from gaia.database.agent import DatabaseAgent

    assert gaia.Agent is Agent and gaia.agents.base.Agent is Agent
    assert gaia.MCPAgent is MCPAgent and gaia.agents.base.GoalStore is GoalStore
    assert gaia.DatabaseAgent is DatabaseAgent
    assert gaia.database.DatabaseAgent is DatabaseAgent
    for name in ("tool", "DatabaseMixin", "FileWatcher", "FileChangeHandler"):
        assert getattr(gaia, name) is not None
    with pytest.raises(AttributeError):
        gaia.not_an_export  # pylint: disable=pointless-statement
