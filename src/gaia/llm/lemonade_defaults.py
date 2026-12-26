# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Lemonade's default address, kept apart from the client so importing it is free.

The CLI's ``--help`` names the default URL; reading it from here spares every
command the import of the Lemonade client and its HTTP libraries.
"""

DEFAULT_HOST = "localhost"
DEFAULT_PORT = 13305
LEMONADE_API_VERSION = "v1"
# Includes /api/v1 to match documentation and other clients
DEFAULT_LEMONADE_URL = (
    f"http://{DEFAULT_HOST}:{DEFAULT_PORT}/api/{LEMONADE_API_VERSION}"
)
