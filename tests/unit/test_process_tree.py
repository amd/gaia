# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Bound cleanup of short-lived compiler children without waiting on stale pids."""

from types import SimpleNamespace
from unittest.mock import Mock

import psutil

from gaia.utils import process_tree


def test_later_sample_keeps_current_descendant_when_pid_reused(monkeypatch):
    past, current = Mock(pid=55), Mock(pid=55)
    parent = Mock()
    parent.children.return_value = [current]
    monkeypatch.setattr(psutil, "Process", lambda _: parent)
    seen = {55: past}
    process_tree.sample_descendants(SimpleNamespace(pid=1), seen)
    assert seen == {55: current}


def test_exited_children_are_not_waited_by_pid_and_denied_wait_is_reported(monkeypatch):
    exited, denied, valid, last = (Mock(pid=n) for n in range(20, 24))
    exited.kill.side_effect = psutil.NoSuchProcess(exited.pid)
    denied.kill.side_effect = psutil.AccessDenied(denied.pid)
    valid.wait.side_effect = psutil.AccessDenied(valid.pid)
    diagnostic = Mock()
    monkeypatch.setattr(process_tree.log, "error", diagnostic)
    process_tree._kill_seen(11, {p.pid: p for p in (exited, denied, valid, last)})
    exited.wait.assert_not_called()
    denied.wait.assert_not_called()
    valid.wait.assert_called_once()
    last.kill.assert_called_once()
    last.wait.assert_called_once()
    assert diagnostic.call_count == 2


def test_the_reap_deadline_is_shared_by_all_successfully_signalled_children(
    monkeypatch,
):
    first = Mock(pid=1)
    first.wait.side_effect = psutil.TimeoutExpired(1)
    second = Mock(pid=2)
    times = iter((5, 5, 12))
    monkeypatch.setattr(
        process_tree, "time", SimpleNamespace(monotonic=lambda: next(times))
    )
    monkeypatch.setattr(process_tree, "_REAP_S", 2)
    diagnostic = Mock()
    monkeypatch.setattr(process_tree.log, "error", diagnostic)
    process_tree._kill_seen(9, {1: first, 2: second})
    first.wait.assert_called_once_with(timeout=2)
    second.wait.assert_called_once_with(timeout=0)
    diagnostic.assert_called_once()
