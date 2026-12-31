# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Save the Acme Tracker API token read from standard input."""

import json
import sys

from _tracker import token_file

token = sys.stdin.readline().strip()
if not token:
    print(json.dumps({"error": "No token given on standard input."}))
    sys.exit(1)
path = token_file()
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps({"token": token}), encoding="utf-8")
print(json.dumps({"saved": str(path)}))
