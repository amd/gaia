# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Whether ``gaia api`` can serve its one model, the flagship agent, here.

Kept apart from ``agent_registry``, which reads the ``gaia api start`` flags
from the environment when it is imported.
"""

from __future__ import annotations

from typing import Optional

from gaia.frozen import is_frozen

FROZEN_API_UNAVAILABLE = (
    "gaia api requires gaiacpp. Run `gaia agent-program download` "
    "or point GAIA_GAIACPP_PATH at a local build."
)


def api_unavailable_reason() -> Optional[str]:
    """Check the native executable in a packaged install before binding."""
    if is_frozen():
        from gaia.daemon.sidecars.fetch import native_flagship

        if native_flagship() is None:
            return FROZEN_API_UNAVAILABLE
    return None
