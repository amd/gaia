# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp's connector catalog ids mirror Python's REGISTRY.

gaiacpp turns a server in mcp_servers.json on for the flagship unless its id is
a catalog connector, exactly as ``is_mcp_server_active`` does. A connector added
to the catalog but not to the C++ list would be switched on in gaiacpp without
the user activating it, so this fails as soon as the two differ.
"""

import re
from pathlib import Path

import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
from gaia.connectors.activations import FLAGSHIP_AGENT_ID
from gaia.connectors.registry import REGISTRY

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE = REPO_ROOT / "cpp" / "src" / "mcp_registry.cpp"
HEADER = REPO_ROOT / "cpp" / "include" / "gaia" / "mcp_registry.h"


def _cpp_catalog_ids() -> list[str]:
    text = SOURCE.read_text(encoding="utf-8")
    body = text[text.index("kCatalogIds = {") : text.index("return kCatalogIds;")]
    return re.findall(r'"([^"]+)"', body)


def test_the_cpp_catalog_ids_match_the_python_registry():
    cpp = _cpp_catalog_ids()
    assert cpp, f"no ids parsed from {SOURCE}"
    assert sorted(cpp) == sorted(spec.id for spec in REGISTRY.all()), (
        "connectorCatalogIds() in cpp/src/mcp_registry.cpp and the connector "
        "catalog (gaia.connectors.registry.REGISTRY) differ; mirror the change "
        "in the same commit"
    )


def test_the_cpp_flagship_id_matches_python():
    match = re.search(r'kFlagshipAgentId\[\] = "([^"]+)"', HEADER.read_text("utf-8"))
    assert match, f"kFlagshipAgentId not found in {HEADER}"
    assert match.group(1) == FLAGSHIP_AGENT_ID
