# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The three ways a person reaches the GAIA agent, each driven as its app drives it.

- ``ui``: the Agent UI backend's HTTP API, with the headers the desktop app sends.
- ``cli``: ``gaia -p`` on an installed build: gaiacpp runs itself, and the Python
  agent, not in that process, runs through GAIA's background service.
- ``stdio``: the agent as the terminal UI's child, one JSON event per line.

Plus ``print``: the agent's own one-shot run with no service in between
(``gaiacpp -p``, or ``gaia -p`` with the Python agent in the same process).

Each returns a :class:`Turn`, so one test body covers every surface.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .world import World, _kill_pid, gaiacpp_binary, sse_events

SURFACES = ("ui", "cli", "stdio")

#: `gaia` as an installed build runs it: the agent is not in this process, so
#: `gaia -p` relays the turn to the agent the background service runs.
INSTALLED_GAIA = [
    sys.executable,
    "-c",
    "import sys; sys.modules['gaiapy'] = None; sys.argv = ['gaia', *sys.argv[1:]]; "
    "from gaia.cli import main; sys.exit(main())",
]

#: The tool each harness writes a file with, and the argument naming the file.
WRITE_TOOL = {"gaiapy": ("write_file", "file_path"), "gaiacpp": ("file_write", "path")}
#: The tool each harness withholds for ``--no-web``.
WEB_TOOL = {"gaiapy": "search_web", "gaiacpp": "web_fetch"}
#: The tool each harness reads one web page with.
FETCH_TOOL = {"gaiapy": "fetch_page", "gaiacpp": "web_fetch"}
#: The tool each harness runs a shell command with.
SHELL_TOOL = {"gaiapy": "run_shell_command", "gaiacpp": "bash_execute"}

#: `gaia -p` with the Python agent importable, so the turn runs in this process.
OWN_GAIA = [
    sys.executable,
    "-c",
    "import sys; sys.argv = ['gaia', *sys.argv[1:]]; "
    "from gaia.cli import main; sys.exit(main())",
]

#: How long one turn may take against a model server that answers at once.
TURN_TIMEOUT_S = 60


@dataclass
class Turn:
    """What the person got back from one message."""

    answer: str = ""
    error: str = ""
    #: Every question the agent put to the person, as the surface delivered it.
    prompts: List[Dict[str, Any]] = field(default_factory=list)
    events: List[Dict[str, Any]] = field(default_factory=list)
    #: `gaia -p` only: its exit code and JSON record.
    exit_code: Optional[int] = None
    record: Dict[str, Any] = field(default_factory=dict)

    @property
    def said(self) -> str:
        """Everything shown to the person: the answer and any error."""
        return f"{self.answer}\n{self.error}"


Decide = Callable[[Dict[str, Any]], bool]


def write_call(harness: str, path: os.PathLike, content: str) -> Dict[str, Any]:
    """The model's tool call that writes *content* to *path* on this harness."""
    tool, argument = WRITE_TOOL[harness]
    return {"name": tool, "arguments": {argument: str(path), "content": content}}


def fetch_call(harness: str, url: str) -> Dict[str, Any]:
    """The model's tool call that reads the page at *url* on this harness."""
    return {"name": FETCH_TOOL[harness], "arguments": {"url": url}}


def shell_call(harness: str, command: str) -> Dict[str, Any]:
    """The model's tool call that runs *command* in the shell on this harness."""
    return {"name": SHELL_TOOL[harness], "arguments": {"command": command}}


def source_agent_path(world: World) -> str:
    """The PYTHONPATH that runs the Python agent from *world*'s checkout."""
    src = world.src
    return os.pathsep.join(
        [str(src / "src"), str(src / "hub" / "agents" / "gaia" / "python")]
    )


def is_folder_request(prompt: Dict[str, Any], path: os.PathLike) -> bool:
    """Whether *prompt* asks to let GAIA reach *path*, outside the chat's folders.

    gaiacpp raises the flagship's ``allow_path_access`` card; the Python agent
    says it in the card of the call that needs the path. Both name the path.
    """
    text = json.dumps(prompt)
    if str(path) not in text and json.dumps(str(path))[1:-1] not in text:
        return False
    asked_for = prompt.get("tool") or prompt.get("action")
    return asked_for == "allow_path_access" or "outside this chat's folders" in text


# ── the Agent UI backend ──


def ui_session(world: World) -> str:
    reply = world.api("POST", "/api/sessions", json={})
    assert (
        reply.status_code == 200
    ), f"POST /api/sessions: {reply.status_code} {reply.text}"
    return reply.json()["id"]


def ask_ui(
    world: World,
    text: str,
    decide: Optional[Decide] = None,
    session: Optional[str] = None,
    timeout: float = TURN_TIMEOUT_S,
) -> Turn:
    """One message through ``/api/chat/send``; *world* needs only its ``api``."""
    turn = Turn()
    session = session or ui_session(world)
    body = {"session_id": session, "message": text, "stream": True}
    with world.api(
        "POST", "/api/chat/send", json=body, stream=True, timeout=timeout
    ) as reply:
        assert reply.status_code == 200, f"POST /api/chat/send: {reply.status_code}"
        for event in sse_events(reply):
            turn.events.append(event)
            kind = event.get("type")
            if kind == "permission_request":
                turn.prompts.append(event)
                assert (
                    decide is not None
                ), f"the agent asked and nobody answers: {event}"
                decision = decide(event)
                answer = {
                    "session_id": session,
                    "approved": bool(decision),
                    "always": decision == "always",
                    "confirm_id": event.get("confirm_id"),
                }
                done = world.api("POST", "/api/chat/confirm-tool", json=answer)
                assert done.status_code == 200, f"confirm-tool: {done.text}"
            elif kind == "answer":
                turn.answer = event.get("content") or ""
            elif kind == "agent_error":
                turn.error = event.get("content") or ""
    return turn


# ── gaia -p ──


def ask_cli(
    world: World,
    text: str,
    *flags: str,
    timeout: float = TURN_TIMEOUT_S,
    harness: Optional[str] = None,
) -> Turn:
    """`gaia -p` on the world's harness: gaiapy through the service, gaiacpp itself."""
    done = world.run(
        [
            *INSTALLED_GAIA,
            "-p",
            text,
            "--harness",
            harness or world.harness,
            "--output-format",
            "json",
            *flags,
        ],
        timeout=timeout,
    )
    return _printed_turn(done, "gaia -p")


def ask_print(
    world: World, text: str, *flags: str, timeout: float = TURN_TIMEOUT_S, **env: str
) -> Turn:
    """One ``-p`` run of *world*'s agent itself, with *env* added to its environment.

    gaiacpp runs as its own program; the Python agent through ``gaia -p
    --harness gaiapy``, which runs it in the same process when it is importable.
    """
    if world.harness == "gaiacpp":
        binary = gaiacpp_binary()
        assert binary is not None
        argv, program = [str(binary)], "gaiacpp -p"
    else:
        argv, program = [*OWN_GAIA, "--harness", "gaiapy"], "gaia -p --harness gaiapy"
        env = {"PYTHONPATH": source_agent_path(world), **env}
    done = world.run(
        [*argv, "-p", text, "--output-format", "json", *flags], timeout=timeout, **env
    )
    return _printed_turn(done, program)


def _printed_turn(done: subprocess.CompletedProcess, program: str) -> Turn:
    turn = Turn(exit_code=done.returncode)
    printed = [out for out in done.stdout.splitlines() if out.startswith("{")]
    assert (
        printed
    ), f"{program} printed no JSON record (exit {done.returncode}):\n{done.stderr}"
    turn.record = json.loads(printed[-1])
    turn.answer = turn.record.get("result") or ""
    turn.error = turn.record.get("error") or ""
    return turn


# ── the terminal UI's child ──


class StdioAgent:
    """The agent as gaia-cli starts it: a child that reads lines and writes events."""

    def __init__(self, world: World, harness: str, *flags: str, **env: str) -> None:
        """Pass startup flags and environment variables as a parent would."""
        self.world = world
        if harness == "gaiacpp":
            binary = gaiacpp_binary()
            assert binary is not None
            argv = [str(binary), "--stdio"]
        else:
            # gaia-agent is this module; from source it needs the package on the path.
            argv = [sys.executable, "-m", "gaiapy.entry"]
            env = {"PYTHONPATH": source_agent_path(world), **env}
        self.child: subprocess.Popen = world.spawn([*argv, *flags], **env)
        self.events: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.child.stdout is not None
        for line in self.child.stdout:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                self.events.put(json.loads(line))
            except ValueError:
                continue
        self.events.put({"type": "exited"})

    def close(self) -> None:
        """End the child; its reader sees the pipe close and stops."""
        if self.child.poll() is None:
            _kill_pid(self.child.pid)
        self.child.wait(timeout=10)

    def _send(self, line: str) -> None:
        assert self.child.stdin is not None
        self.child.stdin.write(line + "\n")
        self.child.stdin.flush()

    def ask(self, text: str, decide: Optional[Decide] = None) -> Turn:
        turn = Turn()
        self._send(text)
        deadline = time.monotonic() + TURN_TIMEOUT_S
        while time.monotonic() < deadline:
            try:
                event = self.events.get(timeout=1)
            except queue.Empty:
                continue
            turn.events.append(event)
            kind = event.get("type")
            if kind == "needs_confirmation":
                turn.prompts.append(event)
                assert (
                    decide is not None
                ), f"the agent asked and nobody answers: {event}"
                decision = "allow" if decide(event) else "deny"
                control = {
                    "gaia_control": "tool_decision",
                    "decision": decision,
                    "confirm_id": event.get("confirm_id"),
                }
                self._send(json.dumps(control))
            elif kind == "final":
                turn.answer = event.get("answer") or ""
                return turn
            elif kind == "error":
                turn.error = event.get("detail") or event.get("message") or ""
                return turn
            elif kind == "exited":
                raise AssertionError(
                    f"the agent exited mid-turn:\n{self.world.describe()}"
                )
        raise AssertionError(
            f"no final or error event within {TURN_TIMEOUT_S} s; last events: "
            f"{turn.events[-3:]}\n{self.world.describe()}"
        )
