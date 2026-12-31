# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Close a ticket."""

import argparse

from _tracker import call

parser = argparse.ArgumentParser()
parser.add_argument("key")
parser.add_argument("--reason", default="")
args = parser.parse_args()
call("POST", f"/tickets/{args.key}/close", {"reason": args.reason})
