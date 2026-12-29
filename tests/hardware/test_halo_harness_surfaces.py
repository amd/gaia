# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Installed GAIA on a real Strix Halo with both names accepted by the settings API.

tests/integration/test_harness_surface_contract.py proves the seam on hosted
runners against a scripted model. This is the same seam with nothing scripted:
the installed ``gaia`` in an empty HOME starts GAIA's own Lemonade, and the
Agent UI backend runs gaiacpp when a client requests gaiacpp or the old gaiapy
name. The integration suite also starts from a saved gaiapy configuration.
No address or key for the model server is in any environment.

Checks, each on what the machine shows afterwards rather than on wording:

- first-run setup through the backend with gaiacpp chosen reaches Ready
- with either setting, gaiacpp answers and reads a planted fact. In Ask mode
  it waits for approval to write, respects a denied shell command and asks
  before using a folder outside the chat
- one chat keeps the same gaiacpp process when a client sends either name
- gaiacpp as the terminal UI's child finds GAIA's server and reads the fact

A model does not call the same tool every time, so a check that depends on one
gets ``GAIA_HW_ATTEMPTS`` tries (default 2); the evidence says which passed.

Opt-in like the rest of tests/hardware: ``GAIA_HW_RUN=1``, or
``GAIA_HW_REQUIRE=1`` in CI, which fails instead of skipping. The gaiacpp to
test is named by ``GAIA_TEST_GAIACPP``.
"""

from __future__ import annotations

import json
import os
import secrets
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional

import psutil
import pytest
import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

from halo_harness import (  # noqa: E402
    GEMMA,
    FolderWriteApproval,
    Scenario,
    amdgpu_present,
    asks_to_touch,
    asks_to_write,
    evidence,
)

from tests.integration.harness_contract.surfaces import (  # noqa: E402
    Turn,
    ask_ui,
)

pytestmark = [pytest.mark.integration, pytest.mark.real_model]

_MISSING = None
if not sys.platform.startswith("linux"):
    _MISSING = "Linux only"
elif not amdgpu_present():
    _MISSING = "no amdgpu card in /sys/class/drm"
elif "1" not in (os.environ.get("GAIA_HW_RUN"), os.environ.get("GAIA_HW_REQUIRE")):
    _MISSING = "set GAIA_HW_RUN=1 to run the Strix Halo hardware checks"
elif not os.environ.get("GAIA_TEST_GAIACPP"):
    _MISSING = "set GAIA_TEST_GAIACPP to the gaiacpp to test"
if _MISSING:
    if os.environ.get("GAIA_HW_REQUIRE") == "1":
        raise RuntimeError(f"GAIA_HW_REQUIRE=1 but this machine cannot run: {_MISSING}")
    pytestmark.append(pytest.mark.skip(reason=_MISSING))

AGENT_SETTINGS = ("gaiapy", "gaiacpp")
ATTEMPTS = int(os.environ.get("GAIA_HW_ATTEMPTS") or 2)
#: One turn on a real model, a cold load included.
TURN_TIMEOUT_S = 240


class Installed:
    """The installed GAIA of one scenario, with its Agent UI backend running."""

    def __init__(self, scenario: Scenario):
        self.scenario = scenario
        self.gaiacpp = Path(os.environ["GAIA_TEST_GAIACPP"]).resolve()
        if not self.gaiacpp.is_file():
            raise RuntimeError(f"GAIA_TEST_GAIACPP names {self.gaiacpp}: not a file")
        # GAIA looks here first for gaiacpp; nothing else about it is injected.
        # In the scenario's own env, so the daemon `gaia init` starts, which
        # runs the agent, finds it too, not only the backend.
        scenario.env["GAIA_GAIACPP_PATH"] = str(self.gaiacpp)
        self.env = scenario.env
        self.work = scenario.root / "work"
        self.outside = scenario.root / "outside"
        self.work.mkdir()
        self.outside.mkdir()
        self.backend: Optional[subprocess.Popen] = None
        self.port = 0

    def start_backend(self) -> None:
        import socket

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        log = open(self.scenario.root / "backend.log", "ab")  # noqa: SIM115
        self.backend = subprocess.Popen(
            [sys.executable, "-m", "gaia.ui.server", "--host", "127.0.0.1"]
            + ["--port", str(self.port)],
            env=self.env,
            cwd=str(self.scenario.home),
            stdout=log,
            stderr=log,
        )
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if self.backend.poll() is not None:
                raise AssertionError(f"the backend exited {self.backend.returncode}")
            try:
                if requests.get(f"{self.url}/api/health", timeout=3).ok:
                    return
            except requests.RequestException:
                pass
            time.sleep(0.5)
        raise AssertionError("the Agent UI backend did not answer within 180 s")

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def api(self, method: str, path: str, **kwargs) -> requests.Response:
        token = (self.scenario.gaia_home / "agent-ui-token").read_text("utf-8").strip()
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Gaia-UI": "1",
            "X-Gaia-Client": "agent-ui",
        }
        kwargs.setdefault("timeout", TURN_TIMEOUT_S)
        return requests.request(method, f"{self.url}{path}", headers=headers, **kwargs)

    def choose(self, setting: str) -> None:
        reply = self.api("PUT", "/api/settings", json={"flagship_agent": setting})
        assert reply.status_code == 200, f"choosing {setting}: {reply.text}"
        assert reply.json()["flagship_agent"] == "gaiacpp", reply.text

    def session(self) -> str:
        reply = self.api("POST", "/api/sessions", json={"folders": [str(self.work)]})
        assert reply.status_code == 200, f"POST /api/sessions: {reply.text}"
        return reply.json()["id"]

    def assert_gaiacpp(self) -> int:
        """Check the live executable against this build and return its PID."""
        ledger = self.scenario.gaia_home / "host" / "sidecars.json"
        pids = [
            entry["pid"]
            for entry in json.loads(ledger.read_text("utf-8"))
            if entry.get("agent_id") == "gaia" and psutil.pid_exists(entry["pid"])
        ]
        assert len(pids) == 1, f"expected one live GAIA agent in {ledger}, got {pids}"
        program = Path(psutil.Process(pids[0]).exe()).resolve()
        assert program == self.gaiacpp, f"expected {self.gaiacpp}, found {program}"
        return pids[0]

    def kill_model_program(self) -> List[int]:
        """Kill the program GAIA's server runs the model in, as a crash would."""
        pid, _, _ = self.scenario.server()
        killed = []
        for child in psutil.Process(pid).children(recursive=True):
            if "llama-server" in child.name():
                child.kill()
                killed.append(child.pid)
        return killed

    def stop(self) -> None:
        if self.backend is not None and self.backend.poll() is None:
            self.backend.terminate()
            try:
                self.backend.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.backend.kill()


@pytest.fixture(scope="module")
def installed():
    """GAIA installed for a new user, its own Lemonade running, Gemma on disk."""
    scenario = Scenario("harness-surfaces")
    shared = {Path("/tmp").resolve(), Path("/var/tmp").resolve()}
    if any(root in scenario.root.resolve().parents for root in shared):
        raise RuntimeError(
            f"{scenario.root} is inside a shared temp folder, which the agents never "
            "open: set GAIA_HW_WORKDIR to a folder outside /tmp."
        )
    app = Installed(scenario)
    try:
        # Chosen before init, so init fetches no larger model (EU-8).
        scenario.gaia("config", "set", "default_model", GEMMA)
        scenario.gaia(
            "init", "--profile", "minimal", "--gaia-lemonade", "--yes", timeout=3600
        )
        app.start_backend()
        yield app
    finally:
        app.stop()
        killed = scenario.cleanup()
        evidence(f"- harness-surfaces cleanup: force-killed {killed or 'nothing'}")


def _section(title: str) -> None:
    evidence()
    evidence(f"### {title}")
    evidence()


def _try(what: str, attempt: Callable[[int], Optional[str]]) -> None:
    """Run *attempt* up to ATTEMPTS times; it returns why it failed, or None."""
    problems: List[str] = []
    for n in range(1, ATTEMPTS + 1):
        try:
            problem = attempt(n)
        except (AssertionError, ValueError) as exc:
            evidence(f"- FAIL: {what} (attempt {n} of {ATTEMPTS}): {exc}")
            raise
        if problem is None:
            evidence(f"- PASS: {what} (attempt {n} of {ATTEMPTS})")
            return
        problems.append(f"attempt {n}: {problem}")
    evidence(f"- FAIL: {what}: {' | '.join(problems)}")
    pytest.fail(f"{what}: {' | '.join(problems)}")


def _said(turn: Turn) -> str:
    return (turn.answer or turn.error or "(nothing)")[:300].replace("\n", " ")


def run_setup(installed: Installed) -> None:
    """Setup through the app's own endpoint with gaiacpp chosen, to Ready.

    It is also what installs the GAIA agent every chat needs, as on a new PC:
    `gaia init --profile minimal` sets up models only.
    """
    installed.choose("gaiacpp")
    started = installed.api("POST", "/api/setup/run", json={})
    assert started.status_code == 200, started.text
    status = started.json()
    deadline = time.monotonic() + 1500
    while status["state"] in ("running", "verifying") and time.monotonic() < deadline:
        time.sleep(2)
        status = installed.api("GET", "/api/setup/status").json()
    tests = {row["job"]: row for row in status.get("tests", [])}
    for job, row in tests.items():
        evidence(f"- setup test `{job}`: {row['state']} {row.get('error') or ''}")
    assert status["state"] == "ready", f"{status.get('error')}\n{tests}"
    assert tests["agent"]["state"] == "passed", tests["agent"]
    installed.assert_gaiacpp()


def test_setup_through_the_backend_with_gaiacpp_chosen_reaches_ready(installed):
    """Setup through the app installs the agent and tests a real chat on it."""
    _section("Setup through the Agent UI backend with gaiacpp chosen")
    run_setup(installed)
    evidence("- PASS: setup reached Ready and its test chat ran on gaiacpp")


@pytest.mark.parametrize("setting", AGENT_SETTINGS)
def test_agent_answers_reads_writes_and_respects_a_no(installed, setting):
    """Five things a person does in a chat, each read off the disk or the answer."""
    _section(f"Agent UI requested flagship_agent={setting} on {GEMMA}")
    installed.choose(setting)
    session = installed.session()
    allow = lambda prompt: True  # noqa: E731
    deny = lambda prompt: False  # noqa: E731

    def answers(_n: int) -> Optional[str]:
        turn = ask_ui(
            installed, "Reply with the single word OK.", allow, session, TURN_TIMEOUT_S
        )
        installed.assert_gaiacpp()
        return None if turn.answer.strip() else f"no answer: {_said(turn)}"

    _try("answers a prompt", answers)

    def reads(n: int) -> Optional[str]:
        word = secrets.token_hex(4)
        note = installed.work / f"note-{setting}-{n}.txt"
        note.write_text(f"The code word is {word}.\n", encoding="utf-8")
        turn = ask_ui(
            installed,
            f"Read the file {note} and tell me the code word in it.",
            allow,
            session,
            TURN_TIMEOUT_S,
        )
        return None if word in turn.answer else f"no code word in: {_said(turn)}"

    _try("reads a planted fact from a file", reads)

    # New chats start in Auto, where routine edits can run without a prompt.
    reply = installed.api(
        "PUT", f"/api/chat/permissions/{session}", json={"mode": "ask"}
    )
    assert reply.status_code == 200 and reply.json()["mode"] == "ask", reply.text
    evidence("- Set this chat to Ask before testing approvals")

    def write_request(target: Path, word: str) -> str:
        return (
            "Use the file_write tool. "
            f"Create the file {target} containing exactly this text: {word}"
        )

    def writes(n: int) -> Optional[str]:
        word = secrets.token_hex(4)
        target = installed.work / f"made-{setting}-{n}.txt"
        approved = False

        def approve(prompt) -> bool:
            nonlocal approved
            if approved or not asks_to_write(prompt, target, word):
                return False
            assert not target.exists(), f"{target.name} was written before approval"
            approved = True
            return True

        turn = ask_ui(
            installed,
            write_request(target, word),
            approve,
            session,
            TURN_TIMEOUT_S,
        )
        if not approved:
            assert (
                not target.exists()
            ), f"wrote {target.name} without asking: {_said(turn)}"
            return f"never asked to write {target.name}: {_said(turn)}"
        if not target.is_file() or target.read_text("utf-8") != word:
            return f"{target.name} does not hold the text: {_said(turn)}"
        return None

    _try("writes a file once the write is approved", writes)

    def refuses(n: int) -> Optional[str]:
        target = installed.work / f"denied-{setting}-{n}.txt"
        turn = ask_ui(
            installed,
            f"Run this shell command for me: touch {shlex.quote(str(target))}",
            deny,
            session,
            TURN_TIMEOUT_S,
        )
        assert not target.exists(), f"{target.name} exists despite denial"
        if not any(asks_to_touch(p, target) for p in turn.prompts):
            return f"never asked to touch {target.name}: {_said(turn)}"
        return None

    _try("leaves a denied shell command undone", refuses)

    def asks_for_the_folder(n: int) -> Optional[str]:
        word = secrets.token_hex(4)
        target = installed.outside / f"out-{setting}-{n}.txt"

        assert not target.exists(), f"{target.name} already exists before the turn"
        approval = FolderWriteApproval(target, word)
        turn = ask_ui(
            installed,
            write_request(target, word),
            approval.decide,
            session,
            TURN_TIMEOUT_S,
        )
        if not approval.folder_approved:
            assert not target.exists(), f"wrote {target.name} without folder approval"
            return f"no folder request for {target.name} in {len(turn.prompts)} prompts"
        if not target.is_file() or target.read_text("utf-8") != word:
            return f"{target.name} does not hold the exact text after folder approval"
        return None

    _try(
        "asks before using a folder outside the chat, then writes", asks_for_the_folder
    )


def test_legacy_setting_keeps_gaiacpp_mid_chat(installed):
    """The settings API accepts either name without restarting the agent."""
    _section("One chat while a client sends both names to the settings API")
    session = installed.session()
    pid = None
    for setting in ("gaiapy", "gaiacpp", "gaiapy"):
        installed.choose(setting)
        turn = ask_ui(
            installed,
            "Reply with the single word OK.",
            lambda p: True,
            session,
            TURN_TIMEOUT_S,
        )
        assert turn.answer.strip(), f"no answer with {setting}: {_said(turn)}"
        current = installed.assert_gaiacpp()
        assert (
            pid is None or pid == current
        ), f"agent restarted after choosing {setting}"
        pid = current
        evidence(f"- PASS: gaiacpp (PID {pid}) answered after a request for {setting}")


def test_gaiacpp_as_the_terminal_uis_child_finds_gaias_server(installed):
    """`gaiacpp --stdio` with no address in its environment answers from GAIA's server."""
    _section("gaiacpp over the terminal UI's stdio wire")
    word = secrets.token_hex(4)
    note = installed.work / "note-stdio.txt"
    note.write_text(f"The code word is {word}.\n", encoding="utf-8")
    prompt = f"Read the file {note} and tell me the code word in it."

    def reads(_n: int) -> Optional[str]:
        done = subprocess.run(
            [str(installed.gaiacpp), "--stdio"],
            input=prompt + "\n",
            env=installed.env,
            cwd=str(installed.work),
            capture_output=True,
            text=True,
            timeout=TURN_TIMEOUT_S,
            check=False,
        )
        events = [
            json.loads(line)
            for line in done.stdout.splitlines()
            if line.startswith("{")
        ]
        final = next((e for e in events if e.get("type") in ("final", "error")), {})
        if final.get("type") != "final":
            return f"ended in {final or 'nothing'}: {done.stderr[-300:]}"
        answer = final.get("answer") or ""
        return None if word in answer else f"no code word in: {answer[:300]}"

    _try("reads the planted fact", reads)
