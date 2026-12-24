# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The core smoke test waits briefly for a scanner to let go of its exe copy."""

import importlib.util
from pathlib import Path

import pytest

SMOKE_TEST = Path(__file__).resolve().parents[3] / "installer/core/smoke_test.py"


@pytest.fixture
def smoke(monkeypatch):
    spec = importlib.util.spec_from_file_location("core_smoke_unlink", SMOKE_TEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.waits = []
    monkeypatch.setattr(module.time, "sleep", module.waits.append)
    return module


class _Exe:
    """A path whose delete raises each queued error, then succeeds."""

    def __init__(self, *errors):
        self.errors = list(errors)
        self.calls = 0

    def unlink(self):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)


def _denied(winerror):
    error = PermissionError(13, "in use")
    error.winerror = winerror
    return error


def test_a_briefly_held_exe_is_deleted_once_it_is_released(smoke):
    exe = _Exe(_denied(32), _denied(32))
    smoke.unlink_when_released(exe)
    assert exe.calls == 3
    assert len(smoke.waits) == 2


def test_an_exe_denied_just_after_it_exits_is_retried(smoke):
    exe = _Exe(_denied(5), _denied(5))
    smoke.unlink_when_released(exe)
    assert exe.calls == 3
    assert len(smoke.waits) == 2


def test_an_exe_held_for_good_still_fails_after_the_last_try(smoke):
    exe = _Exe(*[_denied(32)] * 100)
    with pytest.raises(PermissionError) as raised:
        smoke.unlink_when_released(exe)
    assert raised.value.winerror == 32
    assert exe.calls == smoke.UNLINK_ATTEMPTS
    assert len(smoke.waits) == smoke.UNLINK_ATTEMPTS - 1
    assert 30 <= sum(smoke.waits) <= 32


@pytest.mark.parametrize(
    "error", [_denied(33), _denied(2), PermissionError(13, "denied")]
)
def test_any_other_error_is_not_retried(smoke, error):
    exe = _Exe(error)
    with pytest.raises(PermissionError):
        smoke.unlink_when_released(exe)
    assert exe.calls == 1
    assert smoke.waits == []


def test_the_gaia_mcp_check_deletes_its_copy_through_the_retry(
    smoke, tmp_path, monkeypatch
):
    exe = tmp_path / "gaia.exe"
    exe.write_bytes(b"exe")
    checks = smoke.Smoke.__new__(smoke.Smoke)
    checks.exe, checks.env = exe, {}
    ok = smoke.subprocess.CompletedProcess([], 0, "MCP Bridge", "")
    monkeypatch.setattr(checks, "run", lambda *a, **k: ok, raising=False)
    monkeypatch.setattr(checks, "check", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(smoke.subprocess, "run", lambda *a, **k: ok)
    deleted = []
    monkeypatch.setattr(smoke, "unlink_when_released", deleted.append)
    checks.relaunch_forms()
    assert deleted == [tmp_path / "gaia-mcp.exe"]
