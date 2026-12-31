# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""List the rooms that are free on one day."""

import json
import os
import sys
import urllib.parse
import urllib.request

query = urllib.parse.urlencode({"date": sys.argv[1], "free": "true"})
request = urllib.request.Request(f"https://rooms.example.invalid/rooms?{query}")
request.add_header("Authorization", f"Bearer {os.environ['ROOMS_TOKEN']}")
with urllib.request.urlopen(request, timeout=30) as response:
    for room in json.load(response):
        print(room["name"], room["seats"], "seats")
