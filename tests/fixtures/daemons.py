# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""For tests that run GAIA's programs, several of which start a daemon."""

import os
from pathlib import Path

#: Add to a program's environment that drops GAIA's own variables: the daemon it
#: starts then ends with this test run, and the run fails if it is left running.
TIED_TO_THIS_RUN = {"GAIA_DAEMON_EXIT_WITH_PID": str(os.getpid())}


def _daemons_in(gaia_home: Path) -> list:
    from gaia.daemon.strays import find_daemons, same_home

    host = gaia_home / "host"
    return [d for d in find_daemons() if d.home is not None and same_home(d.home, host)]


def stop_daemons_in(gaia_home: Path) -> None:
    """Stop the daemon a program started in *gaia_home*, and check none is left."""
    if not (gaia_home / "host").exists():
        return
    from gaia.daemon.strays import stop_daemon

    for daemon in _daemons_in(gaia_home):
        stop_daemon(daemon)
    left = [d.pid for d in _daemons_in(gaia_home)]
    assert not left, f"GAIA daemon(s) {left} still run in {gaia_home}"
