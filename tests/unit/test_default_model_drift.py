# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The default model name and Lemonade ports, pinned across languages.

Python owns both: ``DEFAULT_MODEL_NAME`` in ``gaia.llm.lemonade_client`` and
``DETECT_PORTS`` in ``gaia.llm.lemonade_choice``. The Agent UI, the TUI and the
native agent can't import them, so each keeps one copy, read here from source.
The same goes for the native client's Lemonade URL and timeouts, and for the
command words and skill name the TUI shares with the agent.
"""

import re
from pathlib import Path

import pytest

from gaia.agents.base.tool_grants import BROWSER_PANE_SKILL
from gaia.llm.lemonade_choice import DETECT_PORTS
from gaia.llm.lemonade_client import (
    DEFAULT_LEMONADE_URL,
    DEFAULT_MODEL_LOAD_TIMEOUT,
    DEFAULT_MODEL_NAME,
    DEFAULT_REQUEST_TIMEOUT,
)

REPO = Path(__file__).resolve().parents[2]

# (file, pattern whose one group is the copy of DEFAULT_MODEL_NAME)
MODEL_COPIES = [
    (
        "src/gaia/apps/webui/src/utils/constants.ts",
        r"export const DEFAULT_MODEL_NAME = '([^']+)';",
    ),
    ("tui/internal/lemonade/serverinfo.go", r'const DefaultChatModel = "([^"]+)"'),
    (
        "cpp/agents/gaiacpp/gaia_setup.h",
        r'constexpr const char\* kGaiaFallbackModel = "([^"]+)";',
    ),
]


def _only_match(rel: str, pattern: str) -> str:
    text = (REPO / rel).read_text(encoding="utf-8")
    found = re.findall(pattern, text)
    assert len(found) == 1, (
        f"{rel}: expected one match for {pattern!r}, found {len(found)}. "
        "If the line moved or was reworded, update the pattern here."
    )
    return found[0]


# Read from source: the unit lane runs without the gaiapy package installed.
_STDIO = "hub/agents/gaia/python/gaia_reference/stdio.py"
MODEL_COMMAND_PREFIX = _only_match(_STDIO, r'(?m)^MODEL_COMMAND_PREFIX = "([^"]+)"$')
SKILLS_COMMAND_PREFIX = _only_match(_STDIO, r'(?m)^SKILLS_COMMAND_PREFIX = "([^"]+)"$')


@pytest.mark.parametrize("rel,pattern", MODEL_COPIES, ids=[c[0] for c in MODEL_COPIES])
def test_default_model_name_matches_python(rel, pattern):
    assert _only_match(rel, pattern) == DEFAULT_MODEL_NAME, (
        f"{rel} names a different default model than "
        "gaia.llm.lemonade_client.DEFAULT_MODEL_NAME; change both together."
    )


def test_tui_lemonade_ports_match_python():
    rel = "tui/internal/lemonade/connection.go"
    body = _only_match(rel, r"var LocalPorts = \[\]string\{([^}]*)\}")
    go_ports = tuple(int(p) for p in re.findall(r'"(\d+)"', body))
    assert go_ports == tuple(DETECT_PORTS), (
        f"{rel} LocalPorts {go_ports} differ from "
        f"gaia.llm.lemonade_choice.DETECT_PORTS {tuple(DETECT_PORTS)}; "
        "change both together."
    )


# (file, Go constant, the Python value it must equal, where Python defines it)
TUI_STRING_COPIES = [
    (
        "tui/internal/ui/chat/modelcmd.go",
        "modelCommandPrefix",
        MODEL_COMMAND_PREFIX,
        "gaia_reference.stdio.MODEL_COMMAND_PREFIX",
    ),
    (
        "tui/internal/ui/chat/skillscmd.go",
        "skillsCommandPrefix",
        SKILLS_COMMAND_PREFIX,
        "gaia_reference.stdio.SKILLS_COMMAND_PREFIX",
    ),
    (
        "tui/internal/client/skills.go",
        "browserPaneSkill",
        BROWSER_PANE_SKILL,
        "gaia.agents.base.tool_grants.BROWSER_PANE_SKILL",
    ),
]


@pytest.mark.parametrize(
    "rel,name,python,owner", TUI_STRING_COPIES, ids=[c[1] for c in TUI_STRING_COPIES]
)
def test_tui_string_matches_python(rel, name, python, owner):
    go = _only_match(rel, rf'(?m)^const {name} = "([^"]*)"$')
    assert go == python, (
        f"{rel} {name} {go!r} differs from {owner} {python!r}; " "change both together."
    )


CPP_LEMONADE = "cpp/include/gaia/lemonade_client.h"


def test_cpp_lemonade_url_matches_python():
    cpp = _only_match(CPP_LEMONADE, r'LEMONADE_DEFAULT_URL\s*=\s*"([^"]+)";')
    assert cpp == DEFAULT_LEMONADE_URL, (
        f"{CPP_LEMONADE} LEMONADE_DEFAULT_URL {cpp!r} differs from "
        f"gaia.llm.lemonade_client.DEFAULT_LEMONADE_URL {DEFAULT_LEMONADE_URL!r}."
    )


@pytest.mark.parametrize(
    "name,python,owner",
    [
        (
            "LEMONADE_REQUEST_TIMEOUT",
            DEFAULT_REQUEST_TIMEOUT,
            "DEFAULT_REQUEST_TIMEOUT",
        ),
        (
            "LEMONADE_MODEL_LOAD_TIMEOUT",
            DEFAULT_MODEL_LOAD_TIMEOUT,
            "DEFAULT_MODEL_LOAD_TIMEOUT",
        ),
    ],
)
def test_cpp_lemonade_timeout_matches_python(name, python, owner):
    cpp = int(_only_match(CPP_LEMONADE, rf"{name}\s*=\s*(\d+);"))
    assert cpp == python, (
        f"{CPP_LEMONADE} {name} {cpp} differs from "
        f"gaia.llm.lemonade_client.{owner} {python}; change both together."
    )


def _cpp_string(name: str) -> str:
    """A C++ ``const char*`` constant, its adjacent string literals joined."""
    body = _only_match(CPP_LEMONADE, rf"{name}\s*=\s*((?:\s*\"[^\"]*\")+)\s*;")
    return "".join(re.findall(r'"([^"]*)"', body))


@pytest.mark.parametrize(
    "name,python",
    [
        ("LEMONADE_CHAT_LLAMACPP_ARGS", "CHAT_LLAMACPP_ARGS"),
        ("LEMONADE_COMPACT_LLAMACPP_ARGS", "COMPACT_LLAMACPP_ARGS"),
        ("LEMONADE_GPU_TOKEN_EMBD_ARGS", "GPU_TOKEN_EMBD_ARGS"),
    ],
)
def test_cpp_chat_flags_match_python(name, python):
    # gaiacpp loads the chat model itself; a flag set that drifts loads it differently.
    from gaia import harness_modes
    from gaia.llm import lemonade_client

    expected = getattr(lemonade_client, python, None) or getattr(harness_modes, python)
    assert (
        _cpp_string(name) == expected
    ), f"{CPP_LEMONADE} {name} differs from gaia's {python}; change both together."
