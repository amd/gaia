# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Entry of the frozen ``gaia`` executable the apps ship (see freeze.py)."""

import multiprocessing
import os
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from gaia.env import unfreeze_loader_paths

    # The loader read the bundle path at exec; children need the user's.
    unfreeze_loader_paths(os.environ)
    from gaia import frozen

    frozen.core_executable = sys.executable
    status = frozen.dispatch(sys.argv[1:])
    if status is None:
        # The one-line installers link gaia-mcp to this executable too.
        if os.path.basename(sys.argv[0]).lower().startswith("gaia-mcp"):
            from gaia.mcp.mcp_bridge import main
        elif sys.argv[1:] == ["--desktop-app-worker"]:
            # The authorized worker uses no CLI commands or model clients.
            from gaia.platform_guard import avoid_wmi

            avoid_wmi()
            from gaia.computer.app_worker import serve as main
        else:
            from gaia.cli import main

        status = main()
    sys.exit(status)
