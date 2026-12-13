# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A hardware-lane command that times out says where it stalled.

The Strix Halo lane's `gaia init` once ran 30 minutes and the harness dropped
everything it had printed, so nothing showed which step it was on.
"""

import os
import sys
import time
from pathlib import Path

import psutil
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware"))

import halo_harness  # noqa: E402

STALLS = (
    "import subprocess, sys, time\n"
    "print('step 3 of 5: installing', flush=True)\n"
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
    "time.sleep(600)\n"
)


def _scenario(tmp_path):
    s = object.__new__(halo_harness.Scenario)
    s.env = dict(os.environ)
    s.home = tmp_path
    return s


def test_a_timeout_reports_output_and_what_was_running(tmp_path):
    with pytest.raises(AssertionError) as raised:
        _scenario(tmp_path).run([sys.executable, "-c", STALLS], timeout=5)
    message = str(raised.value)
    assert "still running after 5 s" in message
    assert "step 3 of 5: installing" in message
    assert "time.sleep(600)" in message  # the child it was waiting on


def test_a_timeout_leaves_no_process_behind(tmp_path):
    before = {p.pid for p in psutil.Process().children(recursive=True)}
    with pytest.raises(AssertionError):
        _scenario(tmp_path).run([sys.executable, "-c", STALLS], timeout=5)
    # Windows can keep a killed process in its table for a moment, where it still
    # reports as running; wait for the entry to go instead of failing on it.
    deadline = time.monotonic() + 10
    while True:
        left = [
            p.pid
            for p in psutil.Process().children(recursive=True)
            if p.pid not in before and p.is_running()
        ]
        if not left or time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    assert left == []


def test_a_command_that_finishes_still_returns_its_output(tmp_path):
    result = _scenario(tmp_path).run([sys.executable, "-c", "print('ok')"], timeout=30)
    assert result.returncode == 0
    assert result.output.strip() == "ok"
