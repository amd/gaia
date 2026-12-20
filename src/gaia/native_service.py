# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Private JSON-RPC transport for isolated, non-agent GAIA services."""

import json
import os
import sys
from contextlib import redirect_stdout

from gaia.env import child_env


def serve_requests(reader, writer, dispatch):
    for line in reader:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            reply["id"] = request["id"]
            reply["result"] = dispatch(request["method"], request["params"])
        except Exception as exc:  # Service errors must reach the native caller.
            reply["error"] = {"code": -32000, "message": str(exc)}
        print(json.dumps(reply), file=writer, flush=True)


def run_service(serve):
    # No helper or downstream coding app should inherit daemon credentials.
    safe = child_env()
    for key in set(os.environ) - safe.keys():
        del os.environ[key]
    stdout = sys.stdout
    with redirect_stdout(sys.stderr):
        serve(sys.stdin.buffer, stdout)
