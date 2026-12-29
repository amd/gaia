# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""One way to build the engine, so every host gets the same one.

The flagship agent and the MCP server both call :func:`build`. Each passes
what only it has (how to ask a vision model, how to tell the user stopped);
everything else, including the action log and the providers, is decided here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from gaia.computer.engine import Computer
from gaia.computer.gate import Gate
from gaia.computer.journal import Journal
from gaia.computer.providers import platform_providers
from gaia.home import gaia_home


def action_log_path() -> Path:
    """Where every change computer use makes is recorded for the user."""
    return gaia_home() / "computer" / "actions.log"


def build(
    gate: Gate,
    *,
    hint_fn: Optional[Callable[[str], Optional[str]]] = None,
    look_fn: Optional[Callable[[bytes, str], str]] = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> Computer:
    """The engine for this machine.

    Args:
        gate: The capability level and app grants this host answers to.
        hint_fn: App key -> a note for that app's resources, e.g. that GAIA has
            a connector for it and should use it first.
        look_fn: ``(jpeg_bytes, question) -> answer`` from a vision model.
        cancelled: Returns True once the user has stopped the task.
    """
    return Computer(
        platform_providers(hint_fn),
        gate=gate,
        journal=Journal(action_log_path()),
        cancelled=cancelled,
        look_fn=look_fn,
    )
