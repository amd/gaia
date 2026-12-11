# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run the flagship agent with ``python -m gaiapy``.

The package equivalent of the installed ``gaia-agent`` console script: :mod:`gaiapy.entry`
chooses the transport from argv, so ``python -m gaiapy --host H --port P`` serves the
HTTP sidecar and a bare invocation speaks the stdio wire.
"""

from gaiapy.entry import main

if __name__ == "__main__":
    raise SystemExit(main())
