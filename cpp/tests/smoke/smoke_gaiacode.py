#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Smoke test for a built gaiacode binary: every way it can be started.

Unit tests link gaiacode's sources into the test program. This starts the
binary itself, on the platform that built it, against a local model server
that plays a scripted model:

  * ``--version`` and ``--help`` answer, and a run with no model is refused;
  * headless (``-p``): one turn that edits a file and answers, with the
    bundled skills loaded from beside the binary;
  * stdio (``--stdio``): the terminal UI's wire, one query to a final event;
  * sidecar (``--host H --port 0``): the daemon's launch, /health with the
    token, and a refusal without it.

``--modes`` names the modes to run. The script reads ``--help`` and fails when
the binary has a mode ``--modes`` leaves out, or lacks one it names, so a mode
added to gaiacode cannot ship unsmoked and a removed one cannot pass unnoticed.

Usage::

    python cpp/tests/smoke/smoke_gaiacode.py --binary cpp/build/gaiacode --modes headless

Exit code 0 when every check held, 1 when one failed, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional

MODEL = "mock-model"
TOKEN = "smoke-sidecar-token"
#: Mode name -> the flag in --help that says the binary has it.
MODE_FLAGS = {"headless": "--print", "stdio": "--stdio", "sidecar": "--port"}
#: Skills that ship in a `skills` folder beside the binary.
BUNDLED_SKILLS = ("fix-ci", "issue-to-pr", "pr-review")
STEP_TIMEOUT = 120


class SmokeFailure(Exception):
    """One check did not hold; the message says which and shows the evidence."""


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)


# ── the scripted model server ──


class Model(ThreadingHTTPServer):
    """An OpenAI-compatible server that answers from a queue of assistant messages."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.replies: List[dict] = []
        self.requests: List[str] = []
        self.lock = threading.Lock()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/api/v1"

    def script(self, *messages: dict) -> None:
        with self.lock:
            self.replies = list(messages)
            self.requests = []

    def next_reply(self, body: str) -> dict:
        with self.lock:
            self.requests.append(body)
            if self.replies:
                return self.replies.pop(0)
        return say("The script has no more replies.")


def say(text: str) -> dict:
    return {"role": "assistant", "content": text}


def call_tool(name: str, arguments: dict) -> dict:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ],
    }


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:  # quiet: failures print what they need
        pass

    def _send(self, payload: bytes, content_type: str = "application/json") -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _json(self, value: dict) -> None:
        self._send(json.dumps(value).encode("utf-8"))

    def do_GET(self) -> None:
        if self.path.endswith("/health"):
            loaded = [{"model_name": MODEL, "recipe_options": {"ctx_size": 16384}}]
            self._json({"status": "ok", "all_models_loaded": loaded})
        elif self.path.endswith("/models"):
            self._json({"data": [{"id": MODEL}]})
        else:
            self._json({})

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode(
            "utf-8", "replace"
        )
        if not self.path.endswith("/chat/completions"):
            self._json({"status": "ok"})
            return
        message = self.server.next_reply(body)  # type: ignore[attr-defined]
        usage = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
        try:
            streamed = bool(json.loads(body).get("stream"))
        except ValueError:
            streamed = False
        if not streamed:
            self._json({"choices": [{"message": message}], "usage": usage})
            return
        delta = {k: v for k, v in message.items() if v is not None}
        for index, tool_call in enumerate(delta.get("tool_calls", [])):
            tool_call["index"] = index
        events = [
            {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": usage,
            },
        ]
        stream = (
            "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
        )
        self._send(stream.encode("utf-8"), "text/event-stream")


# ── running the binary ──


def base_env(home: Path) -> Dict[str, str]:
    """This machine's environment, minus anything that names a model or a server."""
    env = dict(os.environ)
    for name in (
        "GAIA_MODEL_ID",
        "GAIA_BASE_URL",
        "LEMONADE_BASE_URL",
        "LEMONADE_API_KEY",
    ):
        env.pop(name, None)
    env["GAIA_HOME"] = str(home)
    env["GAIA_MEMORY_DISABLED"] = "1"
    return env


def run(
    binary: Path, args: List[str], cwd: Path, env: Dict[str, str]
) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            [str(binary), *args],
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=STEP_TIMEOUT,
        )
    except subprocess.TimeoutExpired as e:
        raise SmokeFailure(
            f"gaiacode {' '.join(args)} did not exit within {STEP_TIMEOUT}s.\n"
            f"stdout: {e.stdout}\nstderr: {e.stderr}"
        ) from e


def shown(result: subprocess.CompletedProcess) -> str:
    return f"exit {result.returncode}\nstdout: {result.stdout}\nstderr: {result.stderr}"


def advertised_modes(help_text: str) -> List[str]:
    return [mode for mode, flag in MODE_FLAGS.items() if flag in help_text]


def check_basics(
    binary: Path, work: Path, env: Dict[str, str], version: str, modes: List[str]
) -> None:
    result = run(binary, ["--version"], work, env)
    check(result.returncode == 0, f"--version failed: {shown(result)}")
    got = result.stdout.strip()
    if version:
        check(
            got == f"gaiacode {version}",
            f"--version printed {got!r}, expected 'gaiacode {version}'",
        )
    else:
        check(
            re.fullmatch(r"gaiacode \d+\.\d+\S*", got) is not None,
            f"--version printed {got!r}, expected 'gaiacode <version>'",
        )

    result = run(binary, ["--help"], work, env)
    check(result.returncode == 0, f"--help failed: {shown(result)}")
    has = advertised_modes(result.stdout)
    unsmoked = sorted(set(has) - set(modes))
    check(
        not unsmoked,
        f"gaiacode --help offers {unsmoked}, which --modes {','.join(modes)} does not run. "
        "Add them to --modes where this script is called "
        "(.github/workflows/build_cpp.yml and build_agents.yml).",
    )
    missing = sorted(set(modes) - set(has))
    check(
        not missing,
        f"--modes asks for {missing}, which gaiacode --help does not offer:\n{result.stdout}",
    )

    result = run(binary, ["-p", "hi"], work, env)
    check(
        result.returncode == 2 and "no model" in result.stderr.lower(),
        f"a run with no model must be refused with exit 2 and a reason: {shown(result)}",
    )


def check_headless(binary: Path, work: Path, env: Dict[str, str], model: Model) -> None:
    note = work / "notes.txt"
    note.write_text("status: draft\n", encoding="utf-8")
    edit = {"path": "notes.txt", "old_string": "draft", "new_string": "final"}
    model.script(call_tool("file_edit", edit), say("Marked the notes final."))
    result = run(
        binary,
        [
            "-p",
            "mark the notes final",
            "--model",
            MODEL,
            "--base-url",
            model.base_url,
            "--native-tools",
            "always",
            "--output-format",
            "json",
            "--dangerously-skip-permissions",
        ],
        work,
        env,
    )
    check(result.returncode == 0, f"the headless run failed: {shown(result)}")
    try:
        record = json.loads(result.stdout)
    except ValueError as e:
        raise SmokeFailure(
            f"the headless run did not print one JSON record: {shown(result)}"
        ) from e
    check(
        record.get("result") == "Marked the notes final.",
        f"unexpected answer: {record}",
    )
    check(
        note.read_text(encoding="utf-8") == "status: final\n",
        f"the edit did not land: {note.read_text(encoding='utf-8')!r}",
    )
    check(
        len(model.requests) == 2,
        f"expected 2 model calls, the server saw {len(model.requests)}",
    )
    first = model.requests[0]
    for skill in BUNDLED_SKILLS:
        check(
            skill in first,
            f"the bundled skill {skill!r} was not offered to the model: the `skills` folder "
            f"must sit beside {binary}",
        )
    check('"run_checks"' in first, "the run_checks tool was not offered to the model")


def read_events(process: subprocess.Popen, until: str, sink: List[dict]) -> None:
    assert process.stdout is not None
    for line in process.stdout:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        sink.append(event)
        if event.get("type") in (until, "error"):
            return


def check_stdio(binary: Path, work: Path, env: Dict[str, str], model: Model) -> None:
    model.script(say("Hello from the smoke model."))
    process = subprocess.Popen(
        [str(binary), "--stdio", "--model", MODEL, "--base-url", model.base_url],
        cwd=str(work),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    events: List[dict] = []
    try:
        assert process.stdin is not None
        process.stdin.write(json.dumps({"gaia_query": "say hello"}) + "\n")
        process.stdin.flush()
        reader = threading.Thread(
            target=read_events, args=(process, "final", events), daemon=True
        )
        reader.start()
        reader.join(STEP_TIMEOUT)
        finals = [e for e in events if e.get("type") == "final"]
        check(
            len(finals) == 1
            and "Hello from the smoke model." in str(finals[0].get("answer")),
            f"--stdio did not answer the query with a final event within {STEP_TIMEOUT}s. Events: {events}",
        )
        process.stdin.close()
        try:
            code = process.wait(30)
        except subprocess.TimeoutExpired as e:
            raise SmokeFailure("--stdio did not exit when its stdin closed") from e
        check(code == 0, f"--stdio exited {code} after its stdin closed")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(10)


def http_status(url: str, token: Optional[str]) -> int:
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as e:
        return e.code


def check_sidecar(binary: Path, work: Path, env: Dict[str, str], model: Model) -> None:
    env = dict(
        env,
        GAIA_GAIA_SIDECAR_TOKEN=TOKEN,
        LEMONADE_BASE_URL=model.base_url,
        GAIA_MODEL_ID=MODEL,
    )
    log = work / "sidecar.stderr"
    with log.open("w", encoding="utf-8") as stderr:
        process = subprocess.Popen(
            [str(binary), "--host", "127.0.0.1", "--port", "0"],
            cwd=str(work),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
        )
    try:
        ready = re.compile(r"on http://127\.0\.0\.1:(\d+)\r?\n")
        port = None
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and process.poll() is None and port is None:
            match = ready.search(log.read_text(encoding="utf-8", errors="replace"))
            port = int(match.group(1)) if match else None
            time.sleep(0.05)
        check(
            port is not None,
            f"the sidecar never printed its ready line (exit {process.poll()}). stderr:\n"
            + log.read_text(encoding="utf-8", errors="replace"),
        )
        url = f"http://127.0.0.1:{port}/health"
        status = None
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and status != 200:
            try:
                status = http_status(url, TOKEN)
            except (urllib.error.URLError, ConnectionError):
                time.sleep(0.1)
        check(
            status == 200, f"GET /health with the token answered {status}, expected 200"
        )
        refused = http_status(f"http://127.0.0.1:{port}/v1/gaia/init", None)
        check(
            refused in (401, 403),
            f"a request with no token answered {refused}, expected 401",
        )
    finally:
        process.terminate()
        try:
            process.wait(15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(10)


CHECKS = {"headless": check_headless, "stdio": check_stdio, "sidecar": check_sidecar}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--binary", required=True, help="the gaiacode program to test")
    parser.add_argument(
        "--modes",
        required=True,
        help="comma-separated modes to run: " + ", ".join(MODE_FLAGS),
    )
    parser.add_argument(
        "--version", default="", help="the exact version --version must print"
    )
    args = parser.parse_args(argv)

    binary = Path(args.binary).resolve()
    if not binary.is_file():
        print(f"error: no gaiacode binary at {binary}", file=sys.stderr)
        return 2
    modes = [m for m in args.modes.split(",") if m]
    unknown = sorted(set(modes) - set(MODE_FLAGS))
    if unknown or "headless" not in modes:
        print(
            f"error: --modes takes {', '.join(MODE_FLAGS)} and must include headless; got {args.modes!r}",
            file=sys.stderr,
        )
        return 2

    model = Model()
    failures = 0
    with tempfile.TemporaryDirectory(prefix="gaiacode-smoke-") as tmp:
        root = Path(tmp)
        env = base_env(root / "home")
        steps = [
            (
                "version, help, no model",
                lambda w: check_basics(binary, w, env, args.version, modes),
            )
        ]
        steps += [(m, lambda w, m=m: CHECKS[m](binary, w, env, model)) for m in modes]
        for index, (name, step) in enumerate(steps):
            work = root / f"work{index}"
            work.mkdir()
            try:
                step(work)
                print(f"ok    {name}")
            except SmokeFailure as failure:
                failures += 1
                print(f"FAIL  {name}\n{failure}")
    model.shutdown()
    print(
        f"gaiacode smoke: {len(steps) - failures} of {len(steps)} checks passed ({binary})"
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
