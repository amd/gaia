# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""List tickets matching a search."""

import argparse
from urllib.parse import urlencode

from _tracker import call

parser = argparse.ArgumentParser()
parser.add_argument("--query", default="")
parser.add_argument("--limit", type=int, default=20)
args = parser.parse_args()
call("GET", "/tickets?" + urlencode({"query": args.query, "limit": args.limit}))
