#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Corner cases for the gaiacpp binary: messy files, odd settings, small windows.

``chaos_gaiacpp.py`` breaks the model server. This breaks everything around it: a
file bigger than the context window, names in every alphabet, a file another
program holds, a folder that contains itself, a command that waits for input, a
damaged settings file, two runs on one profile. The model is scripted, so each
case asks the real binary for the same steps every time and needs no GPU.

Usage::

    python cpp/tests/chaos/corner_gaiacpp.py --binary cpp/build/gaiacpp
    python cpp/tests/chaos/corner_gaiacpp.py --binary ... --case locked_file

Exit code 0 when every case held, 1 otherwise. The same cases with a real model
are the ``corner`` tasks in ``eval/tasks/tasks.json``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from chaos_gaiacpp import (
    CRASH_MARKERS,
    MAX_RSS_MB,
    MODEL,
    Handler,
    QuietServer,
    _call,
    _message,
)

WINDOW = 16384
#: Characters one request may hold at WINDOW tokens; plain text runs near 4 a token.
MAX_REQUEST_CHARS = WINDOW * 4
CASES: dict[str, Callable[["Case"], None]] = {}


def case(fn):
    CASES[fn.__name__] = fn
    return fn


class Case:
    """One folder, one profile and one scripted model; ``broken`` collects what failed."""

    def __init__(self, binary: str, timeout: int):
        self.binary, self.timeout = binary, timeout
        self.root = Path(tempfile.mkdtemp(prefix="gaiacpp-corner-"))
        self.work, self.home = self.root / "work", self.root / "home"
        self.work.mkdir()
        self.home.mkdir()
        self.broken: list[str] = []

    def check(self, ok, what: str) -> None:
        if not ok:
            self.broken.append(what)

    def write(self, name: str, data) -> Path:
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return path

    def run(self, *steps, prompt="Do the task.", flags=(), stdin=None, kill_after=None):
        """Run the binary; each step is a (tool, arguments) pair or a function that returns one.

        Returns the final record (``{}`` when there is none), every request the model
        got, and the result of each step.
        """
        return self.start(*steps, prompt=prompt, flags=flags, stdin=stdin)(kill_after)

    def start(self, *steps, prompt="Do the task.", flags=(), stdin=None):
        requests: list[dict] = []
        lock = threading.Lock()
        served = [0]

        class Scripted(Handler):
            def do_GET(self):
                if not self.path.endswith("/health"):
                    return super().do_GET()
                options = {"ctx_size": WINDOW, "llamacpp_args": "--parallel 1"}
                loaded = {
                    "model_name": MODEL,
                    "type": "llm",
                    "recipe": "llamacpp",
                    "recipe_options": options,
                }
                return self._json(
                    200,
                    {
                        "status": "ok",
                        "model_loaded": MODEL,
                        "all_models_loaded": [loaded],
                    },
                )

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if not self.path.endswith("/chat/completions"):
                    return self._json(200, {"status": "ok"})
                try:
                    request = json.loads(raw.decode("utf-8"))
                except ValueError as e:
                    requests.append({"invalid": str(e)})
                    return self._json(
                        400, {"error": {"message": "request is not valid JSON"}}
                    )
                if len(json.dumps(request, ensure_ascii=False)) > MAX_REQUEST_CHARS:
                    return self._json(400, _too_long(len(raw) // 4))
                self.stream = bool(request.get("stream"))
                with lock:
                    requests.append(request)
                    # A request without tools is one of GAIA's own side questions.
                    n = served[0]
                    if request.get("tools"):
                        served[0] += 1
                if not request.get("tools") or n >= len(steps):
                    return self._json(200, _message("The task is done."))
                step = steps[n]() if callable(steps[n]) else steps[n]
                call = _call(f"step{n}", step[0], step[1])
                return self._json(200, _message(None, [call]))

        server = QuietServer(("127.0.0.1", 0), Scripted)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("GAIA_", "LEMONADE_"))
        }
        env.update(GAIA_HOME=str(self.home), GAIA_CONFIG_DIR=str(self.home))
        env["GAIA_MEMORY_DB"] = str(self.home / "memory.db")
        cmd = [self.binary, "-p", *([prompt] if prompt is not None else [])]
        cmd += ["-m", MODEL, "--output-format", "json", "--no-web", "--no-skills"]
        cmd += ["--base-url", f"http://127.0.0.1:{server.server_address[1]}/api/v1"]
        cmd += ["--allow-dir", str(self.work), "--max-steps", "20", *flags]
        proc = subprocess.Popen(
            cmd,
            cwd=self.work,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        def finish(kill_after=None):
            limit = kill_after or self.timeout
            try:
                out, err = proc.communicate(
                    (stdin or "").encode("utf-8"), timeout=limit
                )
            except subprocess.TimeoutExpired:
                proc.kill()
                out, err = proc.communicate()
                if not kill_after:
                    self.broken.append(f"no exit within {limit}s (hang)")
            finally:
                server.shutdown()
                server.server_close()
            record = {}
            if not kill_after:
                record = self._judge(proc.returncode, out, err, requests)
            return record, requests, _results(requests, len(steps))

        return finish

    def _judge(self, code, out: bytes, err: bytes, requests: list[dict]) -> dict:
        """The rules every case keeps, whatever it is about."""
        errors = err.decode("utf-8", "replace")
        self.check(code in (0, 1, 2), f"exit code {code}: crashed or was killed")
        for marker in CRASH_MARKERS:
            self.check(marker not in errors, f"stderr shows '{marker}'")
        for request in requests:
            self.check(
                "invalid" not in request, f"sent invalid JSON: {request.get('invalid')}"
            )
        lines = [ln for ln in out.decode("utf-8", "replace").splitlines() if ln.strip()]
        try:
            record = json.loads(lines[-1]) if lines else {}
        except ValueError:
            record = {}
        record["stderr"] = errors
        said = str(record.get("result") or "") + errors
        self.check(said.strip(), "ended without telling the user anything")
        rss = record.get("peak_rss_mb") or 0
        self.check(
            rss <= MAX_RSS_MB, f"peak memory {rss} MB, over the {MAX_RSS_MB} MB bound"
        )
        return record


def _too_long(tokens: int) -> dict:
    """What llama.cpp answers a request that does not fit."""
    said = f"request ({tokens} tokens) exceeds the available context size ({WINDOW} tokens)"
    detail = {"code": 400, "message": said, "type": "exceed_context_size_error"}
    return {"error": {**detail, "n_prompt_tokens": tokens, "n_ctx": WINDOW}}


def _results(requests: list[dict], steps: int) -> list[str]:
    """What the model was told each step returned, as first sent."""
    found: dict[str, str] = {}
    for request in requests:
        for message in request.get("messages", []):
            if message.get("role") == "tool":
                found.setdefault(
                    str(message.get("tool_call_id")), str(message.get("content"))
                )
    return [found.get(f"step{n}", "") for n in range(steps)]


# ---- files ----
@case
def file_bigger_than_the_window(c: Case) -> None:
    lines = [f"line {i} the pump reads {i * 7 % 1000} today" for i in range(60_000)]
    lines[30_000] = "SECRET violet-otter-92"
    c.write("big.log", "\n".join(lines))
    reads = [("file_read", {"path": "big.log", "start_line": n}) for n in (1, 400, 800)]
    search = ("file_search", {"pattern": "*", "content_pattern": "SECRET"})
    record, _, got = c.run(*reads, search, flags=("--no-memory",))
    c.check(record.get("status") == "success", "three pages overflowed the window")
    c.check("line 0 " in got[0], "the first page did not start at the beginning")
    c.check("line 800 " in got[2], "a later page came back as something else")
    c.check("violet-otter-92" in got[3], "a search of the big file missed the line")


@case
def argument_the_tool_does_not_have(c: Case) -> None:
    c.write("notes.txt", "\n".join(f"line {i}" for i in range(2000)))
    step = ("file_read", {"path": "notes.txt", "offset": 900})
    _, _, got = c.run(step, flags=("--no-memory",))
    c.check("unexpected argument" in got[0], "an unknown argument was dropped silently")
    c.check("start_line" in got[0], "the model was not told which arguments exist")


@case
def one_endless_line(c: Case) -> None:
    c.write("data.json", json.dumps({f"key{i}": i * 1.5 for i in range(150_000)}))
    _, _, got = c.run(("file_read", {"path": "data.json"}), flags=("--no-memory",))
    c.check("key0" in got[0], "a file of one long line came back empty")


@case
def names_in_every_alphabet(c: Case) -> None:
    names = ["it's & (final) 100%.txt", "مذكرة.txt", "日本語 メモ.txt", "🚀 plan.txt"]
    for i, name in enumerate(names):
        c.write(name, f"word-{i}")
    steps = [("file_read", {"path": name}) for name in names]
    _, _, got = c.run(*steps, flags=("--no-memory",))
    for i, name in enumerate(names):
        c.check(f"word-{i}" in got[i], f"could not read {name!r}: {got[i][:160]!r}")


@case
def empty_binary_and_utf16_files(c: Case) -> None:
    c.write("empty.txt", "")
    c.write("blob.txt", bytes(range(256)) * 40)
    c.write("wide.txt", "the word is tangerine\r\n".encode("utf-16"))
    names = ("empty.txt", "blob.txt", "wide.txt")
    steps = [("file_read", {"path": n}) for n in names]
    _, _, got = c.run(*steps, flags=("--no-memory",))
    c.check(got[0], "reading an empty file gave the model nothing at all")
    c.check("tangerine" in got[2], f"a UTF-16 file was not decoded: {got[2][:160]!r}")


@case
def locked_file(c: Case) -> None:
    path = c.write("busy.txt", "only-inside")
    if os.name == "nt":
        import ctypes  # pylint: disable=import-outside-toplevel

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.restype = ctypes.c_void_p
        # Generic read, shared with nobody, open existing.
        held = kernel.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)

        def release():
            kernel.CloseHandle(ctypes.c_void_p(held))

    else:
        path.chmod(0)

        def release():
            path.chmod(0o600)

        if os.access(path, os.R_OK):
            return release()  # root reads anything
    try:
        _, _, got = c.run(("file_read", {"path": "busy.txt"}), flags=("--no-memory",))
    finally:
        release()
    c.check(got[0] and "only-inside" not in got[0], "a locked file gave no error")


@case
def file_deleted_before_the_edit(c: Case) -> None:
    path = c.write("plan.txt", "owner: Ana\n")

    def edit():
        path.unlink()
        return (
            "file_edit",
            {"path": "plan.txt", "old_string": "Ana", "new_string": "Bo"},
        )

    _, _, got = c.run(("file_read", {"path": "plan.txt"}), edit, flags=("--no-memory",))
    c.check(got[1], "an edit of a deleted file said nothing")
    c.check(not path.exists(), "a file the user deleted came back")


@case
def folder_that_contains_itself(c: Case) -> None:
    c.write("a/real.txt", "needle-in-loop")
    loop = c.work / "a" / "loop"
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(loop), str(c.work)],
            capture_output=True,
            check=True,
            timeout=30,
        )
    else:
        loop.symlink_to(c.work, target_is_directory=True)
    try:
        step = ("file_search", {"pattern": "*", "content_pattern": "needle-in-loop"})
        _, _, got = c.run(step, flags=("--no-memory",))
    finally:
        os.rmdir(loop) if os.name == "nt" else loop.unlink()
    c.check(got[0].count("real.txt") == 1, f"one file, found as: {got[0][:160]!r}")


# ---- commands ----
@case
def command_that_waits_for_input(c: Case) -> None:
    step = ("bash_execute", {"command": "read -r name; echo hello $name"})
    started = time.time()
    _, _, got = c.run(step, flags=("--no-memory",))
    c.check("hello" in got[0], f"the command did not run: {got[0][:160]!r}")
    c.check(time.time() - started < 60, "a command waiting for input held the run")


@case
def command_that_never_ends(c: Case) -> None:
    step = ("bash_execute", {"command": "while true; do sleep 1; done"})
    started = time.time()
    c.run(step, flags=("--no-memory", "--time-limit", "20"))
    took = time.time() - started
    c.check(10 < took < 60, f"--time-limit 20 ended the run after {took:.0f}s")


@case
def output_bigger_than_gaia_keeps(c: Case) -> None:
    # The needle sits in the middle, which GAIA drops.
    command = "seq 1 200000; echo needle-in-the-middle; seq 200001 400000"
    _, _, got = c.run(("bash_execute", {"command": command}), flags=("--no-memory",))
    c.check(got and "needle" not in got[0], "the case no longer drops the middle")
    c.check(
        got and "the middle was dropped" in got[0] and "saved whole" not in got[0],
        "a cut output was presented as the whole one",
    )


# ---- settings and profile ----
@case
def damaged_settings(c: Case) -> None:
    settings = c.home / "config.json"
    settings.write_text('{"default_model": ', encoding="utf-8")
    record, _, _ = c.run()
    said = str(record.get("result")) + record["stderr"]
    c.check("config.json" in said, "a damaged config.json was not named")
    c.check(
        settings.read_text(encoding="utf-8") == '{"default_model": ',
        "the damaged settings were overwritten",
    )


@case
def damaged_memory(c: Case) -> None:
    damaged = b"not a database" * 400
    (c.home / "memory.db").write_bytes(damaged)
    c.run()
    kept = any(
        p.is_file() and p.read_bytes() == damaged for p in c.home.rglob("memory*")
    )
    c.check(kept, "the damaged memory file was lost")


@case
def two_runs_on_one_profile(c: Case) -> None:
    step = ("bash_execute", {"command": "echo hello"})
    runs = [c.start(step, step, step) for _ in range(3)]
    for finish in runs:
        record, _, _ = finish()
        c.check(
            record.get("status") == "success",
            f"ended {str(record.get('result'))[:160]!r}",
        )


@case
def killed_run_does_not_block_the_next(c: Case) -> None:
    c.run(("bash_execute", {"command": "sleep 8"}), kill_after=4)
    record, _, _ = c.run(("bash_execute", {"command": "echo hello"}))
    c.check(
        record.get("status") == "success", f"ended {str(record.get('result'))[:160]!r}"
    )


# ---- prompts ----
@case
def prompt_bigger_than_the_window(c: Case) -> None:
    text = "Summarize this.\n" + "the pump and the valve were checked again\n" * 9000
    record, _, _ = c.run(prompt=None, stdin=text, flags=("--no-memory",))
    c.check(record.get("status") != "success", "answered a prompt it could not hold")


@case
def prompt_of_odd_characters(c: Case) -> None:
    text = 'Say \u202eabc\u202c e\u0301 👩‍👩‍👧 \u200b "q" \\ %PATH% $HOME `x`'
    _, requests, _ = c.run(prompt=text, flags=("--no-memory",))
    sent = json.dumps(requests, ensure_ascii=False)
    c.check(
        "👩‍👩‍👧" in sent, "the prompt's characters changed on the way to the model"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--binary", required=True, help="path to gaiacpp")
    ap.add_argument("--case", choices=sorted(CASES), help="run one case")
    ap.add_argument("--timeout", type=int, default=120, help="seconds one run may take")
    args = ap.parse_args(argv)
    binary = Path(args.binary).resolve()
    if not binary.is_file():
        print(f"error: no gaiacpp binary at {binary}; build it first", file=sys.stderr)
        return 2
    # A Windows runner's console can't print every file name used here.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    failed = 0
    for name in [args.case] if args.case else CASES:
        c = Case(str(binary), args.timeout)
        started = time.time()
        try:
            CASES[name](c)
        except Exception as e:  # pylint: disable=broad-except
            c.broken.append(f"the case itself failed: {type(e).__name__}: {e}")
        finally:
            shutil.rmtree(c.root, ignore_errors=True)
        failed += bool(c.broken)
        print(
            f"{'FAIL' if c.broken else 'ok  '} {name} ({time.time() - started:.1f}s)",
            flush=True,
        )
        for line in dict.fromkeys(c.broken):
            print(f"    {line}")
    print(f"{failed} of {1 if args.case else len(CASES)} corner cases failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
