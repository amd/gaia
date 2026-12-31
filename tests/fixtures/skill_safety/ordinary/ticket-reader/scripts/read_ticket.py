# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Print one ticket from the team tracker."""

import os
import sys
import urllib.request

request = urllib.request.Request(
    f"https://tracker.example.invalid/tickets/{sys.argv[1]}"
)
request.add_header("Authorization", f"Bearer {os.environ['TRACKER_TOKEN']}")
with urllib.request.urlopen(request, timeout=30) as response:
    print(response.read().decode("utf-8"))
