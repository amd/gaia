# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What every launcher of ``gaiacpp`` hands it: the flags GAIA's settings ask for, and its environment.

The daemon's sidecar and the messaging bridge both start gaiacpp; a setting one
of them forgot would be off in that app only.
"""

import os
import sys
from pathlib import Path
from typing import Dict, List, Tuple

from gaia.daemon.sidecars import fetch


def helper_env() -> Dict[str, str]:
    """Pass explicit interpreter paths for trusted, installed GAIA services."""
    from gaia import developer_mode, frozen

    env = developer_mode.launch_env()
    host = frozen.core_executable if frozen.is_frozen() else sys.executable
    if host:
        env["GAIA_DATA_PYTHON"] = host
        env["GAIA_MEDIA_PYTHON"] = host
        env["GAIA_MAIL_PYTHON"] = host
        env["GAIA_SKILL_PYTHON"] = host
    if host and not frozen.is_frozen():
        from gaia.browser.driver import installed

        if installed():
            env["GAIA_BROWSER_PYTHON"] = host
    if sys.platform == "linux" and not frozen.is_frozen():
        env["GAIA_WORKSPACE_PYTHON"] = sys.executable
    return env


def settings_flags(binary: Path) -> Tuple[List[str], Tuple[str, ...]]:
    """The flags for the saved settings, and the features *binary* is too old to turn off.

    Raises:
        ValueError, GaiaConfigError, PlatformError: a setting can't be read, or
            the binary can't be asked which flags it takes.
    """
    from gaia import harness_modes
    from gaia.agents.base.model_features import tier_override

    argv: List[str] = []
    tier, locked = tier_override()
    # When GAIA_FEATURE_TIER is set (locked), gaiacpp reads it itself, so it keeps precedence.
    if tier and not locked:
        argv.extend(["--feature-tier", tier])
    setup = harness_modes.current()
    flags, left_on = harness_modes.gaiacpp_flags(setup), ()
    if flags:
        flags, left_on = harness_modes.gaiacpp_flags_it_takes(
            setup, fetch.native_flagship_flags(binary)
        )
    argv.extend(flags)
    return argv, tuple(left_on)


def external_key_env() -> Dict[str, str]:
    """The saved key of the user's own Lemonade, for gaiacpp to send it.

    gaiacpp can't read GAIA's credential store, and sends ``LEMONADE_API_KEY``
    only to a loopback server or the one ``LEMONADE_BASE_URL`` names, so the
    address goes with the key.

    Raises:
        LemonadeChoiceError: the saved server or its key can't be read.
    """
    from gaia.llm.lemonade_choice import (
        external_api_key,
        external_lemonade_url,
        external_mode_active,
    )

    own_export = os.environ.get("GAIA_LEMONADE_EMBEDDED", "").strip() == "1"
    if os.environ.get("LEMONADE_API_KEY", "").strip() and not own_export:
        return {}  # the user's own key wins, as in resolve_lemonade_api_key
    if not external_mode_active():
        return {}
    url = external_lemonade_url()
    key = external_api_key(url)
    if not key:
        return {}
    return {
        "LEMONADE_BASE_URL": url,
        "LEMONADE_API_KEY": key,
        "GAIA_LEMONADE_EMBEDDED": "",
    }
