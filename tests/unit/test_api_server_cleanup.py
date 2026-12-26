# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The API fixture owns its launcher tree, never the occupants of a port."""

from contextlib import contextmanager
from unittest.mock import MagicMock, Mock

import pytest

from gaia.utils import process_tree
from tests import conftest

server = contextmanager(conftest.api_server.__wrapped__)


@pytest.fixture
def launcher(monkeypatch):
    # Never touch the network or real processes, including on the old teardown.
    launch = MagicMock()
    launch.return_value.poll.return_value = None
    monkeypatch.setattr(conftest.subprocess, "Popen", launch)
    monkeypatch.setattr(conftest.subprocess, "run", Mock(return_value=Mock(stdout="")))
    monkeypatch.setattr(process_tree, "kill_tree", Mock())
    monkeypatch.setattr(conftest.requests, "get", Mock())
    return launch


def test_borrowed_server_is_left_running(launcher):
    conftest.requests.get.return_value.status_code = 200
    with server() as url:
        assert url == "http://localhost:8080"
    launcher.assert_not_called()
    process_tree.kill_tree.assert_not_called()
    conftest.subprocess.run.assert_not_called()


def test_cleanup_targets_only_the_launched_tree(launcher):
    conftest.requests.get.side_effect = [Mock(status_code=503), Mock(status_code=200)]
    with server():
        process_tree.kill_tree.assert_not_called()
    conftest.subprocess.run.assert_not_called()
    for key, value in process_tree.popen_kwargs().items():
        assert launcher.call_args.kwargs[key] == value
    process_tree.kill_tree.assert_called_once_with(launcher.return_value)


def test_cleanup_runs_even_if_readiness_check_raises(launcher):
    conftest.requests.get.side_effect = [Mock(status_code=503), RuntimeError("probe")]
    with pytest.raises(RuntimeError, match="probe"), server():
        pytest.fail("a failed probe must not yield a server")
    process_tree.kill_tree.assert_called_once_with(launcher.return_value)


def test_crash_reports_log_tail_without_waiting_for_pipe_eof(launcher):
    conftest.requests.get.return_value.status_code = 503
    process = launcher.return_value
    process.poll.return_value = 1

    def crash(*args, stdout, stderr, **kwargs):
        assert stderr == conftest.subprocess.STDOUT
        stdout.write(b"startup" + b"x" * 16384 + b"bind failed")
        return process

    launcher.side_effect = crash
    with pytest.raises(pytest.skip.Exception, match="bind failed") as stopped, server():
        pytest.fail("a crashed server must not be yielded")
    assert "startup" not in str(stopped.value)
    assert launcher.call_args.kwargs["stdout"].closed
    process.communicate.assert_not_called()
    process_tree.kill_tree.assert_called_once_with(process)


def test_timeout_cleans_up_owned_server(launcher, monkeypatch):
    conftest.requests.get.return_value.status_code = 503
    clock = Mock()
    clock.monotonic.side_effect = [100, 101, 131]
    monkeypatch.setattr(conftest, "time", clock)
    with pytest.raises(pytest.skip.Exception, match="not ready"), server():
        pytest.fail("a timed-out server must not be yielded")
    process_tree.kill_tree.assert_called_once_with(launcher.return_value)
    assert launcher.call_args.kwargs["stdout"].closed
