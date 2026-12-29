# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""One way to build the engine, so every host gets the same one.

The flagship agent and the MCP server both call :func:`build`. Each passes
what only it has (how to ask a vision model, how to tell the user stopped);
everything else, including the action log and the providers, is decided here.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Optional

from gaia.computer.engine import Computer
from gaia.computer.gate import Gate
from gaia.computer.journal import Journal
from gaia.computer.providers import platform_providers, simulated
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
    apps_only: bool = False,
) -> Computer:
    """The engine for this machine.

    Args:
        gate: The capability level and app grants this host answers to.
        hint_fn: App key -> a note for that app's resources, e.g. that GAIA has
            a connector for it and should use it first.
        look_fn: ``(jpeg_bytes, question) -> answer`` from a vision model.
        cancelled: Returns True once the user has stopped the task.
        apps_only: Skip unrelated probes for the interactive app worker.
    """
    if apps_only and sys.platform == "win32" and not simulated():
        from gaia.computer.providers.windows import app_providers

        providers = app_providers(hint_fn, defer_uia=True)
    else:
        providers = platform_providers(hint_fn)
    if apps_only:
        providers = [p for p in providers if {"app", "control"}.intersection(p.kinds)]
    before_change = None
    if sys.platform == "win32" and not simulated():
        from gaia.computer.providers.windows.controls import ControlProvider
        from gaia.computer.providers.windows.input_guard import InputGuard

        guard = InputGuard(cancelled)
        before_change = guard.begin
        for provider in providers:
            if isinstance(provider, ControlProvider):
                provider.input_guard = guard
                provider.require_app_prefix = apps_only
    return Computer(
        providers,
        gate=gate,
        journal=Journal(action_log_path()),
        cancelled=cancelled,
        before_change=before_change,
        look_fn=look_fn,
    )
