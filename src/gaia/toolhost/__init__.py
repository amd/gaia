# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Serve one skill's Python tools to gaiacpp over MCP on stdio.

gaiacpp starts ``python -m gaia.toolhost --skill <folder>`` when it loads a skill
that ships a ``tools.py``. The host runs no agent, prompt or model: it imports the
skill's tools with the same checks the Python agent uses and runs each call
inside the folders gaiacpp sends with it. See ``docs/plans/harness-convergence.mdx``,
section 4.3.
"""

from gaia.toolhost.server import NEEDS_FULL_AGENT, ToolHost, main

__all__ = ["NEEDS_FULL_AGENT", "ToolHost", "main"]
