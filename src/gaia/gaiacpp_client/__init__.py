# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A Python client for gaiacpp, the program that runs the GAIA agent.

Nothing here is an agent: no loop, no tools, no prompt, no model client. It
finds the ``gaiacpp`` binary, starts it, and speaks the two protocols in
``docs/spec/gaiacpp-wire-protocol.mdx``:

    from gaia.gaiacpp_client import Session, run

    result = run("How many CSV files are in this folder?")
    print(result.answer)

    with Session() as agent:
        print(agent.ask("Summarize README.md").answer)

The ``gaiapy`` package re-exports these names.
"""

from gaia.gaiacpp_client._binary import find_gaiacpp
from gaia.gaiacpp_client.agent import GaiaAgent, GaiaAgentConfig
from gaia.gaiacpp_client.errors import (
    GaiacppError,
    GaiacppExitedError,
    GaiacppNotFoundError,
    GaiacppProtocolError,
    GaiacppTimeoutError,
)
from gaia.gaiacpp_client.oneshot import RunResult, run
from gaia.gaiacpp_client.session import (
    DECISION_ALLOW,
    DECISION_ALWAYS,
    DECISION_DENY,
    Session,
    Turn,
)

__all__ = [
    "DECISION_ALLOW",
    "DECISION_ALWAYS",
    "DECISION_DENY",
    "GaiaAgent",
    "GaiaAgentConfig",
    "GaiacppError",
    "GaiacppExitedError",
    "GaiacppNotFoundError",
    "GaiacppProtocolError",
    "GaiacppTimeoutError",
    "RunResult",
    "Session",
    "Turn",
    "find_gaiacpp",
    "run",
]
