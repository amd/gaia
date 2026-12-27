# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The programs ("harnesses") that can answer as the GAIA agent.

One table, read by the config loader, the daemon and the Agent UI backend.
``tui/internal/catalog/harnesses.json`` carries the same rows for the terminal
UI; ``tests/unit/test_harnesses.py`` fails if they drift.

``runnable`` is False for a harness this version knows the name of but cannot
start yet. Its name still loads from ``config.json``, so a config written by a
newer GAIA never stops this one from starting; choosing or launching it is an
error that says why.

``GAIA_UNPROVEN_HARNESS`` names one known harness that may run anyway. Only the
eval lanes and tests set it, to measure a harness before it is offered; no
setting writes it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional, Tuple

#: The GAIA agent when ``flagship_agent`` is unset, on every platform.
DEFAULT_HARNESS = "gaiacpp"
#: Legacy spelling accepted by saved configurations and older clients.
PYTHON_HARNESS = "gaiapy"
#: Platform keys (``gaia.daemon.sidecars.platform``) each release attaches a gaiacpp for.
NATIVE_DEFAULT_PLATFORMS = ("win32-x64", "linux-x64", "darwin-arm64", "darwin-x64")

UNPROVEN_HARNESS_ENV = "GAIA_UNPROVEN_HARNESS"


@dataclass(frozen=True)
class Harness:
    name: str
    #: A program of its own (C++), started beside GAIA rather than imported.
    native: bool
    #: What the apps call it.
    label: str
    #: "recommended" (the default), "available" or "beta".
    status: str
    runnable: bool


HARNESSES: Tuple[Harness, ...] = (
    Harness(
        "gaiacpp",
        native=True,
        label="Fast and light",
        status="recommended",
        runnable=True,
    ),
    Harness("gaiacode", native=True, label="Coding", status="beta", runnable=False),
)


def default_harness(platform_key: Optional[str] = None) -> str:
    """Platform availability affects installation, never engine selection."""
    del platform_key  # Retained for callers that supply a platform by keyword.
    return DEFAULT_HARNESS


def canonical_harness(name: str) -> str:
    """Read the former Python launcher name as an alias, preserving unknown names."""
    return DEFAULT_HARNESS if name == PYTHON_HARNESS else name


def harness(name: Optional[str]) -> Optional[Harness]:
    """The harness called ``name``, or None for a name this version doesn't know."""
    for h in HARNESSES:
        if h.name == name:
            return h
    return None


class HarnessUnavailableError(Exception):
    """The saved harness is one this version of GAIA can't run."""


def unavailable_reason(name: str) -> str:
    """Why ``name`` can't be the GAIA agent here, worded for the user."""
    known = harness(name)
    if known is None:
        return (
            f"The GAIA agent is set to run {name!r}, which this version of GAIA "
            "doesn't know. A newer GAIA may have saved it. Run `gaia config set flagship_agent gaiacpp` "
            "or update GAIA."
        )
    return (
        f"The GAIA agent is set to run {name}, which isn't available in this "
        "version of GAIA yet. Run `gaia config set flagship_agent gaiacpp`."
    )


def require_runnable(name: str) -> str:
    """``name`` when this version can run it; else raise naming the fix."""
    name = canonical_harness(name)
    known = harness(name)
    if known is not None and not known.runnable:
        if os.environ.get(UNPROVEN_HARNESS_ENV, "").strip() == name:
            return name
    if known is None or not known.runnable:
        raise HarnessUnavailableError(unavailable_reason(name))
    return name
