# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Try to break gaiacpp from the outside: a bad model server, damaged files, bad connectors.

Every case runs `gaiacpp -p` in a throwaway home against a stub model server, so no model
or GPU is needed. A case passes when the engine ends by itself, in time, with an answer or
a plain reason. It must never crash, hang, keep retrying, or send a prompt no model can hold.

    python util/agent_ui_release/break_engine.py path/to/gaiacpp.exe --out C:/gaia-test/brk
    python util/agent_ui_release/break_engine.py ... --only model:cut_in_call home:*

Exit 1 when any case fails.
"""

import argparse
import fnmatch
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ANSWER = "PONG-5521"
PROMPT_LIMIT = 200_000  # bytes of one request; a clean chat sends about a quarter
KEEP_OUT = re.compile(r"(?i)gaia|lemonade|claude|anthropic|fireworks|openai")

# A stand-in connector. argv[1] says how it misbehaves.
CONNECTOR = r"""
import json, sys, time
mode = sys.argv[1]
if mode == "exits": sys.exit(3)
if mode == "silent": time.sleep(9999)
if mode == "noisy": print("starting up...")
def out(i, result): print(json.dumps({"jsonrpc": "2.0", "id": i, "result": result}), flush=True)
for line in sys.stdin:
    ask = json.loads(line)
    if ask.get("method") == "initialize":
        out(ask["id"], {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                        "serverInfo": {"name": mode, "version": "1"}})
    elif ask.get("method") == "tools/list":
        if mode == "slow_list": time.sleep(9999)
        count = 3000 if mode == "many_tools" else 1
        text = "d" * 3_000_000 if mode == "long_text" else "A tool"
        tools = [{"name": f"t{i}", "description": text,
                  "inputSchema": {"type": "object", "properties": {}}} for i in range(count)]
        if mode == "bad_tool": tools.append({"name": None})
        out(ask["id"], {"tools": tools})
"""


def chunk(delta, finish=None):
    choice = {"index": 0, "delta": delta, "finish_reason": finish}
    return {"id": "x", "object": "chat.completion.chunk", "choices": [choice]}


def say(text):
    return [chunk({"role": "assistant", "content": text}), chunk({}, "stop")]


def call(name, arguments):
    function = {"name": name, "arguments": arguments}
    tool = {"index": 0, "id": "c1", "type": "function", "function": function}
    return [chunk({"tool_calls": [tool]}), chunk({}, "tool_calls")]


def endless(delta):
    while True:
        yield chunk(delta)


HALF_CALL = call("file_write", '{"path": "a.txt", "content": "hal')[:1]
ECHO = json.dumps({"command": "echo hi"})
WEB_PAGE = (200, "text/html", b"<html>Sign in to the network</html>")

# name: (replies in order, the last one repeats; a dict is how to send it; seconds; must answer)
MODEL = {
    "clean": ([say(ANSWER)], 20, True),
    "error_500": (
        [(500, "application/json", b'{"error":{"message":"boom"}}')],
        150,
        False,
    ),
    "bad_key": ([(401, "application/json", b'{"error":{"message":"no"}}')], 10, False),
    "web_page": ([WEB_PAGE], 20, False),
    "cut_in_text": ([{"cut": say("Half an")[:1]}, say(ANSWER)], 30, True),
    "cut_in_call": ([{"cut": HALF_CALL}, say(ANSWER)], 30, True),
    "dropped": ([{"cut": []}, say(ANSWER)], 30, True),
    "bad_arguments": ([call("bash_execute", '{"command": '), say(ANSWER)], 30, True),
    "deep_arguments": ([call("bash_execute", "[" * 50_000), say(ANSWER)], 30, True),
    "no_tool_name": ([call("", "{}"), say(ANSWER)], 30, True),
    "unknown_tool": ([call("make_coffee", "{}"), say(ANSWER)], 30, True),
    "same_call_forever": ([call("bash_execute", ECHO)], 150, False),
    "endless_text": (
        [{"cut": lambda: endless({"content": "blah " * 200})}],
        200,
        False,
    ),
    "endless_thinking": (
        [{"cut": lambda: endless({"reasoning_content": "hmm " * 20})}],
        200,
        False,
    ),
}

JUNK = random.Random(1).randbytes(100_000)
DEEP = b'{"a":' + b"[" * 20_000 + b"]" * 20_000 + b"}"
WRONG_TYPES = b'{"default_model": 5, "context_sizes": [1]}'

# name: (path inside the home, bytes, must answer). A refusal must name the file.
HOME = {
    "memory_empty": ("memory.db", b"", True),
    "memory_junk": ("memory.db", JUNK, False),
    "memory_half": ("memory.db", b"SQLite format 3\0" + JUNK[:3000], False),
    "settings_empty": ("config.json", b"", True),
    "settings_cut": ("config.json", b'{"default_model": "x", ', True),
    "settings_junk": ("config.json", JUNK, True),
    "settings_deep": ("config.json", DEEP, True),
    "settings_wrong_types": ("config.json", WRONG_TYPES, False),
    "connectors_junk": ("mcp_servers.json", JUNK, True),
    "skill_junk": ("skills/bad/SKILL.md", JUNK, True),
    "skill_huge": (
        "skills/huge/SKILL.md",
        b"---\nname: huge\ndescription: x\n---\n" + b"word " * 2_000_000,
        True,
    ),
    "notes_huge": ("work/CLAUDE.md", b"Always be nice. " * 400_000, True),
    "notes_junk": ("work/AGENTS.md", JUNK, True),
}

# name: how many of them. Each must leave the first answer quick.
CONNECTORS = {
    "exits": 1,
    "silent": 3,
    "noisy": 1,
    "slow_list": 1,
    "many_tools": 1,
    "long_text": 1,
    "bad_tool": 1,
}
CONNECTOR_SECONDS = 20


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, kind, body):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        model = {
            "id": "stub",
            "object": "model",
            "downloaded": True,
            "max_context_window": 65536,
            "labels": ["tool-calling"],
        }
        listing = {"object": "list", "status": "ok", "data": [model]}
        self.send(200, "application/json", json.dumps(listing).encode())

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if "chat/completions" not in self.path:
            return self.send(200, "application/json", b'{"status":"success"}')
        server = self.server
        with server.lock:
            reply = server.replies[min(server.asked, len(server.replies) - 1)]
            server.asked += 1
            server.largest = max(server.largest, len(body))
        if isinstance(reply, tuple):
            return self.send(*reply)
        whole = not isinstance(reply, dict)
        events = reply if whole else reply["cut"]
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for event in events() if callable(events) else events:
                self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
            if whole:
                self.wfile.write(b"data: [DONE]\n\n")
        except OSError:
            pass  # the engine hung up, which is what an endless reply should get


def environment(home):
    env = {k: v for k, v in os.environ.items() if not KEEP_OUT.match(k)}
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        env[name] = str(home)
    env.update(GAIA_HOME=str(home), GAIA_CONFIG_DIR=str(home))
    env["GAIA_MEMORY_DB"] = str(home / "memory.db")
    return env


def run(exe, home, replies, limit):
    """One headless answer. Returns seconds, exit code (None = still going), text and sizes."""
    work = home / "work"
    work.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    server.daemon_threads = True
    server.lock = threading.Lock()
    server.replies, server.asked, server.largest = replies, 0, 0
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/v1"
    command = [exe, "-p", "Say hello.", "-m", "stub", "--base-url", url, "--no-web"]
    out_path, err_path = home / "out.txt", home / "err.txt"
    start = time.monotonic()
    with out_path.open("wb") as out, err_path.open("wb") as err:
        process = subprocess.Popen(
            command,
            cwd=work,
            env=environment(home),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
        )
        try:
            code = process.wait(limit)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            code = None
    seconds = time.monotonic() - start
    server.shutdown()
    server.server_close()
    read = lambda path: path.read_text("utf-8", "replace").strip()
    return {
        "seconds": round(seconds, 1),
        "code": code,
        "out": read(out_path),
        "err": read(err_path),
        "asked": server.asked,
        "largest": server.largest,
    }


def problem(result, must_answer, must_name=""):
    """Why a result is a failure, or an empty string."""
    said = result["out"] + result["err"]
    if result["code"] is None:
        return "did not end in time"
    if result["code"] < 0 or result["code"] > 255:
        return f"crashed with {result['code']}"
    if result["largest"] > PROMPT_LIMIT:
        return f"sent a prompt of {result['largest'] // 1000}K bytes"
    if must_answer and ANSWER not in result["out"]:
        return "gave no answer"
    if not must_answer and not said:
        return "stopped without a reason"
    if not must_answer and must_name and must_name not in said:
        return f"did not name {must_name}"
    return ""


def cases(out):
    """(name, prepare(home), replies, seconds, must answer, file a refusal must name)"""
    for name, (replies, limit, answers) in MODEL.items():
        yield f"model:{name}", lambda home: None, replies, limit, answers, ""
    for name, (path, data, answers) in HOME.items():

        def damage(home, path=path, data=data):
            (home / path).parent.mkdir(parents=True, exist_ok=True)
            (home / path).write_bytes(data)

        yield f"home:{name}", damage, [say(ANSWER)], 30, answers, Path(path).name
    script = out / "connector.py"
    script.write_text(CONNECTOR, encoding="utf-8")
    for name, count in CONNECTORS.items():

        def connect(home, name=name, count=count):
            entry = {"command": sys.executable, "args": [str(script), name]}
            servers = {f"{name}{i}": entry for i in range(count)}
            text = json.dumps({"mcpServers": servers})
            (home / "mcp_servers.json").write_text(text, encoding="utf-8")

        yield f"connector:{name}", connect, [say(ANSWER)], CONNECTOR_SECONDS, True, ""


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("exe")
    parser.add_argument("--out", required=True, type=Path, help="an empty folder")
    parser.add_argument("--only", nargs="*", default=["*"], help="names or patterns")
    args = parser.parse_args(argv)
    args.out = args.out.resolve()
    if args.out.exists() and any(args.out.iterdir()):
        parser.error(f"{args.out} is not empty")
    args.out.mkdir(parents=True, exist_ok=True)
    exe, failed, ran = shutil.which(args.exe) or args.exe, [], 0
    for name, prepare, replies, limit, answers, named in cases(args.out):
        if not any(fnmatch.fnmatch(name, pattern) for pattern in args.only):
            continue
        home = args.out / name.replace(":", "-")
        home.mkdir()
        prepare(home)
        result = run(exe, home, replies, limit)
        why = problem(result, answers, named)
        ran += 1
        if why:
            failed.append(name)
        line = f"{'FAIL' if why else 'ok':4} {result['seconds']:6.1f}s {name}"
        print(f"{line}  {why}" if why else line, flush=True)
    if not ran:
        parser.error("no case matches --only")
    print(f"{ran - len(failed)} of {ran} passed. Output is kept in {args.out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
