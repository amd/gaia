# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The terminal UI itself, on a real model, on a real Strix Halo.

Every other run of the TUI talks to a fake model server, and the hardware lane
only imitated it by running ``gaiacpp --stdio``. This launches the real TUI
under a pty in a new user's HOME, after ``gaia init`` set up GAIA's own Lemonade
with Gemma and gaiacpp chosen, waits until its readiness gate lets it into chat,
types a question about a file, and checks the answer on its screen.

Driven through the TUI's loopback control API with the same helpers the TUI MCP
server uses, so it waits on the TUI's own state and never sleeps for a turn.

Opt-in like the rest of tests/hardware: ``GAIA_HW_RUN=1``, or
``GAIA_HW_REQUIRE=1`` in CI, which fails instead of skipping. It needs
``GAIA_TEST_GAIACPP`` (the gaiacpp to run) and ``GAIA_TEST_TUI`` (the TUI).
"""

from __future__ import annotations

import os
import secrets
import string
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from halo_harness import (  # noqa: E402
    GEMMA,
    Scenario,
    amdgpu_present,
    artifacts_dir,
    evidence,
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
elif not os.environ.get("GAIA_TEST_TUI"):
    _MISSING = "set GAIA_TEST_TUI to the terminal UI binary to test"
if _MISSING:
    if os.environ.get("GAIA_HW_REQUIRE") == "1":
        raise RuntimeError(f"GAIA_HW_REQUIRE=1 but this machine cannot run: {_MISSING}")
    pytestmark.append(pytest.mark.skip(reason=_MISSING))

ATTEMPTS = int(os.environ.get("GAIA_HW_ATTEMPTS") or 2)
#: The readiness gate starts the daemon and the agent; a cold model load follows.
READY_MS = 8 * 60 * 1000
#: One turn on a real model, a cold load included.
TURN_MS = 5 * 60 * 1000


class _Drain(threading.Thread):
    """Read the pty so the TUI never blocks writing frames nobody shows."""

    def __init__(self, fd: int):
        super().__init__(daemon=True)
        self.fd = fd

    def run(self) -> None:
        while True:
            try:
                if not os.read(self.fd, 65536):
                    return
            except OSError:
                return


class LiveTUI:
    """The TUI under a 120x40 pty, in the scenario's HOME, with its control API on."""

    def __init__(self, scenario: Scenario, cwd: Path):
        import fcntl
        import pty
        import struct
        import termios

        self.scenario = scenario
        self.home = scenario.root / "tui"
        self.home.mkdir()
        binary = Path(os.environ["GAIA_TEST_TUI"]).resolve()
        if not binary.is_file():
            raise RuntimeError(f"GAIA_TEST_TUI names {binary}: not a file")
        controller, follower = pty.openpty()
        fcntl.ioctl(follower, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        env = {
            **scenario.env,
            "GAIA_TUI_HOME": str(self.home),
            "GAIA_MEMORY_DB": str(scenario.root / "tui-memory.db"),
            "GAIA_GAIACPP_PATH": str(Path(os.environ["GAIA_TEST_GAIACPP"]).resolve()),
            # The TUI runs the installed `gaia` for its daemon.
            "PATH": os.pathsep.join(
                [str(scenario.gaia_bin.parent), scenario.env.get("PATH", "")]
            ),
            "TERM": "xterm-256color",
        }
        self.log = open(scenario.root / "tui.stderr.log", "ab")  # noqa: SIM115
        self.proc = subprocess.Popen(
            [str(binary), "--control"],
            stdin=follower,
            stdout=follower,
            stderr=self.log,
            env=env,
            cwd=str(cwd),
            close_fds=True,
        )
        os.close(follower)
        self.controller = controller
        _Drain(controller).start()
        control = self.home / "control.json"
        deadline = time.monotonic() + 60
        while not control.exists():
            if self.proc.poll() is not None:
                raise AssertionError(
                    f"the TUI exited {self.proc.returncode} before its control API "
                    f"came up; its stderr is in {self.log.name}"
                )
            if time.monotonic() > deadline:
                raise AssertionError(f"the TUI wrote no {control} within 60 s")
            time.sleep(0.2)

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        os.close(self.controller)
        self.log.close()


@pytest.fixture(scope="module")
def tui(monkeypatch_module):
    """A new user's GAIA set up with gaiacpp, and the TUI running over it."""
    from gaia.mcp.servers import tui_mcp

    scenario = Scenario("tui")
    work = scenario.root / "work"
    work.mkdir()
    gaiacpp = {"GAIA_GAIACPP_PATH": str(Path(os.environ["GAIA_TEST_GAIACPP"]))}
    live: Optional[LiveTUI] = None
    try:
        # Chosen before init, so init fetches no larger model.
        scenario.gaia("config", "set", "default_model", GEMMA)
        scenario.gaia("config", "set", "flagship_agent", "gaiacpp")
        scenario.gaia(
            "init",
            "--profile",
            "minimal",
            "--gaia-lemonade",
            "--yes",
            timeout=3600,
            extra_env=gaiacpp,
        )
        live = LiveTUI(scenario, work)
        monkeypatch_module.setenv(tui_mcp.ENV_TUI_HOME, str(live.home))
        yield live, work, tui_mcp
    finally:
        if live is not None:
            live.stop()
        killed = scenario.cleanup()
        evidence(f"- tui cleanup: force-killed {killed or 'nothing'}")


@pytest.fixture(scope="module")
def monkeypatch_module():
    patch = pytest.MonkeyPatch()
    yield patch
    patch.undo()


def _ok(result: dict, what: str) -> dict:
    assert result.get("status") != "error", f"{what}: {result}"
    return result


def _save(tui_mcp, name: str) -> None:
    """Keep what the screen showed, as text and as a picture, for the artifacts."""
    out = artifacts_dir()
    out.mkdir(parents=True, exist_ok=True)
    plain = tui_mcp._screen().get("screen", "")
    (out / f"tui-{name}.txt").write_text(plain, encoding="utf-8")
    info, error = tui_mcp._discovered()
    if error is None:
        reply = tui_mcp._raw_request(info, "get", "/screen", params={"format": "svg"})
        (out / f"tui-{name}.svg").write_bytes(reply.content)


def _word() -> str:
    """A lowercase code word of letters only, so its capitals differ from it.

    Not hex: a model may call a hex string a number with nothing to capitalize.
    """
    return "".join(secrets.choice(string.ascii_lowercase) for _ in range(8))


def test_the_tui_reaches_chat_and_answers_from_a_real_model(tui):
    _live, work, tui_mcp = tui
    evidence()
    evidence("### The terminal UI on a real model")
    evidence()
    _ok(tui_mcp._resize(120, 40), "resize")
    ready = tui_mcp._wait_for(state={"view": "chat"}, timeout_ms=READY_MS)
    if not ready.get("matched"):
        _save(tui_mcp, "not-ready")
        state = tui_mcp._status().get("state", {})
        pytest.fail(
            f"the TUI never reached chat: view {state.get('view')}, blocker "
            f"{state.get('blocker')}; the screen is in the artifacts"
        )
    evidence("- PASS: the readiness gate let the TUI into chat")

    problems = []
    for n in range(1, ATTEMPTS + 1):
        word = _word()
        note = work / f"note-{n}.txt"
        note.write_text(f"The code word is {word}.\n", encoding="utf-8")
        _ok(
            tui_mcp._send_text(
                f"Read the file {note} and tell me the code word in it, in capital letters."
            ),
            "type the question",
        )
        _ok(tui_mcp._send_keys(["enter"]), "send it")
        # Capitals: the file's own text, shown in a tool's output, cannot match.
        answered = tui_mcp._wait_for(contains=word.upper(), timeout_ms=TURN_MS)
        _save(tui_mcp, f"turn-{n}")
        if answered.get("matched"):
            evidence(
                f"- PASS: the TUI showed the code word (attempt {n} of {ATTEMPTS})"
            )
            return
        problems.append(f"attempt {n}: no {word} on screen")
        # Let the turn end before the next question.
        tui_mcp._wait_for(state={"streaming": False}, timeout_ms=TURN_MS)
    evidence(f"- FAIL: the TUI answered from the file: {' | '.join(problems)}")
    pytest.fail(f"the TUI never showed the code word: {' | '.join(problems)}")
