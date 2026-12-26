# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Providers: what answers the computer-use verbs on each operating system.

GAIA offers computer use only where it has been proven. Today that is Windows;
:func:`platform_providers` returns nothing elsewhere, and the caller reports
that computer use is not available on this system.
"""

from __future__ import annotations

import os
import sys
from typing import Callable, List, Optional

from gaia.computer.model import Provider

#: Set to "sim" to drive the simulated PC instead of the real one (tests, evals).
BACKEND_ENV = "GAIA_COMPUTER_BACKEND"
#: With the simulated PC only: a JSON file it starts from when present and
#: rewrites after every change, so a test can read back what really changed.
SIM_STATE_ENV = "GAIA_COMPUTER_SIM_STATE"


def simulated() -> bool:
    """Whether this process drives the simulated PC.

    The one check behind both the providers and the saved level's store
    (:func:`gaia.computer.store.saved_store`), so a simulated level can never
    sit in front of the real PC.
    """
    return os.environ.get(BACKEND_ENV, "").strip().lower() == "sim"


def platform_providers(
    hint_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> List[Provider]:
    """The providers for this machine, API providers first.

    *hint_fn* maps an app key to a one-sentence note shown on that app's
    resources, e.g. that GAIA has a connector for it and should use it first.
    """
    if simulated():
        from gaia.computer.providers.sim import sim_providers

        return sim_providers(state_file=os.environ.get(SIM_STATE_ENV) or None)
    if sys.platform == "win32":
        from gaia.computer.providers.windows import windows_providers

        return windows_providers(hint_fn)
    return []


def supported() -> bool:
    """Whether computer use has a proven backend on this operating system."""
    return sys.platform == "win32" or simulated()
