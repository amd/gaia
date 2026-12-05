"""The tree kills launch System32's taskkill, never one found in the cwd."""

import os
import subprocess
import sys

import pytest

from gaia.agents.tools import command_timeouts
from gaia.agents.tools.command_timeouts import terminate_process_tree
from gaia.utils import process_tree
from gaia.utils.process_tree import taskkill_exe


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
    assert taskkill_exe() == os.path.join(str(root), "System32", "taskkill.exe")
    assert os.path.isabs(taskkill_exe())


@pytest.mark.parametrize("root", ["", None])
def test_missing_systemroot_fails_loudly(monkeypatch, root):
    if root is None:
        monkeypatch.delenv("SystemRoot", raising=False)
    else:
        monkeypatch.setenv("SystemRoot", root)
    with pytest.raises(FileNotFoundError, match="SystemRoot"):
        taskkill_exe()


def test_taskkill_in_cwd_is_never_used(tmp_path, monkeypatch):
    """A taskkill.exe planted in the working folder must not be the one run."""
    root = _fake_root(tmp_path, with_exe=False)
    planted = tmp_path / "project"
    planted.mkdir()
    (planted / "taskkill.exe").write_bytes(b"")
    monkeypatch.chdir(planted)
    monkeypatch.setenv("SystemRoot", str(root))
    with pytest.raises(FileNotFoundError, match="System32"):
        taskkill_exe()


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


@pytest.mark.skipif(os.name != "nt", reason="taskkill runs only on Windows")
def test_kill_tree_runs_system32_taskkill_not_the_cwd_one(tmp_path, monkeypatch):
    """`gaia -p --attempts` and the eval runner kill trees from the user's folder."""
    planted = tmp_path / "project"
    planted.mkdir()
    (planted / "taskkill.exe").write_bytes(b"")
    monkeypatch.chdir(planted)
    real_run = subprocess.run
    calls = []

    def _run(argv, **kwargs):
        calls.append(argv)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(process_tree.subprocess, "run", _run)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    process_tree.kill_tree(proc)
    assert proc.poll() is not None
    assert calls, "taskkill was never launched"
    assert os.path.isabs(calls[0][0])
    assert os.path.dirname(calls[0][0]).lower().endswith("system32")


def test_kill_tree_without_taskkill_still_kills_the_child(monkeypatch, caplog):
    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.setattr(
        process_tree.subprocess,
        "run",
        lambda *a, **k: pytest.fail("taskkill must not run by bare name"),
    )
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with caplog.at_level("ERROR"):
        process_tree.kill_tree(proc)
    assert proc.poll() is not None
    if os.name == "nt":
        assert "taskkill unavailable" in caplog.text
