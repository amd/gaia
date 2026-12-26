# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Speaker separation runs in a child: sherpa-onnx holds the GIL for minutes."""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from gaia.audio import diarize
from gaia.tool_cancellation import ToolCancelled, set_tool_cancel_event


class _Child:
    """A stand-in process that writes what the real child would, or never ends."""

    def __init__(
        self, argv, stderr, *, code=0, said="", finishes=True, writes=True, **kwargs
    ):
        self.argv = argv
        self.env = kwargs.get("env") or {}
        self.returncode = None
        self.killed = False
        self._code, self._finishes = code, finishes
        if finishes:
            if code == 0 and writes:
                spans = [{"start": 0.0, "end": 2.5, "speaker": "Speaker 1"}]
                with open(argv[4], "w", encoding="utf-8") as out:
                    json.dump(spans, out)
            stderr.write(said)

    def wait(self, timeout=None):
        if self._finishes or self.killed:
            self.returncode = self._code if not self.killed else -9
            return self.returncode
        raise subprocess.TimeoutExpired(self.argv, timeout)

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True


def _launch(**behaviour):
    made = []

    def popen(argv, **kwargs):
        made.append(_Child(argv, kwargs["stderr"], env=kwargs.get("env"), **behaviour))
        return made[-1]

    return popen, made


def test_spans_come_back_from_the_child(tmp_path):
    popen, made = _launch()
    with patch.object(diarize.subprocess, "Popen", side_effect=popen):
        spans = diarize.diarize_in_child(tmp_path / "a.wav", num_speakers=2)

    assert spans == [diarize.SpeakerSpan(0.0, 2.5, "Speaker 1")]
    assert made[0].argv[:3] == [sys.executable, "-m", "gaia.audio.diarize"]
    assert made[0].argv[5] == "2"


def test_the_childs_own_error_is_what_the_caller_sees(tmp_path):
    popen, _ = _launch(code=3, said="noise\nNo such audio file: a.wav\n")
    with patch.object(diarize.subprocess, "Popen", side_effect=popen):
        with pytest.raises(diarize.DiarizationError, match="No such audio file"):
            diarize.diarize_in_child(tmp_path / "a.wav")


def test_a_silent_crash_still_says_something(tmp_path):
    popen, _ = _launch(code=-1073741819)
    with patch.object(diarize.subprocess, "Popen", side_effect=popen):
        with pytest.raises(diarize.DiarizationError, match="exited with code"):
            diarize.diarize_in_child(tmp_path / "a.wav")


def test_stop_kills_the_child(tmp_path):
    popen, made = _launch(finishes=False)
    cancelled = threading.Event()
    cancelled.set()
    set_tool_cancel_event(cancelled)
    try:
        with patch.object(diarize.subprocess, "Popen", side_effect=popen):
            with pytest.raises(ToolCancelled):
                diarize.diarize_in_child(tmp_path / "a.wav")
    finally:
        set_tool_cancel_event(None)

    assert made[0].killed


def test_any_other_way_out_of_the_wait_kills_the_child_too(tmp_path):
    popen, made = _launch(finishes=False)

    def boom():
        raise KeyboardInterrupt

    with patch.object(diarize.subprocess, "Popen", side_effect=popen):
        with patch.object(diarize, "current_cancel_event", side_effect=boom):
            with pytest.raises(KeyboardInterrupt):
                diarize.diarize_in_child(tmp_path / "a.wav")

    assert made[0].killed


def test_a_child_that_already_ended_is_not_killed(tmp_path):
    popen, made = _launch()
    with patch.object(diarize.subprocess, "Popen", side_effect=popen):
        diarize.diarize_in_child(tmp_path / "a.wav")

    assert not made[0].killed


def test_the_child_entry_point_reports_errors_on_stderr(tmp_path, capsys):
    missing = diarize.DiarizationError("No such audio file: missing.wav")
    with patch.object(diarize, "diarize", side_effect=missing):
        code = diarize._child_main(
            [str(tmp_path / "missing.wav"), str(tmp_path / "o.json"), "0", "0.65"]
        )

    assert code == 3
    assert "No such audio file" in capsys.readouterr().err


def test_a_child_that_imports_another_gaia_fails_loudly(tmp_path):
    """It exited 0 with no result when it picked up a different install."""
    popen, _ = _launch(writes=False)
    with patch.object(diarize.subprocess, "Popen", side_effect=popen):
        with pytest.raises(diarize.DiarizationError, match="no result"):
            diarize.diarize_in_child(tmp_path / "a.wav")


def test_the_child_imports_this_copy_of_gaia(tmp_path):
    popen, made = _launch()
    with patch.object(diarize.subprocess, "Popen", side_effect=popen):
        diarize.diarize_in_child(tmp_path / "a.wav")

    here = str(Path(diarize.__file__).resolve().parents[2])
    assert made[0].env["PYTHONPATH"].split(os.pathsep)[0] == here


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(diarize.sys, "frozen", True, raising=False)


def test_a_frozen_build_still_diarizes_in_a_child(tmp_path, frozen):
    """In-process, a long recording starved the agent's keepalives past the
    relay's idle timeout and the turn failed after transcribing."""
    popen, made = _launch()
    with patch.object(diarize, "diarize", side_effect=AssertionError("in-process")):
        with patch.object(diarize.subprocess, "Popen", side_effect=popen):
            spans = diarize.diarize_in_child(tmp_path / "a.wav")

    assert spans == [diarize.SpeakerSpan(0.0, 2.5, "Speaker 1")]
    assert made[0].argv[:3] == [sys.executable, "-m", "gaia.audio.diarize"]


def test_a_frozen_child_reuses_this_bundle(tmp_path, frozen):
    """A one-file binary relaunched without the bundle's env unpacks itself again."""
    popen, _ = _launch()
    with patch.object(diarize, "child_env", return_value={}) as env:
        with patch.object(diarize.subprocess, "Popen", side_effect=popen):
            diarize.diarize_in_child(tmp_path / "a.wav")

    env.assert_called_once_with(relaunch_self=True, extra={"PYTHONPATH": ""})


def test_a_frozen_child_ignores_another_gaia_on_pythonpath(
    tmp_path, frozen, monkeypatch
):
    """The binary's -m runner would import a source tree ahead of its bundle."""
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "other-gaia" / "src"))
    popen, made = _launch()
    with patch.object(diarize.subprocess, "Popen", side_effect=popen):
        diarize.diarize_in_child(tmp_path / "a.wav")

    assert made[0].env["PYTHONPATH"] == ""


def test_stop_kills_a_frozen_child(tmp_path, frozen):
    popen, made = _launch(finishes=False)
    cancelled = threading.Event()
    cancelled.set()
    set_tool_cancel_event(cancelled)
    try:
        with patch.object(diarize.subprocess, "Popen", side_effect=popen):
            with pytest.raises(ToolCancelled):
                diarize.diarize_in_child(tmp_path / "a.wav")
    finally:
        set_tool_cancel_event(None)

    assert made[0].killed


_GAIA_ENTRY = (
    "import sys; from gaia.frozen import dispatch; sys.exit(dispatch(sys.argv[1:]))"
)
_AGENT_ENTRY = (
    "import sys; from gaiapy.python_runner import dispatch; "
    "sys.exit(dispatch(sys.argv[1:]))"
)


@pytest.mark.parametrize("entry", [_GAIA_ENTRY, _AGENT_ENTRY], ids=["gaia", "agent"])
def test_each_frozen_entry_runs_the_child_not_its_own_cli(tmp_path, entry):
    """Both shipped binaries hand ``-m gaia.audio.diarize`` to the child's main."""
    env = diarize._child_env_with_this_gaia()
    if entry is _AGENT_ENTRY:
        gaiapy = pytest.importorskip("gaiapy")
        agent_pkg = str(Path(gaiapy.__file__).resolve().parents[1])
        env["PYTHONPATH"] = os.pathsep.join([env["PYTHONPATH"], agent_pkg])
    spans_file = tmp_path / "spans.json"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            entry,
            "-m",
            "gaia.audio.diarize",
            str(tmp_path / "missing.wav"),
            str(spans_file),
            "0",
            "0.65",
        ],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=120,
        check=False,
    )

    # 3 is _child_main's DiarizationError exit: the child ran and said why.
    assert result.returncode == 3, result.stderr
    assert result.stderr.strip()
    assert not spans_file.exists()
