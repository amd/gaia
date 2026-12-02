# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The smoke test retries a failed speaker-model download, and nothing else.

GitHub's release downloads intermittently answer HTTP 618, which failed an RC's
diarization smoke on its first attempt. A download failure now gets up to three
attempts with a visible warning; any other diarization failure fails at once.
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"

_spec = importlib.util.spec_from_file_location(
    "gaia_smoke_diarize", PACKAGING / "smoke_test.py"
)
assert _spec and _spec.loader
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)

DOWNLOAD_FAIL = (smoke.DIARIZE_DOWNLOAD_FAILED, "DOWNLOAD_ERROR Could not download x")
MODELS_OK = (0, "MODELS_OK")
DIARIZE_OK = (0, "DIARIZE_OK 2")


@pytest.fixture
def run(monkeypatch):
    """Feed check_diarize a scripted sequence of (exit code, stdout) results."""
    calls: list[str] = []
    waits: list[float] = []
    outcomes: list[tuple[int, str]] = []

    def fake_run_script(_binary, _workdir, body, *_args, **_kw):
        calls.append(body)
        code, out = outcomes.pop(0)
        return subprocess.CompletedProcess([], code, stdout=out, stderr="")

    monkeypatch.setattr(smoke, "_run_script", fake_run_script)
    monkeypatch.setattr(smoke.time, "sleep", waits.append)

    def go(*sequence):
        outcomes.extend(sequence)
        ok = smoke.check_diarize(Path("gaia-agent"))
        assert not outcomes, "check_diarize stopped before using every outcome"
        return ok, calls, waits

    return go


def test_a_transient_download_failure_is_retried_with_a_warning(run, capsys):
    ok, calls, waits = run(DOWNLOAD_FAIL, DOWNLOAD_FAIL, MODELS_OK, DIARIZE_OK)
    assert ok
    assert calls.count(smoke.DIARIZE_MODELS_SCRIPT) == 3
    assert calls[-1] == smoke.DIARIZE_SCRIPT
    assert waits == [30, 60]
    out = capsys.readouterr().out
    assert "::warning::diarize model download failed (attempt 1/3)" in out
    assert "::warning::diarize model download failed (attempt 2/3)" in out


def test_three_failed_downloads_fail_without_a_fourth(run, capsys):
    ok, calls, waits = run(DOWNLOAD_FAIL, DOWNLOAD_FAIL, DOWNLOAD_FAIL)
    assert not ok
    assert calls == [smoke.DIARIZE_MODELS_SCRIPT] * 3
    assert waits == [30, 60]
    assert "did not download after 3 attempts" in capsys.readouterr().out


def test_a_failure_that_is_not_a_download_is_not_retried(run, capsys):
    ok, calls, waits = run((1, "Traceback: Could not unpack the segmentation model"))
    assert not ok
    assert calls == [smoke.DIARIZE_MODELS_SCRIPT]
    assert waits == []
    assert "::warning::" not in capsys.readouterr().out


def test_a_diarization_failure_after_the_download_is_not_retried(run):
    ok, calls, waits = run(MODELS_OK, (1, "Traceback"))
    assert not ok
    assert calls == [smoke.DIARIZE_MODELS_SCRIPT, smoke.DIARIZE_SCRIPT]
    assert waits == []


def test_only_a_download_error_takes_the_retry_exit_code():
    """Any other DiarizationError must re-raise, so it exits 1 and fails at once."""
    script = smoke.DIARIZE_MODELS_SCRIPT
    assert 'startswith("Could not download")' in script
    assert f"sys.exit({smoke.DIARIZE_DOWNLOAD_FAILED})" in script
    assert "raise\n" in script
