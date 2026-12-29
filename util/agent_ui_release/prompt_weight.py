# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Weigh what gaiacpp sends the model before the person's own words, and catch bloat.

Needs no model and no GPU: a stand-in server records each request, so the numbers are
exact and a run takes seconds. For each program it plays the same three-message chat
over ``--stdio`` (what the apps drive) and one ``-p`` run, and reports:

* the size of the system prompt and of the tool list, and which parts grew;
* whether a follow-up resends the earlier request byte for byte. If it doesn't, the
  model server re-reads the whole prompt and every later first word is slow.

    prompt_weight.py --new gaiacpp.exe --old last-release/gaiacpp.exe --out weight.json

Exit 1 when the new program sends more than ``--max-growth`` (5%) over the old one,
passes ``--max-chars``, or breaks the reusable start of the prompt where the old one
didn't. Pass the last FINAL release as --old: against the previous RC, 4% a build
never fails. ``util/compare_gaiacpp_release.py`` measures the seconds on a real model.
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

#: A real id, so gaiacpp gives it the full tool set its default model gets.
MODEL = "Qwen4-35B-A3B-GGUF"
TURNS = ("Say hi.", "Say hi again.", "And once more.")
REPLY = "Hi."
WAIT_SECONDS = 90


class Recorder(BaseHTTPRequestHandler):
    """An OpenAI-style server that keeps every chat request and always answers REPLY."""

    seen: list[dict]

    def log_message(self, *_args):
        pass

    def _send(self, body: bytes, kind: str = "application/json") -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")
        entry = {
            "id": MODEL,
            "recipe": "llamacpp",
            "labels": ["tool-calling", "vision"],
            "downloaded": True,
            "max_context_window": 65536,
            "recipe_options": {"ctx_size": 65536},
        }
        if "/models" in path:
            body = {"object": "list", "data": [entry]}
            if not path.endswith("/models"):
                body = entry
        elif path.endswith("/health"):
            loaded = {"model_name": MODEL, "type": "llm", "recipe": "llamacpp"}
            loaded["recipe_options"] = {"ctx_size": 65536}
            body = {
                "status": "ok",
                "model_loaded": MODEL,
                "all_models_loaded": [loaded],
            }
        else:
            body = {}
        self._send(json.dumps(body).encode())

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not self.path.endswith("/chat/completions"):
            return self._send(b'{"status": "ok"}')
        request = json.loads(raw)
        self.seen.append(request)
        usage = {"prompt_tokens": 100, "completion_tokens": 2, "total_tokens": 102}
        if not request.get("stream"):
            message = {"role": "assistant", "content": REPLY}
            choice = {"index": 0, "message": message, "finish_reason": "stop"}
            return self._send(
                json.dumps({"choices": [choice], "usage": usage}).encode()
            )
        delta = {"index": 0, "delta": {"role": "assistant", "content": REPLY}}
        end = {"index": 0, "delta": {}, "finish_reason": "stop"}
        chunks = [{"choices": [delta]}, {"choices": [end], "usage": usage}]
        text = (
            "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        )
        return self._send(text.encode(), "text/event-stream")


def _env(home: str) -> dict:
    """The caller's environment without its GAIA settings, on a scratch home."""
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("GAIA_", "LEMONADE_"))
    }
    env.update(GAIA_HOME=home, GAIA_CONFIG_DIR=home, USERPROFILE=home, HOME=home)
    env["GAIA_MEMORY_DB"] = str(Path(home) / "memory.db")
    return env


def _chat(cmd: list[str], env: dict, cwd: str) -> None:
    """Send TURNS over --stdio, each after the last one finished."""
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
    )  # fmt: skip
    killer = threading.Timer(WAIT_SECONDS, proc.kill)
    killer.start()
    try:
        for turn in TURNS:
            proc.stdin.write(json.dumps({"gaia_query": turn}) + "\n")
            proc.stdin.flush()
            for line in proc.stdout:
                kind = json.loads(line).get("type") if line.startswith("{") else None
                if kind == "error":
                    raise RuntimeError(f"{cmd[0]} failed on {turn!r}: {line[:300]}")
                if kind == "final":
                    break
            else:
                raise RuntimeError(f"{cmd[0]} stopped before answering {turn!r}")
        proc.stdin.close()
        proc.wait(timeout=20)
    finally:
        killer.cancel()
        proc.kill()


def capture(binary: str, mode: str) -> list[dict]:
    """The chat requests ``binary`` sends: one per turn (stdio), or one run (print)."""
    seen: list[dict] = []
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), type("Bound", (Recorder,), {"seen": seen})
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/api/v1"
    cmd = [str(Path(binary).resolve()), "-m", MODEL, "--base-url", url]
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            home, work = Path(tmp) / "home", Path(tmp) / "work"
            home.mkdir()
            work.mkdir()
            if mode == "stdio":
                _chat([*cmd, "--stdio"], _env(str(home)), str(work))
            else:
                subprocess.run(
                    [*cmd, "-p", TURNS[0], "--output-format", "json"], cwd=work,
                    env=_env(str(home)), capture_output=True, timeout=WAIT_SECONDS, check=True,
                )  # fmt: skip
    finally:
        server.shutdown()
    # A title or memory side call has no tools; the turns themselves do.
    turns = [r for r in seen if r.get("tools")]
    if not turns:
        raise RuntimeError(
            f"{binary} ({mode}) sent no request with tools: {len(seen)} seen"
        )
    return turns


def _text(content: Any) -> str:
    return content if isinstance(content, str) else json.dumps(content)


def sections(prompt: str) -> dict[str, int]:
    """Characters under each heading of the system prompt."""
    out: dict[str, int] = {}
    name = "(start)"
    for line in prompt.splitlines(keepends=True):
        heading = re.match(
            r"(?:#+ (.+)|\*\*(.{3,60})\*\*:?\s*$|([A-Z][A-Z0-9 ,&/-]{5,}):?\s*$)", line
        )
        if heading:
            name = next(g for g in heading.groups() if g).strip()
        out[name] = out.get(name, 0) + len(line)
    return out


def weigh(requests: list[dict]) -> dict:
    """Sizes of the first request, and how much of each request the next one repeats."""
    first = requests[0]
    system = "".join(
        _text(m["content"]) for m in first["messages"] if m["role"] == "system"
    )
    tools = {
        t["function"]["name"]: len(json.dumps(t, ensure_ascii=False))
        for t in first["tools"]
    }
    broken = []
    for n, (before, after) in enumerate(zip(requests, requests[1:]), start=2):
        if before["tools"] != after["tools"]:
            broken.append(f"message {n}: the tool list changed")
        old, new = before["messages"], after["messages"]
        same = next(
            (i for i, m in enumerate(old) if i >= len(new) or new[i] != m), None
        )
        if same is not None:
            broken.append(
                f"message {n}: message {same} ({old[same]['role']}) was rewritten"
            )
    return {
        "system_chars": len(system),
        "tools_chars": sum(tools.values()),
        "total_chars": len(system) + sum(tools.values()),
        "tool_count": len(tools),
        "tools": tools,
        "sections": sections(system),
        "rewrites": broken,
    }


def growth(old: dict[str, int], new: dict[str, int], top: int = 8) -> list[str]:
    """The parts that changed size most, biggest growth first."""
    diff = {k: new.get(k, 0) - old.get(k, 0) for k in {*old, *new}}
    ranked = sorted((v, k) for k, v in diff.items() if v)
    return [f"{v:+,} {k}" for v, k in sorted(ranked, key=lambda x: -abs(x[0]))[:top]]


def judge(new: dict, old: dict | None, max_growth: float, max_chars: int) -> list[str]:
    """Why this build fails, one line each; empty when it passes."""
    bad = []
    for mode, now in new.items():
        if max_chars and now["total_chars"] > max_chars:
            bad.append(f"{mode}: {now['total_chars']:,} characters, over {max_chars:,}")
        was = old[mode] if old else None
        if was and now["total_chars"] > was["total_chars"] * (1 + max_growth):
            up = now["total_chars"] / was["total_chars"] - 1
            bad.append(
                f"{mode}: the fixed prompt grew {up:.0%} ({was['total_chars']:,} to "
                f"{now['total_chars']:,} characters), past the {max_growth:.0%} allowed"
            )
        if now["rewrites"]:
            bad.append(
                f"{mode}: the prompt can't be reused: " + "; ".join(now["rewrites"])
            )
    return bad


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--new", required=True, help="the gaiacpp under test")
    parser.add_argument("--old", help="gaiacpp of the last final release")
    parser.add_argument("--max-growth", type=float, default=0.05)
    parser.add_argument(
        "--max-chars", type=int, default=0, help="a hard ceiling; 0 = none"
    )
    parser.add_argument("--out", help="write every number as JSON")
    args = parser.parse_args(argv)

    modes = ("stdio", "print")
    new = {m: weigh(capture(args.new, m)) for m in modes}
    old = {m: weigh(capture(args.old, m)) for m in modes} if args.old else None
    if args.out:
        Path(args.out).write_text(
            json.dumps({"new": new, "old": old}, indent=1), "utf-8"
        )
    print("| Run | System prompt | Tool list | Total | Tools |\n|---|---|---|---|---|")
    for mode in modes:
        for label, side in (("old", old), ("new", new)):
            if side:
                w = side[mode]
                print(
                    f"| {mode} {label} | {w['system_chars']:,} | {w['tools_chars']:,} "
                    f"| {w['total_chars']:,} | {w['tool_count']} |"
                )
        if old:
            for part in ("sections", "tools"):
                print(
                    f"\n{mode} {part}: "
                    + (
                        ", ".join(growth(old[mode][part], new[mode][part]))
                        or "no change"
                    )
                )
        print(f"{mode} rewrites: {new[mode]['rewrites'] or 'none'}\n")
    bad = judge(new, old, args.max_growth, args.max_chars)
    for line in bad:
        print(f"FAIL {line}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
