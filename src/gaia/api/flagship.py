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
    """Verify an installed engine supports structured requests before binding."""
    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import IntegrityError, PlatformError

    try:
        binary = fetch.verified_native_flagship()
        if binary is None:
            # Source hosts can supply their agent at request time. Packaged
            # installs always need the external executable at startup.
            return FROZEN_API_UNAVAILABLE if is_frozen() else None
        if "--api-request" not in fetch.native_flagship_flags(binary):
            return (
                f"The installed gaiacpp at {binary} lacks --api-request. "
                "Run `gaia agent-program download` to update it or set "
                "GAIA_GAIACPP_PATH to a compatible build."
            )
    except (IntegrityError, PlatformError) as exc:
        return f"{FROZEN_API_UNAVAILABLE} {exc}"
    return None
