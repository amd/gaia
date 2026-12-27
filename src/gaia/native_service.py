# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Private JSON-RPC transport for isolated, non-agent GAIA services."""

import json
import math
import os
import sys
from contextlib import redirect_stdout

from gaia.env import child_env


def json_value(value):
    """*value* as JSON the native reader accepts; what JSON lacks becomes text."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, str):
        # The native reader refuses half of a surrogate pair.
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, float):
        if math.isfinite(value):
            return float(value)
        return "NaN" if math.isnan(value) else "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, dict):
        fields = {}
        for key, item in value.items():
            key = json_value(key)
            if not isinstance(key, str):
                # JSON object names are strings, including "null" and "true".
                key = str(key) if isinstance(key, (list, dict)) else json.dumps(key)
            if key in fields:
                raise ValueError("Two result fields have the same JSON key")
            fields[key] = json_value(item)
        return fields
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_value(item) for item in value]
    if isinstance(value, (bytes, bytearray, memoryview)):
        data = bytes(value)
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return f"<{len(data)} bytes>"
    if hasattr(value, "dtype") and hasattr(value, "tolist"):  # numpy, pandas
        if value.dtype.kind in "mM":  # tolist() gives a time in nanoseconds as a number
            value = value.astype(str)
        listed = value.tolist()
        # A long double has no plain equivalent and comes back as itself.
        return str(value) if isinstance(listed, type(value)) else json_value(listed)
    return json_value(str(value))


def _error_text(exc):
    try:
        if isinstance(exc, SystemExit):
            return json_value(f"The tool ended early (exit code {exc.code})")
        return json_value(str(exc)) or type(exc).__name__
    except (Exception, SystemExit) as broken:
        return f"{type(exc).__name__} (unreadable: {type(broken).__name__})"


def serve_requests(reader, writer, dispatch):
    for line in reader:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            request_id = request["id"]
            if isinstance(request_id, (dict, list, bool)) or (
                isinstance(request_id, float) and not math.isfinite(request_id)
            ):
                raise ValueError("Expected a string, number or null for the request ID")
            reply["id"] = json_value(request_id)
            result = json_value(dispatch(request["method"], request["params"]))
            text = json.dumps({**reply, "result": result}, allow_nan=False)
        except (Exception, SystemExit) as exc:
            # Whatever one call did, its caller hears why and the next is still served.
            error = {"code": -32000, "message": _error_text(exc)}
            text = json.dumps({**reply, "error": error}, allow_nan=False)
        print(text, file=writer, flush=True)


def run_service(serve):
    # No helper or downstream coding app should inherit daemon credentials.
    safe = child_env()
    for key in set(os.environ) - safe.keys():
        del os.environ[key]
    stdout = sys.stdout
    with redirect_stdout(sys.stderr):
        serve(sys.stdin.buffer, stdout)
