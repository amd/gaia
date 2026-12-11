# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The default model name and GAIA's ports, pinned across languages.

Python owns them: ``DEFAULT_MODEL_NAME`` in ``gaia.llm.lemonade_client``,
``DETECT_PORTS`` in ``gaia.llm.lemonade_choice`` and ``API_SERVER_PORT`` in
``gaia.ports``. The Agent UI, the TUI, the native agent and the VS Code
extension can't import them, so each keeps one copy, read here from source.
"""

import re
from pathlib import Path

import pytest

from gaia.llm.lemonade_choice import DETECT_PORTS
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME
from gaia.ports import API_SERVER_PORT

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


# (file, pattern whose one group is the copy of API_SERVER_PORT)
API_PORT_COPIES = [
    (
        "src/vscode/gaia/src/provider.ts",
        r'const DEFAULT_BASE_URL = "http://localhost:(\d+)";',
    ),
    (
        "src/vscode/gaia/src/extension.ts",
        r'const defaultUrl = "http://localhost:(\d+)";',
    ),
    ("src/vscode/gaia/diagnose.js", r"const apiUrl = 'http://localhost:(\d+)';"),
]


@pytest.mark.parametrize(
    "rel,pattern", API_PORT_COPIES, ids=[c[0] for c in API_PORT_COPIES]
)
def test_vscode_extension_targets_the_api_server_port(rel, pattern):
    assert int(_only_match(rel, pattern)) == API_SERVER_PORT, (
        f"{rel} points at a different port than gaia.ports.API_SERVER_PORT "
        "(`gaia api`'s default); change both together."
    )
