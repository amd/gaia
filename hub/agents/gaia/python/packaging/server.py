# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Frozen-binary / dev-mode entrypoint for the GAIA flagship agent.

The frozen launcher forwards the HTTP and stdio transports through
gaiapy.entry to gaiacpp. Only an explicit import as 'server:app' for
legacy uvicorn development loads the Python ASGI app.

A frozen build has no Python interpreter, so ``run_python`` re-launches this
binary with ``--gaia-run-python-file <script>``. That argv runs the
script and exits before the agent stack is imported or argv is parsed. So do
the ``python`` forms a script uses to start ``sys.executable`` itself (``-m``,
``-c``, a file); ``-m pip`` explains that nothing can be installed. A
script's ``multiprocessing`` workers start the same way and are handed off by
``freeze_support``; on Windows they cannot import functions defined in the
script itself, so such a pool fails rather than runs.
"""

from __future__ import annotations

import multiprocessing
import sys

from gaiapy.python_runner import dispatch as python_dispatch

if __name__ == "__main__":
    # A script's multiprocessing workers re-launch this binary too.
    multiprocessing.freeze_support()
    # os.environ keeps the bundle's library path: this one-file binary's own
    # relaunches reuse its bundle through it. Other programs get child_env().
    _python_exit = python_dispatch(sys.argv[1:])
    if _python_exit is not None:
        sys.exit(_python_exit)

from gaia.platform_guard import avoid_wmi  # noqa: E402

# Before anything asks `platform`: a timed-out WMI query crashes the process.
avoid_wmi()

from gaia.logger import configure  # noqa: E402

configure()
if __name__ == "__main__":
    from gaiapy.entry import main

    from gaia.sidecar.bundle_freshness import keep_unpacked_bundle_fresh

    keep_unpacked_bundle_fresh()
    sys.exit(main())

from gaiapy.server import (  # noqa: E402,F401
    DEFAULT_HOST,
    DEFAULT_PORT,
    app,
    build_app,
)

# Legacy uvicorn imports this module rather than executing the launcher.
from gaia.sidecar import parent_watch  # noqa: E402

try:
    parent_watch.start()
except ValueError as exc:
    raise SystemExit(f"gaia-agent: {exc}") from None
