# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A single-model bridge for an offline Linux coding or script benchmark.

The agent sees a private loopback interface. The outside process only forwards
local chat completions for Qwen4. Neither a general network connection nor a
host model credential is passed into the sandbox. This handles native Linux
and Windows with WSL, including WSL without host loopback mirroring.
"""

import argparse
import base64
import hashlib
import http.client
import json
import os
import subprocess
import sys
from contextlib import closing
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from learning_eval import check_model
from learning_transforms import MODEL

MAX_REQUEST = 2 << 20
WINDOW_ENV = "GAIA_BENCH_WINDOW"


def active_window():
    value = os.environ.get(WINDOW_ENV)
    return int(value) if value else None


def with_window(command, window):
    """Set one numeric value on the Linux side, including when WSL launches it."""
    start = command.index("--exec") + 1 if command[0] == "wsl.exe" else 0
    return [
        *command[:start],
        "/usr/bin/env",
        f"{WINDOW_ENV}={window or ''}",
        *command[start:],
    ]


class RequestSizes:
    """Measure each model request without logging text or tool arguments."""

    def __init__(self):
        self.calls = []
        self._systems = set()

    def __call__(self, messages):
        # Measure the actual message text in UTF-8. Serialized message size
        # includes roles, tool calls and observations, not tool definitions
        # or the HTTP envelope. This is distinct from server token counts.
        instructions = [m.get("content") for m in messages if m.get("role") == "system"]
        if any(not isinstance(text, str) for text in instructions):
            raise ValueError("Expected text-only system messages")
        digest = hashlib.sha256(
            json.dumps(instructions, ensure_ascii=False).encode()
        ).hexdigest()
        self._systems.add(digest)
        self.calls.append(
            (
                sum(len(text.encode()) for text in instructions),
                len(
                    json.dumps(
                        messages, ensure_ascii=False, separators=(",", ":")
                    ).encode()
                ),
            )
        )

    def report(self):
        if not self.calls:
            return dict(requests=0)
        return dict(
            requests=len(self.calls),
            first_system_bytes=self.calls[0][0],
            peak_system_bytes=max(s for s, _ in self.calls),
            system_versions=len(self._systems),
            first_message_bytes=self.calls[0][1],
            peak_message_bytes=max(m for _, m in self.calls),
            all_message_bytes=sum(m for _, m in self.calls),
        )


def profile_sizes(home):
    """Count files in this trial only, after the sidecar closes."""
    sizes = {}
    for name in ("memory.db", "memory.db-wal"):
        path = home / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("Expected a regular benchmark database")
        sizes[name] = path.stat().st_size if path.exists() else 0
    return sizes


def step_totals(path):
    """Count truncations for this process. Never copy the log or its text."""
    totals = dict(model_records=0, length_stops=0, limit_errors=0, malformed=0)
    with path.open("rb") as stream:
        for line in stream:
            if not line.startswith(b"step "):
                continue
            _, _, record = line.partition(b" ")
            _, _, record = record.partition(b" ")
            try:
                step = json.loads(record)
            except (ValueError, RecursionError):
                totals["malformed"] += 1
                continue
            if not isinstance(step, dict):
                totals["malformed"] += 1
            elif step.get("kind") == "llm":
                totals["model_records"] += 1
                totals["length_stops"] += int(step.get("finish_reason") == "length")
            elif step.get("kind") == "llm_error":
                totals["limit_errors"] += int(
                    step.get("failure") == "the reply reached its token limit"
                )
    return totals


class LocalModel(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        return

    def do_GET(self):
        if self.path not in ("/v1/models", "/models", "/health", "/v1/health"):
            self.send_error(404)
            return
        entry = dict(id=MODEL, labels=["tool-calling"])
        if window := active_window():
            entry["meta"] = dict(n_ctx=window)
        body = json.dumps(dict(status="ok", data=[entry]))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_POST(self):
        count = int(self.headers.get("Content-Length", "0"))
        if self.path != "/v1/chat/completions" or not 0 < count < MAX_REQUEST:
            self.send_error(400)
            return
        body = json.loads(self.rfile.read(count))
        if body.get("model") != MODEL:
            self.send_error(400)
            return
        if observe := getattr(self.server, "observe", None):
            observe(body["messages"])
        print(json.dumps(body), flush=True)
        status = int(sys.stdin.buffer.readline())
        self.send_response(status)
        self.send_header(
            "Content-Type",
            "text/event-stream" if body.get("stream") else "application/json",
        )
        self.end_headers()
        connected = True
        # Finish reading the response even if the agent cancelled the call.
        while True:
            chunk = sys.stdin.buffer.readline()
            if not chunk:
                raise EOFError("Model bridge disconnected")
            if not chunk.strip():
                break
            if connected:
                try:
                    self.wfile.write(base64.b64decode(chunk))
                except (BrokenPipeError, ConnectionResetError):
                    connected = False


def forward(port, request, pipe):
    body = json.loads(request)
    if body.get("model") != MODEL or not isinstance(body.get("messages"), list):
        raise ValueError("Only local Qwen4 completions can be forwarded")
    with closing(
        http.client.HTTPConnection("127.0.0.1", port, timeout=300)
    ) as connection:
        connection.request(
            "POST",
            "/v1/chat/completions",
            body=request,
            headers={"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        pipe.write(f"{response.status}\n".encode())
        pipe.flush()
        while block := response.read1(8192):
            pipe.write(base64.b64encode(block) + b"\n")
            pipe.flush()
        pipe.write(b"\n")
        pipe.flush()


def launch(port, command):
    server = f"http://127.0.0.1:{port}/v1"
    window = check_model(server, MODEL)
    print(f"Active model window in tokens = {window or 'unreported'}", file=sys.stderr)
    with subprocess.Popen(
        with_window(command, window), stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as child:
        try:
            while message := child.stdout.readline(MAX_REQUEST):
                if not message.endswith(b"\n"):
                    raise RuntimeError("Incomplete or excessive request")
                if check_model(server, MODEL) != window:
                    raise RuntimeError(
                        "The active context window changed during the benchmark"
                    )
                forward(port, message, child.stdin)
            return child.wait(timeout=60)
        except BaseException:
            child.terminate()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--distro", default="Ubuntu")
    parser.add_argument(
        "script",
        choices=[
            "learning_coding.py",
            "learning_projects.py",
            "learning_everyday.py",
            "learning_loaded.py",
        ],
    )
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    # Arguments beyond the script name are Linux paths and options.
    script = Path(__file__).resolve().with_name(args.script)
    cmd = []
    if os.name == "nt":
        from learning_isolation import linux_path

        cmd = [
            "wsl.exe",
            "-d",
            args.distro,
            "--exec",
            "/usr/bin/python3",
            "-u",
            linux_path(script),
        ]
    else:
        cmd = [sys.executable, "-u", str(script)]
    return launch(args.port, [*cmd, *args.arguments])


if __name__ == "__main__":
    sys.exit(main())
