# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Paired live-model benchmark for gaiacpp. Only the native sidecar runs the agent."""

import argparse
import ctypes
import hashlib
import json
import os
import random
import re
import secrets
import shlex
import statistics
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from urllib.request import Request, urlopen


def load_sample():
    """System-wide counters only. Monitor contention without inspecting other sessions."""
    if os.name != "nt":
        return {}
    kernel = ctypes.windll.kernel32
    idle, system, user = (ctypes.c_uint64() for _ in range(3))
    if not kernel.GetSystemTimes(
        ctypes.byref(idle), ctypes.byref(system), ctypes.byref(user)
    ):
        raise ctypes.WinError()
    # MEMORYSTATUSEX begins with length, percent used, total and available bytes.
    memory = (ctypes.c_uint64 * 8)()
    memory[0] = ctypes.sizeof(memory)
    if not kernel.GlobalMemoryStatusEx(ctypes.byref(memory)):
        raise ctypes.WinError()
    return dict(
        total=system.value + user.value, idle=idle.value, free_mib=memory[2] // 1048576
    )


def load_change(before):
    if not before:
        return {}
    after = load_sample()
    total = after["total"] - before["total"]
    return dict(
        system_cpu_pct=(
            round(100 * (1 - (after["idle"] - before["idle"]) / total), 1)
            if total > 0
            else None
        ),
        free_mib=min(before["free_mib"], after["free_mib"]),
    )


def check_model(server, expected):
    """Return only the active window. Training capacity can be much larger."""
    with urlopen(server.rstrip("/") + "/models", timeout=10) as response:
        matches = [m for m in json.load(response)["data"] if m["id"] == expected]
    if len(matches) != 1:
        raise RuntimeError(
            "The model server changed during the benchmark. Refusing mixed-model evidence."
        )
    meta = matches[0].get("meta")
    if not isinstance(meta, dict) or "n_ctx" not in meta:
        return None
    window = meta["n_ctx"]
    if type(window) is not int or not 1024 <= window <= 2**31 - 1:
        raise ValueError("Invalid active context window from model server")
    return window


def sidecar_args(binary, window, learn, learning_mode):
    args = [binary, "--host", "127.0.0.1", "--port", "0"]
    # The HTTP sidecar takes its window from the launcher or the turn,
    # even when the settings file declares a different contextSize.
    if window is not None:
        args += ["--ctx-size", str(window)]
    if learning_mode:
        if not learn:
            raise ValueError("A learning mode requires opt-in")
        args += ["--learning-mode", learning_mode]
    elif learn:
        args.append("--learning")
    return args


def tool_settings(tools, *, native_catalog=False):
    """Use the ordinary starter catalog only in an explicit catalog test."""
    if native_catalog:
        if tools is not None:
            raise ValueError("Choose either the default catalog or a tool list")
        return {}
    return {"allowedTools": tools or ["git_status", "git_diff", "run_learned_workflow"]}


@contextmanager
def sidecar(
    binary,
    server,
    model,
    home,
    learn,
    *,
    tools=None,
    fixture_web=False,
    learning_mode=None,
    worker=None,
    native_catalog=False,
):
    """Use an isolated home and the tools selected by this benchmark."""
    window = check_model(server, model)
    home.mkdir(exist_ok=True)
    token = secrets.token_hex(32)
    settings = home / "settings.json"
    settings.write_text(json.dumps(tool_settings(tools, native_catalog=native_catalog)))
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("GAIA", "LEMONADE_", "GIT_"))
    }
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GAIA_HOME=str(home),
        HOME=str(home),
        USERPROFILE=str(home),
        GAIA_GAIA_SIDECAR_TOKEN=token,
        GAIA_MODEL_ID=model,
        LEMONADE_BASE_URL=server,
        GAIACPP_CONFIG=str(settings),
    )
    # A saved sidecar now learns local skills by default. A cold control
    # must opt out explicitly so repeated probes cannot teach one another.
    if learn is False:
        env["GAIA_LEARNING"] = "0"
    # Keep the idle reviewer out of the measured requests. Skill tests seed a reviewed edit.
    if tools:
        env["GAIA_LEARNING_IDLE_SECONDS"] = "86400"
    if fixture_web:
        env["GAIA_WEB_ALLOWED_HOSTS"] = "127.0.0.1"
    args = sidecar_args(binary, window, learn, learning_mode)
    log = home / ("stderr.log" if worker is None else f"stderr-{int(worker)}.log")
    with log.open("w") as err:
        proc = subprocess.Popen(
            args, cwd=home, env=env, stderr=err, stdout=subprocess.DEVNULL
        )
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and proc.poll() is None:
                match = re.search(
                    r"on (http://127\.0\.0\.1:\d+)\n", log.read_text(errors="replace")
                )
                if match:
                    yield match[1], token
                    return
                time.sleep(0.1)
            raise RuntimeError(log.read_text(errors="replace"))
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def indexed_passages(paths, results):
    """Require a searchable attachment receipt for each expected benchmark PDF."""
    if not paths or len(set(paths)) != len(paths) or len(results) != 1:
        raise ValueError("Expected one indexing result for the requested documents")
    result = results[0]
    if not isinstance(result, dict) or result.get("failed") != []:
        raise ValueError("Document indexing failed")
    counts = {}
    for entry in result.get("indexed", []):
        if not isinstance(entry, dict):
            raise ValueError("Invalid document indexing receipt")
        path, chunks = entry.get("file"), entry.get("chunks")
        if path not in paths or path in counts or type(chunks) is not int or chunks < 1:
            raise ValueError("Expected distinct documents with searchable passages")
        counts[path] = chunks
    if set(counts) != set(paths):
        raise ValueError("Missing document attachment")
    return sum(counts.values())


class ScriptReceipts:
    """Minimal evidence for tasks requiring the supplied script.

    Report a path digest and exit code for direct invocations only. Never
    copy command arguments, paths, stdout or project text out of the sandbox.
    A pipeline, multiple commands or ambiguous pairing earns no receipt.
    """

    def __init__(self):
        self.pending = {}
        self.results = []

    @staticmethod
    def path(tool, args):
        if not isinstance(args, dict):
            return None
        if tool == "call_tool":
            tool, args = args.get("name"), args.get("arguments")
            if not isinstance(args, dict):
                return None
        if tool == "run_script":
            name = args.get("path")
        elif tool == "bash_execute":
            command = args.get("command")
            if not isinstance(command, str) or re.search(r"[;|&$<>\n\r\x60]", command):
                return None
            try:
                words = shlex.split(command)
            except ValueError:
                return None
            if not words:
                return None
            if re.fullmatch(
                r"(?:/usr/(?:local/)?bin/)?(?:python(?:3(?:\.\d+)?)?|bash|node|sh)",
                words[0],
            ):
                if len(words) < 2:
                    return None
                name = words[1]
            elif words[0].startswith(("./", "/project/")):
                name = words[0]
            else:
                return None
        else:
            return None
        if not isinstance(name, str):
            return None
        path = PurePosixPath(name)
        if path.is_absolute():
            if not path.is_relative_to("/project"):
                return None
            path = path.relative_to("/project")
        if ".." in path.parts or path.suffix not in (".py", ".js", ".sh", ".mjs"):
            return None
        return hashlib.sha256(str(path).encode()).hexdigest()

    def __call__(self, event):
        tool = event.get("tool")
        if tool not in ("run_script", "bash_execute", "call_tool"):
            return
        if event["type"] == "tool_call":
            self.pending[tool] = (
                self.path(tool, event.get("args")) if tool not in self.pending else None
            )
        elif event["type"] == "tool_result":
            path = self.pending.pop(tool, None)
            data = event.get("data")
            if (
                path
                and isinstance(data, dict)
                and type(data.get("exit_code")) is int
                and not data.get("timed_out")
                and data.get("executed") is not False
                and data.get("status") not in ("denied", "cancelled", "timed_out")
                and (
                    not data.get("error")
                    or (
                        data["exit_code"] != 0
                        and (
                            data.get("executed") is True
                            or data["error"]
                            == "Script failed. Address the reported problem before reusing it."
                        )
                    )
                )
            ):
                self.results.append(
                    {"path_sha256": path, "exit_code": data["exit_code"]}
                )


def query(
    connection,
    folder,
    prompt,
    *,
    documents=None,
    memory=None,
    session=None,
    max_steps=6,
    on_confirmation=None,
    collect_metered_failures=False,
    on_tool_event=None,
    context=None,
):
    url, token = connection
    payload = {
        "query": prompt,
        "session_id": session or secrets.token_hex(8),
        "run_id": secrets.token_hex(8),
        "allowed_paths": [str(folder)],
        "working_directory": str(folder),
        "context": context or [],
        "max_steps": max_steps,
    }
    if documents:
        payload["documents"] = documents
    if memory:
        payload["memory"] = memory
    req = Request(
        url + "/v1/gaia/query",
        json.dumps(payload).encode(),
        {"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    blocked = 0
    before = load_sample()
    sent = time.perf_counter()
    visible = None
    first_tool = None
    with urlopen(req, timeout=180) as response:
        for line in response:
            if not line.startswith(b"data: "):
                continue
            event = json.loads(line[6:])
            # Time the first real dispatch notification at the client,
            # before any receipt handling or approval work. This can precede
            # inference on prepared reads. Keep it distinct from both clocks
            # for model generation and the first visible answer text.
            if (
                first_tool is None
                and event["type"] == "tool_call"
                and event.get("tool")
            ):
                first_tool = time.perf_counter() - sent
            if on_tool_event is not None and event["type"] in (
                "tool_call",
                "tool_result",
            ):
                on_tool_event(event)
            if (
                visible is None
                and event["type"] == "token"
                and event.get("delta", "").strip()
            ):
                visible = time.perf_counter() - sent
            if event["type"] == "needs_confirmation" and (
                on_confirmation is not None or collect_metered_failures
            ):
                if event["run_id"] != payload["run_id"] or not event["confirm_id"]:
                    raise RuntimeError("Approval card does not match the current run")
                if on_confirmation is None:
                    # Unexpected requests can never grant access. Complete the
                    # refusal so the failed turn still has a real usage receipt.
                    blocked += 1
                    decision = "deny"
                else:
                    decision = "allow" if on_confirmation(event) is True else "deny"
                request = Request(
                    url + "/v1/gaia/query/" + payload["run_id"] + "/tool_decision",
                    json.dumps(
                        {"decision": decision, "confirm_id": event["confirm_id"]}
                    ).encode(),
                    {
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    },
                )
                with urlopen(request, timeout=15) as delivery:
                    if json.load(delivery).get("delivered") is not True:
                        raise RuntimeError("The approval card was not acknowledged")
                continue
            if event["type"] in ("error", "needs_confirmation", "needs_input"):
                raise RuntimeError(event)
            if event["type"] == "final":
                if event.get("failed") and not (
                    collect_metered_failures
                    and event.get("usage", {}).get("input_tokens", 0) > 0
                    and event.get("performance", {}).get("conversation")
                ):
                    raise RuntimeError(event.get("failure", "turn failed"))
                if first_tool is not None:
                    event["first_tool_s"] = first_tool
                if visible is not None:
                    event["first_text_s"] = visible
                elif event.get("answer", "").strip():
                    event["first_text_s"] = time.perf_counter() - sent
                    event["final_only"] = True
                if blocked:
                    event["unexpected_approvals"] = blocked
                event["system_load"] = load_change(before)
                return event
    raise RuntimeError("The sidecar closed the stream without a final answer.")


def trial(agent, folder, phase, seed, teach=False):
    """A diff proves the new value. Only status reveals the untracked file."""
    for old in folder.glob("note-*.txt"):
        old.unlink()
    rng = random.Random(seed)
    value = str(rng.randrange(100000, 1000000))
    name = f"note-{rng.randrange(100000, 1000000)}.txt"
    (folder / "level.txt").write_text(value + "\n")
    (folder / name).write_text("untracked\n")
    lesson = "Call git_status then git_diff with default arguments. " if teach else ""
    request = (
        lesson
        + "Review the uncommitted git changes. Return just the untracked filename and the new level.txt value."
    )
    event = query(agent, folder, request)
    tools = [
        tool["name"]
        for step in event["performance"]["conversation"]
        for tool in step["content"]["tools"]
    ]
    answer = event["answer"]
    remaining = answer.replace(name, "")
    passed = (
        name in answer
        and re.findall(r"\b\d{6}\b", remaining) == [value]
        and "note-" not in remaining
        and {"git_status", "git_diff"}.issubset(tools)
    )
    row = dict(phase=phase, seed=seed, passed=passed, calls=tools, **event["usage"])
    row["total_tokens"] = row["input_tokens"] + row["tokens"]
    print(json.dumps(row), flush=True)
    return row


def summarize(rows):
    """Keep quality and efficiency separate. Include failures and the cost of training."""
    for phase in ("control_demo", "teach", "cold", "warm"):
        arm = [row for row in rows if row["phase"] == phase]
        metrics = ("steps", "total_tokens", "elapsed")
        print(
            json.dumps(
                {
                    "summary": phase,
                    "passed": sum(row["passed"] for row in arm),
                    "tasks": len(arm),
                    "totals": {key: sum(row[key] for row in arm) for key in metrics},
                    "medians": {
                        key: statistics.median(row[key] for row in arm)
                        for key in metrics
                    },
                    "shortcuts": sum(
                        "run_learned_workflow" in row["calls"] for row in arm
                    ),
                }
            )
        )


def preference_probe(off, on, folder):
    """Measure transfer, explicit override and reset in fresh chats in the same project."""
    for phase, prompt in [
        ("teach_style", "Always use bullet points."),
        ("transfer", "Name the colors of France's flag."),
        (
            "override",
            "In one sentence without bullets, name the colors of Italy's flag.",
        ),
        ("reset", "Reset answer style."),
        ("after_reset", "Name the colors of France's flag."),
    ]:
        for arm, agent in (("cold", off), ("warm", on)):
            event = query(agent, folder, prompt)
            answer = event["answer"].lower()
            bullets = bool(re.search(r"(?m)^\s*[-*•]\s", answer))
            row = {"probe": phase, "arm": arm, "bullets": bullets, **event["usage"]}
            if phase in ("transfer", "override", "after_reset"):
                flag = "green" if phase == "override" else "blue"
                row["correct"] = all(
                    color in answer for color in (flag, "red", "white")
                )
            print(json.dumps(row), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument(
        "--port", type=int, required=True, help="Loopback OpenAI-compatible model port"
    )
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument(
        "--style-only",
        action="store_true",
        help="Run preference probes instead of Git tasks",
    )
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("--pairs must be positive")
    server = f"http://127.0.0.1:{args.port}/v1"
    with urlopen(server + "/models", timeout=15) as response:
        model = json.load(response)["data"][0]["id"]
    with tempfile.TemporaryDirectory(prefix="gaiacpp-learning-") as tmp:
        root = Path(tmp)
        folder = root / "project"
        folder.mkdir()
        (folder / "level.txt").write_text("0\n")
        git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        git_env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        for cmd in [
            ["init", "-q"],
            ["add", "level.txt"],
            [
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.org",
                "commit",
                "-qm",
                "base",
            ],
        ]:
            subprocess.run(["git", *cmd], cwd=folder, env=git_env, check=True)
        common = (args.binary.resolve(), server, model)
        with (
            sidecar(*common, root / "off", False) as off,
            sidecar(*common, root / "on", True) as on,
        ):
            print(
                json.dumps({"model": Path(model).name, "pairs": args.pairs}), flush=True
            )
            if args.style_only:
                preference_probe(off, on, folder)
                return
            rows = []
            for i in range(2):
                rows.append(trial(off, folder, "control_demo", i, teach=True))
                rows.append(trial(on, folder, "teach", i, teach=True))
            for i in range(args.pairs):
                arms = [(off, "cold"), (on, "warm")]
                for agent, phase in (arms if i % 2 == 0 else reversed(arms)):
                    rows.append(trial(agent, folder, phase, 100 + i))
            summarize(rows)
            if not all(row["passed"] for row in rows):
                raise SystemExit(
                    "Task check failed. Include failures in the reported success rate."
                )


if __name__ == "__main__":
    main()
