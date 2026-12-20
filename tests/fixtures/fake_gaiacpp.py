# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A stand-in gaiacpp for the client's unit tests: it speaks the protocol and misbehaves on request.

``FAKE_GAIACPP_MODE`` picks the behaviour; ``launcher()`` writes a file the
client can start as if it were the binary. The real binary is exercised by
``tests/integration/test_gaiacpp_client.py``.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path


def launcher(folder: Path) -> Path:
    """A file in *folder* that runs this script with the arguments it is given."""
    script = Path(__file__).resolve()
    if sys.platform == "win32":
        path = folder / "gaiacpp.cmd"
        path.write_text(
            f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8"
        )
    else:
        path = folder / "gaiacpp"
        path.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8"
        )
        path.chmod(0o755)
    return path


def _out(obj) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def _print_mode(mode: str, argv: list) -> int:
    if mode == "usage":
        sys.stderr.write("gaiacpp: unknown option --nope\n")
        return 2
    if mode == "garbage":
        print("this is not a record")
        return 0
    if mode == "two_lines":
        _out({"status": "success", "result": "a"})
        _out({"status": "success", "result": "b"})
        return 0
    if mode == "sleep":
        time.sleep(60)
        return 0
    if mode == "crash":
        sys.stderr.write("Segmentation fault\n")
        return 139
    if mode == "failed":
        _out(
            {
                "status": "error",
                "is_error": True,
                "error_kind": "model_unreachable",
                "result": "The model server did not answer.",
                "model": "m",
            }
        )
        return 1
    _out(
        {
            "status": "success",
            "is_error": False,
            "error_kind": None,
            "result": "argv=" + json.dumps(argv),
            "model": "m",
        }
    )
    return 0


def _stdio_mode(mode: str) -> int:
    if mode == "bad_start":
        _out({"type": "final"})
        return 0
    if mode == "error_start":
        _out({"type": "error", "detail": "gaiacpp could not start: no model"})
        return 1
    if mode == "silent_start":
        time.sleep(60)
        return 0
    if mode == "die_at_start":
        sys.stderr.write("fatal: boom\n")
        return 3
    _out({"type": "status", "message": "", "model_id": "fake-model"})

    decisions: "list[dict]" = []
    cancelled = threading.Event()
    queries: "list[str]" = []
    arrived = threading.Condition()
    closed = threading.Event()

    def read() -> None:
        for raw in sys.stdin.buffer:
            line = raw.decode("utf-8").strip()
            if not line:
                continue
            msg = json.loads(line)
            with arrived:
                if "gaia_control" in msg:
                    if msg["gaia_control"] == "cancel":
                        cancelled.set()
                    elif msg["gaia_control"] == "tool_decision":
                        decisions.append(msg)
                else:
                    queries.append(msg["gaia_query"])
                arrived.notify_all()
        closed.set()
        with arrived:
            arrived.notify_all()

    threading.Thread(target=read, daemon=True).start()

    while True:
        with arrived:
            while not queries and not closed.is_set():
                arrived.wait(0.1)
            if not queries:
                return 0
            query = queries.pop(0)
        cancelled.clear()
        if mode == "die":
            _out({"type": "status", "message": "Thinking"})
            sys.stderr.write("fatal: the model fell over\n")
            sys.stderr.flush()
            os._exit(7)
        if mode == "garbage":
            sys.stdout.write("not json at all\n")
            sys.stdout.flush()
            time.sleep(60)
        if mode in ("confirm", "device_login"):
            _out(
                {
                    "type": "needs_confirmation",
                    "confirm_id": "c-1",
                    "action": "sign_in_cli" if mode == "device_login" else "file_write",
                    "summary": "Write hello.txt",
                }
            )
            with arrived:
                while not decisions:
                    arrived.wait(0.1)
                got = decisions.pop(0)
            if mode == "device_login" and got["decision"] == "allow":
                _out(
                    {
                        "type": "status",
                        "phase": "device_login",
                        "message": "Enter TEST-1234",
                    }
                )
            _out(
                {
                    "type": "final",
                    "answer": f"{got['decision']}:{got['confirm_id']}",
                    "usage": {"steps": 1},
                }
            )
            continue
        if mode in ("hang", "deaf"):
            _out({"type": "status", "message": "Thinking"})
            while not (cancelled.is_set() and mode == "hang"):
                time.sleep(0.05)
            _out({"type": "final", "answer": ""})
            continue
        if mode == "error_turn":
            _out({"type": "error", "detail": "The model server did not answer."})
            continue
        _out({"type": "token", "delta": "echo: "})
        _out({"type": "final", "answer": f"echo: {query}", "usage": {"steps": 1}})


def main() -> int:
    mode = os.environ.get("FAKE_GAIACPP_MODE", "")
    argv = sys.argv[1:]
    if "--stdio" in argv:
        return _stdio_mode(mode)
    return _print_mode(mode, argv)


if __name__ == "__main__":
    sys.exit(main())
