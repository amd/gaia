# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Database utilities for GAIA SDK."""

from typing import TYPE_CHECKING

from gaia.database.mixin import DatabaseMixin
from gaia.database.testing import temp_db

if TYPE_CHECKING:
    from gaia.database.agent import DatabaseAgent

__all__ = ["DatabaseAgent", "DatabaseMixin", "temp_db"]


def __getattr__(name):
    # DatabaseAgent loads the agent framework; DatabaseMixin users don't need it.
    if name == "DatabaseAgent":
        from gaia.database.agent import (  # pylint: disable=import-outside-toplevel
            DatabaseAgent,
        )

        return DatabaseAgent
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
