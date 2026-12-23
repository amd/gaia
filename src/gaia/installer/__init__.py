# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
GAIA Installer Module

Provides functionality for:
- Detecting and removing a system-wide Lemonade Server
- Downloading required models for different profiles
- Initializing GAIA with a single command
"""

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gaia.installer.lemonade_installer import (  # noqa: F401
        InstallResult,
        LemonadeInfo,
        LemonadeInstaller,
    )

# Loaded on first use: every `gaia` command imports this package for a parser.
_LAZY = {
    "InstallResult": "gaia.installer.lemonade_installer",
    "LemonadeInfo": "gaia.installer.lemonade_installer",
    "LemonadeInstaller": "gaia.installer.lemonade_installer",
}


def __getattr__(name):
    if name in _LAZY:
        return getattr(importlib.import_module(_LAZY[name]), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "LemonadeInstaller",
    "LemonadeInfo",
    "InstallResult",
]
