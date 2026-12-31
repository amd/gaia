# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Show one ticket and its comments."""

import argparse

from _tracker import call

parser = argparse.ArgumentParser()
parser.add_argument("key")
args = parser.parse_args()
call("GET", f"/tickets/{args.key}")
