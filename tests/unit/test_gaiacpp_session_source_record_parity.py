# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""gaiacpp keeps as much of a session's tool results as the Python agent does.

Both agents use the record to tell text the session read from text the user
gave before ``remember`` saves it. ``GaiaAgent::onToolResult`` in
``cpp/agents/gaiacpp/gaia_agent.cpp`` carries its own copy of the two limits in
``gaia.agents.base.memory``; this test keeps them equal.
"""

import re
from pathlib import Path

from gaia.agents.base import memory

_SOURCE = (
    Path(__file__).resolve().parents[2]
    / "cpp"
    / "agents"
    / "gaiacpp"
    / "gaia_agent.cpp"
)


def _cpp_limits():
    text = _SOURCE.read_text(encoding="utf-8")
    body = re.search(r"void GaiaAgent::onToolResult\(.*?\n\}\n", text, re.S)
    assert body, f"GaiaAgent::onToolResult not found in {_SOURCE}"
    found = re.search(
        r"constexpr std::size_t kCalls = (\d+), kChars = (\d+);", body.group(0)
    )
    assert found, "kCalls and kChars not found in GaiaAgent::onToolResult"
    return int(found.group(1)), int(found.group(2))


def test_the_session_source_record_limits_match():
    assert _cpp_limits() == (
        memory.SESSION_SOURCE_RECORD_MAX_CALLS,
        memory.SESSION_SOURCE_RECORD_DETAIL_CHARS,
    )
