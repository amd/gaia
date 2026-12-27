# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Agent UI backend ends itself once the app that started it is gone."""

import subprocess
import sys
import threading
import time

import psutil
import pytest

from gaia.daemon.instance import pid_alive
from gaia.ui import app_watch

_SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


def _wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def sleeper():
    proc = subprocess.Popen(_SLEEP)
    yield proc
    if proc.poll() is None:
        proc.kill()
        proc.wait()


def test_fires_once_the_app_exits(sleeper):
    gone = threading.Event()
    stop = threading.Event()
    app_watch.watch_app(sleeper.pid, gone.set, poll_seconds=0.05, stop=stop)
    try:
        assert not gone.wait(0.5), "fired while the app was still running"
        sleeper.kill()
        sleeper.wait()
        assert gone.wait(5), "did not notice the app had exited"
    finally:
        stop.set()


def test_an_app_already_gone_ends_the_backend_at_once(monkeypatch):
    proc = subprocess.Popen(_SLEEP)
    pid = proc.pid
    proc.kill()
    proc.wait()

    # A busy runner can hand the freed pid to a new process at once.
    def no_such_process(p):
        raise psutil.NoSuchProcess(p)

    monkeypatch.setattr(psutil, "Process", no_such_process)
    gone = threading.Event()
    assert app_watch.watch_app(pid, gone.set, poll_seconds=0.05) is None
    assert gone.is_set()


def test_a_reused_pid_does_not_keep_the_backend_alive(sleeper, monkeypatch):
    """A new process with the app's old pid has another start time."""
    real = psutil.Process.create_time
    calls = {"n": 0}

    def create_time(self):
        calls["n"] += 1
        return real(self) + (0 if calls["n"] == 1 else 1000)

    monkeypatch.setattr(psutil.Process, "create_time", create_time)
    gone = threading.Event()
    stop = threading.Event()
    app_watch.watch_app(sleeper.pid, gone.set, poll_seconds=0.05, stop=stop)
    try:
        assert gone.wait(5)
    finally:
        stop.set()


@pytest.mark.parametrize(
    "raw, expected", [("", None), ("1234", 1234), ("abc", None), ("0", None)]
)
def test_reads_the_app_pid_from_the_environment(monkeypatch, raw, expected):
    monkeypatch.setenv("GAIA_APP_PID", raw)
    assert app_watch.app_pid_from_env() == expected


@pytest.mark.parametrize(
    "cmdline, shared",
    [
        (["C:\\py\\python.exe", "-m", "gaia.daemon"], True),
        (["/usr/bin/gaia", "daemon", "start"], True),
        (["C:\\Users\\me\\.gaia\\lemonade\\lemond.exe", "--port", "13305"], True),
        (["C:\\py\\python.exe", "-m", "my_mcp_server"], False),
        (["ngrok", "http", "4200"], False),
    ],
)
def test_shared_servers_are_spared(cmdline, shared):
    class Proc:
        def cmdline(self):
            return cmdline

    assert app_watch._is_shared_server(Proc()) is shared


_PARENT = """
import subprocess, sys, time
kids = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) for _ in range(2)]
print(" ".join(str(k.pid) for k in kids), flush=True)
time.sleep(60)
"""


def _gone(pid):
    # On POSIX a stopped child stays a zombie until its parent reaps it.
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def test_stops_its_own_children_but_not_a_shared_server(monkeypatch):
    parent = subprocess.Popen(
        [sys.executable, "-c", _PARENT], stdout=subprocess.PIPE, text=True
    )
    own, shared = (int(p) for p in parent.stdout.readline().split())
    try:
        monkeypatch.setattr(app_watch, "_is_shared_server", lambda p: p.pid == shared)
        assert app_watch.stop_own_children(psutil.Process(parent.pid)) >= 1
        assert _wait_until(lambda: _gone(own))
        assert psutil.pid_exists(shared)
    finally:
        for pid in (own, shared):
            try:
                psutil.Process(pid).kill()
            except psutil.NoSuchProcess:
                pass
        parent.kill()
        parent.wait()


@pytest.mark.skipif(sys.platform != "win32", reason="the cost is Windows-only")
def test_the_watch_never_reads_a_status_on_windows(sleeper, monkeypatch):
    """psutil's status() there lists every thread on the PC, every two seconds."""
    asked, checks = [], []
    checked, gone, stop = threading.Event(), threading.Event(), threading.Event()
    real = psutil.Process.create_time

    def create_time(self):
        checks.append(1)
        if len(checks) > 3:
            checked.set()
        return real(self)

    monkeypatch.setattr(psutil.Process, "create_time", create_time)
    monkeypatch.setattr(psutil.Process, "status", lambda self: asked.append(self.pid))
    app_watch.watch_app(sleeper.pid, gone.set, poll_seconds=0.02, stop=stop)
    try:
        assert checked.wait(10)
        assert not asked and not gone.is_set()
    finally:
        stop.set()


def test_an_exited_process_its_parent_still_holds_is_not_alive(sleeper):
    """An open handle on Windows, a zombie on Linux and macOS."""
    assert pid_alive(sleeper.pid)
    sleeper.kill()
    # Not wait()ed for, so it stays a zombie where those exist.
    assert _wait_until(lambda: not pid_alive(sleeper.pid))


def test_the_watch_fires_for_an_app_nobody_reaped(sleeper):
    gone, stop = threading.Event(), threading.Event()
    app_watch.watch_app(sleeper.pid, gone.set, poll_seconds=0.05, stop=stop)
    try:
        sleeper.kill()
        assert gone.wait(5)
    finally:
        stop.set()
