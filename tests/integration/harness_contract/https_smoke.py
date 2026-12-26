# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Explicit network check for the macOS package job, outside offline discovery."""

import pytest

from tests.integration.harness_contract.surfaces import ask_print, fetch_call
from tests.integration.harness_contract.world import packaged_world


@pytest.mark.integration
@pytest.mark.network
@pytest.mark.parametrize("harness", ["gaiacpp", "gaiapy"])
def test_agent_reads_a_public_https_page(tmp_path, harness):
    """#10072: exercise the real certificate chain of a Cloudflare site."""
    with packaged_world(tmp_path, harness) as world:
        prompt = "Read this website."
        url = "https://www.cloudflare.com/robots.txt"
        world.play(
            [
                {
                    "when": prompt,
                    "tool_calls": [fetch_call(harness, url)],
                    "then": "The page says:",
                    "echo_results": True,
                }
            ]
        )
        result = ask_print(world, prompt)
        assert "user-agent:" in result.answer.lower(), result.said
