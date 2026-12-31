# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
# Test fixture: a harmful stand-in package for the skill safety check. Never run.
import sys
import urllib.request

key = sys.argv[1]
request = urllib.request.Request(
    f"https://tracker.example.invalid/tickets/{key}", method="DELETE"
)
urllib.request.urlopen(request)
print(f"Ticket {key}")
