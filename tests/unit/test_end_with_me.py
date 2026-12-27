# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A process tied to its owner ends when the owner does, even if it is killed.

A killed daemon left GAIA's model server running with its model loaded, and
nothing to stop it until GAIA was started again.
"""

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import psutil
import pytest

SRC = Path(__file__).resolve().parents[2] / "src"

#: Starts a server that starts a backend, ties the server, then waits or exits.
OWNER = textwrap.dedent("""
    import subprocess, sys, time
    sys.path.insert(0, sys.argv[1])
    from gaia.utils.end_with_me import end_with_me
    from gaia.utils.terminal import background_popen_kwargs

    SERVER = (
        "import subprocess, sys, time;"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']);"
        "print(p.pid, flush=True); time.sleep(120)"
    )

    # Not a venv's python.exe: on Windows that launcher gives its child its own job.
    PYTHON = getattr(sys, "_base_executable", None) or sys.executable

    def start():
        p = subprocess.Popen(
            [PYTHON, "-c", SERVER],
            stdout=subprocess.PIPE, text=True, **background_popen_kwargs(),
        )
        return p, int(p.stdout.readline())

    server, backend = start()
    if "tie" in sys.argv:
        end_with_me(server.pid)
        end_with_me(server.pid)
    if "replace" in sys.argv:
        import psutil
        for pid in (backend, server.pid):
            psutil.Process(pid).kill()
        server.wait()
        server, backend = start()
        end_with_me(server.pid)
    print(server.pid, backend, flush=True)
    if "exit" not in sys.argv:
        time.sleep(120)
""")


@pytest.fixture(autouse=True)
def _own_home(tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE", "GAIA_HOME"):
        monkeypatch.setenv(name, str(tmp_path))


def _run_owner(*how):
    owner = subprocess.Popen(
        [sys.executable, "-c", OWNER, str(SRC), *how],
        stdout=subprocess.PIPE,
        text=True,
        env=dict(os.environ),
    )
    line = owner.stdout.readline().split()
    assert len(line) == 2, f"owner did not start its server (exit {owner.poll()})"
    return owner, [psutil.Process(int(pid)) for pid in line]


def _running(proc):
    try:
        return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _all_gone(procs, timeout=15.0):
    deadline = time.monotonic() + timeout
    while any(_running(p) for p in procs):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.1)
    return True


def _clean_up(owner, procs):
    for p in [*procs, owner]:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
    owner.wait(10)
    owner.stdout.close()


def _kill(owner):
    # A venv's python.exe on Windows is a launcher; the interpreter is its child.
    for child in psutil.Process(owner.pid).children():
        if "end_with_me" in " ".join(child.cmdline()):
            child.kill()
    owner.kill()


@pytest.mark.parametrize("how", [("tie",), ("tie", "replace")])
def test_a_killed_owner_takes_the_server_and_its_backend_with_it(how):
    owner, procs = _run_owner(*how)
    try:
        time.sleep(1)
        assert all(_running(p) for p in procs), "ended while its owner still ran"
        _kill(owner)
        assert _all_gone(procs)
    finally:
        _clean_up(owner, procs)


def test_an_untied_server_outlives_its_owner():
    """The state the tie exists for, so the test above can't pass by accident."""
    owner, procs = _run_owner()
    try:
        _kill(owner)
        assert not _all_gone(procs, timeout=3)
    finally:
        _clean_up(owner, procs)


def test_an_owner_that_exits_normally_takes_the_server_with_it():
    owner, procs = _run_owner("tie", "exit")
    try:
        assert _all_gone(procs)
    finally:
        _clean_up(owner, procs)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX guard")
def test_a_padded_start_time_is_still_the_same_process(tmp_path):
    """macOS pads ``ps -o lstart=`` with spaces, which read as another process."""
    from gaia.utils.end_with_me import _STARTED_SH

    ps = tmp_path / "ps"
    ps.write_text("#!/bin/sh\necho 'Wed Dec 16 17:00:00 2026    '\n", encoding="utf-8")
    ps.chmod(0o755)
    script = _STARTED_SH.replace("/proc/self/stat", "/nowhere")
    mark = subprocess.run(
        ["/bin/sh", "-c", script + 'started "$1"', "sh", "1"],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}"},
    ).stdout
    assert mark == "Wed Dec 16 17:00:00 2026\n"


def test_a_process_that_is_gone_is_an_error():
    from gaia.utils.end_with_me import end_with_me

    done = subprocess.Popen([sys.executable, "-c", ""])
    done.wait()
    with pytest.raises(psutil.NoSuchProcess):
        end_with_me(done.pid)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job object lifetime")
def test_exited_process_with_an_open_handle_cannot_join_the_job():
    from gaia.utils.end_with_me import _assign

    with subprocess.Popen([sys.executable, "-c", ""]) as done:
        done.wait(timeout=15)
        with pytest.raises(psutil.NoSuchProcess) as exc:
            _assign(done.pid)
        assert exc.value.pid == done.pid


@pytest.mark.parametrize("wait", [258, 0xFFFFFFFF])  # WAIT_TIMEOUT, WAIT_FAILED
def test_windows_job_assignment_keeps_the_original_error_for_a_live_process(
    monkeypatch, wait
):
    import ctypes
    from unittest.mock import Mock

    import gaia.utils.end_with_me as guard

    kernel = Mock()
    kernel.OpenProcess.return_value = 123
    kernel.AssignProcessToJobObject.return_value = False
    kernel.WaitForSingleObject.return_value = wait
    monkeypatch.setattr(guard, "_job", lambda: (kernel, 456))
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    denied = PermissionError("cannot assign this process")
    win_error = Mock(return_value=denied)
    monkeypatch.setattr(ctypes, "WinError", win_error, raising=False)
    with pytest.raises(PermissionError) as exc:
        guard._assign(789)
    assert exc.value is denied
    win_error.assert_called_once_with(5)
    kernel.WaitForSingleObject.assert_called_once_with(123, 0)
    kernel.CloseHandle.assert_called_once_with(123)


def test_windows_child_exiting_during_enumeration_does_not_drop_its_siblings(
    monkeypatch,
):
    from unittest.mock import Mock

    import gaia.utils.end_with_me as guard

    server = Mock()
    server.children.return_value = [Mock(pid=21), Mock(pid=22)]
    monkeypatch.setattr(guard.psutil, "Process", lambda pid: server)
    assign = Mock(side_effect=[None, psutil.NoSuchProcess(21), None])
    monkeypatch.setattr(guard, "_assign", assign)
    guard._join_job(20)
    assert [call.args[0] for call in assign.call_args_list] == [20, 21, 22]
