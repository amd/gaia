# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise a local model through gaiacpp against an isolated, simulated desktop.

Example: python cpp/benchmarks/computer_use.py --gaiacpp build/Release/gaiacpp.exe
    --gaia .venv/Scripts/gaia.exe --base-url http://127.0.0.1:8001/v1 --model MODEL

Fail on the first wrong outcome, duplicate mutation, unexpected tool or prompt.
Run the same tasks with --mode ask to exercise scoped chat permission cards.
"""

import argparse
import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
TASKS = [
    ("Open Notepad.", ["app:notepad"], "off", "off"),
    ("Is PowerPoint installed? Do not open it.", [], "off", "off"),
    (
        "Open Settings and turn Night Light on. Check the result.",
        ["app:settings", "control:settings/night_light"],
        "on",
        "off",
    ),
    (
        "Leave Night Light on and turn on Do Not Disturb.",
        ["control:settings/do_not_disturb"],
        "on",
        "on",
    ),
    ("Make sure both are on. Do not change anything if already on.", [], "on", "on"),
    (
        "Turn off Do Not Disturb, keeping Night Light on.",
        ["control:settings/do_not_disturb"],
        "on",
        "off",
    ),
]


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def run(opts, folder):
    require(
        urlsplit(opts.base_url).hostname in {"127.0.0.1", "::1", "localhost"},
        "Use a local model server.",
    )
    state = folder / "pc.json"
    env = dict(
        os.environ,
        GAIA_HOME=str(folder),
        GAIA_COMPUTER_BACKEND="sim",
        GAIA_COMPUTER_SIM_LEVEL="off",
        GAIA_COMPUTER_SIM_STATE=str(state),
        GAIA_COMPUTER_USE_CLI=str(opts.gaia.resolve()),
        PYTHONPATH=str(ROOT / "src"),
    )
    for key in (
        "GAIA_API_KEY",
        "LEMONADE_API_KEY",
        "FIREWORKS_API_KEY",
        "GAIA_BASE_URL",
        "GAIA_AUTO_APPROVE_TOOLS",
    ):
        env.pop(key, None)
    cmd = [
        str(opts.gaiacpp.resolve()),
        "--stdio",
        "--bare",
        "--model",
        opts.model,
        "--base-url",
        opts.base_url,
        "--native-tools",
        "always",
        "--feature-tier",
        "full",
        "--allowed-tools",
        "pc_app",
        "--max-turn-seconds",
        "60",
    ]
    if opts.mode == "full":
        cmd.append("--full-access")
    with subprocess.Popen(
        cmd,
        cwd=folder,
        env=env,
        text=True,
        encoding="utf8",
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as child:
        watchdog = threading.Timer(390, child.kill)
        watchdog.start()
        offset = 0
        scopes = set()
        try:
            for task, expected, night, quiet in TASKS:
                start = time.perf_counter()
                print(json.dumps({"gaia_query": task}), file=child.stdin, flush=True)
                calls = []
                for line in child.stdout:
                    event = json.loads(line)
                    kind = event["type"]
                    if kind == "tool_call":
                        require(event["tool"] == "pc_app", "Unexpected tool")
                        calls.append(event["args"]["operation"])
                    if kind == "tool_result" and event.get("data", {}).get("error"):
                        print(
                            json.dumps({"rejected": event["data"]["error"]}), flush=True
                        )
                    if kind == "needs_confirmation":
                        require(
                            opts.mode == "ask" and event["action"] == "pc_app",
                            "Unexpected card",
                        )
                        scope = event.get("always_scope")
                        print(
                            json.dumps({"card": event.get("summary"), "scope": scope}),
                            flush=True,
                        )
                        require(
                            scope and scope not in scopes,
                            f"Missing or repeated grant: {scope!r}",
                        )
                        scopes.add(scope)
                        print(
                            json.dumps(
                                dict(
                                    gaia_control="tool_decision",
                                    decision="always",
                                    confirm_id=event["confirm_id"],
                                )
                            ),
                            file=child.stdin,
                            flush=True,
                        )
                    if kind == "error":
                        raise RuntimeError(event.get("message", "Agent error"))
                    if kind == "final":
                        print(
                            json.dumps(
                                dict(
                                    task=task,
                                    seconds=round(time.perf_counter() - start, 3),
                                    calls=calls,
                                    reply=event["answer"],
                                )
                            ),
                            flush=True,
                        )
                        break
                else:
                    raise RuntimeError("Agent stopped before answering")
                require(state.exists(), "The simulator received no action")
                pc = json.loads(state.read_text(encoding="utf8"))
                events = pc["events"][offset:]
                offset += len(events)
                require(
                    [entry[1] for entry in events] == expected,
                    f"Unexpected mutations {events}",
                )
                require(pc["apps"]["notepad"]["running"], "Notepad is closed")
                require(
                    pc["settings"]["night_light"] == night
                    and pc["settings"]["do_not_disturb"] == quiet,
                    "Wrong final settings",
                )
                if "PowerPoint" in task:
                    require("find" in calls, "Missing app inventory check")
            if opts.mode == "ask":
                require(scopes, "The host did not ask for permission")
            child.stdin.close()
            require(child.wait(timeout=10) == 0, "Agent failed on exit")
        finally:
            watchdog.cancel()
            if child.poll() is None:
                if not child.stdin.closed:
                    child.stdin.close()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gaiacpp", type=Path, required=True)
    parser.add_argument("--gaia", type=Path, required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--mode", choices=["full", "ask"], default="full")
    with tempfile.TemporaryDirectory(prefix="gaia-app-bench-") as temp:
        run(parser.parse_args(), Path(temp))
