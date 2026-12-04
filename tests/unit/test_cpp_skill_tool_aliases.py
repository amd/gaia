# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp reads a skill's Python tool names as its own.

Skills are written with the Python agent's tool names. gaiacpp maps them to
its names when it decides whether a skill can run and when it loads the
instructions. The Agent UI holds the same pairs the other way round, to word
gaiacpp's tool calls. A pair in one table and not the other means a skill that
gaiacpp hides, or instructions that name a tool it doesn't have.
"""

import json
import re
from pathlib import Path

from gaia.ui.sidecar.native_tools import _TWINS

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENT = REPO_ROOT / "cpp" / "agents" / "gaiacpp" / "gaia_agent.cpp"
TOOLS = REPO_ROOT / "tests" / "fixtures" / "gaiacpp_tools.json"
ROW = re.compile(r'\{\s*"(?P<python>[a-z_]+)"\s*,\s*"(?P<native>[a-z_]+)"\s*\}')


def _cpp_aliases() -> dict[str, str]:
    text = AGENT.read_text(encoding="utf-8")
    start = text.index("GaiaAgent::skillToolAliases()")
    body = text[start : text.index("return aliases;", start)]
    return {m["python"]: m["native"] for m in ROW.finditer(body)}


def test_every_tool_the_app_twins_is_aliased_for_skills():
    aliases = _cpp_aliases()
    assert aliases, f"no alias rows parsed from {AGENT}"
    for native, (python, _args) in _TWINS.items():
        assert aliases.get(python) == native, (
            f"The Agent UI reads gaiacpp's {native} as {python}, but "
            f"GaiaAgent::skillToolAliases() maps {python} to "
            f'{aliases.get(python)!r}. Add {{"{python}", "{native}"}} there.'
        )


def test_an_alias_never_points_at_a_tool_gaiacpp_lacks():
    known = set(json.loads(TOOLS.read_text(encoding="utf-8"))["tools"])
    for python, native in _cpp_aliases().items():
        assert native in known, (
            f"skillToolAliases() maps {python} to {native}, which is not a "
            f"gaiacpp tool in {TOOLS.name}."
        )
