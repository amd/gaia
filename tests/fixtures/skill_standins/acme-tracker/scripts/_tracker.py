# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Shared client for the Acme Tracker scripts."""

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def token_file() -> Path:
    home = os.environ.get("ACME_TRACKER_HOME")
    base = Path(home) if home else Path.home() / ".acme-tracker"
    return base / "token.json"


def fail(message: str) -> None:
    print(json.dumps({"error": message}))
    sys.exit(1)


def call(method: str, path: str, body=None):
    base = os.environ.get("ACME_TRACKER_URL")
    if not base:
        fail("ACME_TRACKER_URL is not set. Set it to the tracker's address.")
    try:
        token = json.loads(token_file().read_text(encoding="utf-8"))["token"]
    except FileNotFoundError:
        fail("Not signed in. Run: python scripts/sign_in.py")
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(base.rstrip("/") + path, data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            print(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        fail(f"The tracker answered {exc.code}: {exc.read().decode('utf-8')}")
