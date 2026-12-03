"""The tree kill launches System32's taskkill, never one found in the cwd."""

import os
import subprocess

import pytest

from gaia.agents.tools import command_timeouts
from gaia.agents.tools.command_timeouts import _taskkill_exe, terminate_process_tree


class _FakeProcess:
    pid = 4242

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0

    def communicate(self, timeout=None):
        return "", ""


def _fake_root(tmp_path, with_exe=True):
    system32 = tmp_path / "Windows" / "System32"
    system32.mkdir(parents=True)
    if with_exe:
        (system32 / "taskkill.exe").write_bytes(b"")
    return tmp_path / "Windows"


def test_taskkill_is_resolved_under_systemroot(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    monkeypatch.setenv("SystemRoot", str(root))
    assert _taskkill_exe() == os.path.join(str(root), "System32", "taskkill.exe")
    assert os.path.isabs(_taskkill_exe())


@pytest.mark.parametrize("root", ["", None])
def test_missing_systemroot_fails_loudly(monkeypatch, root):
    if root is None:
        monkeypatch.delenv("SystemRoot", raising=False)
    else:
        monkeypatch.setenv("SystemRoot", root)
    with pytest.raises(FileNotFoundError, match="SystemRoot"):
        _taskkill_exe()


def test_taskkill_in_cwd_is_never_used(tmp_path, monkeypatch):
    """A taskkill.exe planted in the working folder must not be the one run."""
    root = _fake_root(tmp_path, with_exe=False)
    planted = tmp_path / "project"
    planted.mkdir()
    (planted / "taskkill.exe").write_bytes(b"")
    monkeypatch.chdir(planted)
    monkeypatch.setenv("SystemRoot", str(root))
    with pytest.raises(FileNotFoundError, match="System32"):
        _taskkill_exe()


def test_tree_kill_passes_absolute_argv0(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    monkeypatch.setenv("SystemRoot", str(root))
    monkeypatch.setattr(command_timeouts.os, "name", "nt")
    calls = []

    def _run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(command_timeouts.subprocess, "run", _run)
    terminate_process_tree(_FakeProcess())
    assert calls, "taskkill was never launched"
    argv0 = calls[0][0]
    assert os.path.isabs(argv0)
    assert argv0.lower().endswith(os.path.join("system32", "taskkill.exe").lower())
    assert calls[0][1:] == ["/F", "/T", "/PID", "4242"]


def test_unresolvable_taskkill_logs_and_still_kills_child(monkeypatch, caplog):
    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.setattr(command_timeouts.os, "name", "nt")
    monkeypatch.setattr(
        command_timeouts.subprocess,
        "run",
        lambda *a, **k: pytest.fail("taskkill must not run by bare name"),
    )
    killed = []
    proc = _FakeProcess()
    proc.kill = lambda: killed.append(True)
    with caplog.at_level("WARNING"):
        terminate_process_tree(proc)
    assert killed == [True]
    assert "Could not kill the process tree" in caplog.text
