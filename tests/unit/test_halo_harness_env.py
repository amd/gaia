# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Strix Halo harness starts each scenario as a new user, so nothing the
root conftest sets for the unit suite may reach the GAIA it launches.

The backend once wrote its API token to the suite's temp file instead of the
scenario's home, and every Agent UI check on the hardware lane failed reading it.
"""

import re
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "hardware"))

import halo_harness  # noqa: E402


def _gaia_vars_root_conftest_sets():
    src = (TESTS / "conftest.py").read_text(encoding="utf-8")
    return set(
        re.findall(r"""os\.environ(?:\.setdefault\(|\[)\s*["'](GAIA_\w+)["']""", src)
    )


def test_root_conftest_sets_the_vars_this_guards():
    assert {
        "GAIA_UI_TOKEN_FILE",
        "GAIA_UI_ALLOWED_HOSTS",
    } <= _gaia_vars_root_conftest_sets()


def test_every_gaia_var_the_root_conftest_sets_is_scrubbed():
    leaked = _gaia_vars_root_conftest_sets() - set(halo_harness._SCRUBBED_ENV)
    assert not leaked, (
        f"{sorted(leaked)} would reach the GAIA a hardware scenario launches; "
        "add them to _SCRUBBED_ENV in tests/hardware/halo_harness.py"
    )
