# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A scheduled prompt fires on its own and a real model's answer lands in its sink.

Every other scheduler test fakes the agent, so none can see a scheduled run fail
to reach the model it was set up with. This one drives the CLI: schedule a
prompt a minute ahead with a file sink, start `gaia schedule daemon`, and wait
for the model's answer to land in the file.

Opt in with GAIA_RUN_SCHEDULE_LIVE=1. It needs a running Lemonade with the model
downloaded: Gemma-4-E4B by default, or the one GAIA_SCHEDULE_LIVE_MODEL names.
"""

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import pytest

from gaia.schedule.store import (
    ONE_SHOT_COMPLETED,
    ONE_SHOT_FAILED,
    TomlScheduleStore,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("GAIA_RUN_SCHEDULE_LIVE") != "1",
    reason="set GAIA_RUN_SCHEDULE_LIVE=1 to fire a schedule on a real model",
)

MODEL = os.environ.get("GAIA_SCHEDULE_LIVE_MODEL") or "Gemma-4-E4B-it-GGUF"
SRC = Path(__file__).resolve().parents[2] / "src"
#: One minute until it is due, then a model load and one answer.
FIRE_SECONDS = 10 * 60


def _env(home: Path) -> dict:
    """This checkout's GAIA in a new user's home: schedules.toml lives in ~/.gaia."""
    return {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "GAIA_HOME": str(home / ".gaia"),
        "PYTHONPATH": os.pathsep.join(
            p for p in (str(SRC), os.environ.get("PYTHONPATH", "")) if p
        ),
        "PYTHONUTF8": "1",
    }


def _gaia(home: Path, *args: str, timeout: int = 120) -> str:
    proc = subprocess.run(
        [sys.executable, "-m", "gaia.cli", *args],
        env=_env(home),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    assert proc.returncode == 0, (
        f"`gaia {' '.join(args)}` exited {proc.returncode}\n"
        f"--- stdout\n{proc.stdout[-3000:]}\n--- stderr\n{proc.stderr[-3000:]}"
    )
    return proc.stdout


def test_a_scheduled_prompt_fires_and_a_real_model_answers_into_its_sink(tmp_path):
    home = tmp_path / "home"
    (home / ".gaia").mkdir(parents=True)
    sink = tmp_path / "answer.md"
    word = secrets.token_hex(4)
    while not any(c.isalpha() for c in word):
        word = secrets.token_hex(4)

    _gaia(home, "config", "set", "default_model", MODEL)
    _gaia(
        home,
        "schedule",
        "add",
        "--name",
        "live-probe",
        "--at",
        "+1m",
        "--prompt",
        f"Reply with only this code word: {word}",
        "--sink",
        f"file:{sink}",
    )
    assert "live-probe" in _gaia(home, "schedule", "list")

    log = open(tmp_path / "daemon.log", "wb")  # noqa: SIM115
    daemon = subprocess.Popen(
        [sys.executable, "-m", "gaia.cli", "schedule", "daemon"],
        env=_env(home),
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    store = TomlScheduleStore(home / ".gaia" / "schedules.toml")
    state = None
    try:
        deadline = time.monotonic() + FIRE_SECONDS
        while daemon.poll() is None and time.monotonic() < deadline:
            state = store.get("live-probe").state
            if state in (ONE_SHOT_COMPLETED, ONE_SHOT_FAILED):
                break
            time.sleep(2)
    finally:
        if daemon.poll() is None:
            daemon.terminate()
            try:
                daemon.wait(timeout=30)
            except subprocess.TimeoutExpired:
                daemon.kill()
                daemon.wait(timeout=10)
        log.close()
    output = (tmp_path / "daemon.log").read_text("utf-8", errors="replace")
    answer = sink.read_text("utf-8") if sink.exists() else "<no sink file>"
    # The case is up to the model; what is under test is that its answer arrives.
    assert state == ONE_SHOT_COMPLETED and word in answer.lower(), (
        f"the scheduled run never wrote {word} to its sink "
        f"(state {state}, daemon exit {daemon.returncode})\n--- sink\n{answer[-2000:]}\n"
        f"--- daemon\n{output[-4000:]}"
    )
    shown = _gaia(home, "schedule", "show", "live-probe")
    assert "ran_at" in shown, shown
