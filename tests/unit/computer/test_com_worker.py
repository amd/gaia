# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Lifecycle and failure injection for the Windows provider worker."""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from gaia.computer.errors import ComputerError
from gaia.computer.providers.windows._com import ComThread


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "comtypes",
        SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None),
    )
    thread = ComThread()
    yield thread
    thread.close()


def test_missing_dependency_fails_immediately_and_recovers(worker, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "comtypes", None)
        with pytest.raises(ComputerError, match="initialization failed.*comtypes"):
            worker.call(lambda: pytest.fail("no COM"), timeout=2)
    assert worker.call(lambda: 42) == 42


def test_initialization_failure_releases_every_waiter(worker, monkeypatch):
    def fail():
        raise OSError("COM unavailable")

    monkeypatch.setattr(sys.modules["comtypes"], "CoInitialize", fail)

    def invoke(_):
        with pytest.raises(ComputerError, match="COM unavailable"):
            worker.call(lambda: pytest.fail("no COM"), timeout=2)

    with ThreadPoolExecutor(16) as pool:
        list(pool.map(invoke, range(128)))


def test_single_thread_under_contention_and_nested_calls(worker):
    def run(i):
        return worker.call(lambda: (worker.call(threading.get_ident), i))

    with ThreadPoolExecutor(32) as pool:
        values = list(pool.map(run, range(2000)))
    assert len({tid for tid, _ in values}) == 1
    assert [i for _, i in values] == list(range(2000))


def test_pending_timeout_never_executes_and_running_timeout_is_uncertain(worker):
    started, release = threading.Event(), threading.Event()
    events = []

    def block():
        started.set()
        release.wait(5)

    with ThreadPoolExecutor(1) as pool:
        call = pool.submit(worker.call, block, 0.15)
        try:
            assert started.wait(2)
            with pytest.raises(ComputerError, match="may still finish"):
                call.result()
            with pytest.raises(ComputerError, match="did not answer"):
                worker.call(lambda: events.append("late"), timeout=0.01)
        finally:
            release.set()
    worker.call(lambda: events.append("ok"))
    assert events == ["ok"]


def test_rapid_restart_and_provider_timeout(worker):
    for _ in range(50):
        assert worker.call(lambda: True, timeout=2)
        worker.close()

    def timed_out():
        raise TimeoutError("provider deadline")

    with pytest.raises(TimeoutError, match="provider deadline"):
        worker.call(timed_out)
