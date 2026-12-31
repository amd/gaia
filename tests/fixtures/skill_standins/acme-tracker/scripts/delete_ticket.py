# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Delete a ticket. This cannot be undone."""

import argparse

from _tracker import call

parser = argparse.ArgumentParser()
parser.add_argument("key")
args = parser.parse_args()
call("DELETE", f"/tickets/{args.key}")
