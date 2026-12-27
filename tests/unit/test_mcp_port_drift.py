# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""gaiacpp's copy of GAIA's MCP and health-check ports, pinned to Python."""

import re
from pathlib import Path

from gaia.mcp import ports

SOURCE = Path(__file__).resolve().parents[2] / "cpp/agents/gaiacpp/gaia_agent.cpp"


def test_gaiacpp_knows_every_add_on_port():
    line = re.search(
        r"kAddOnPorts = \{(.*?)\};", SOURCE.read_text(encoding="utf-8")
    ).group(1)
    known = {v for k, v in vars(ports).items() if k.endswith("_PORT")}
    assert known and {int(p) for p in re.findall(r"\d+", line)} == known
