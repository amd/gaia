# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A start that loses the one-daemon-per-home race attaches to the winner.

A new daemon exits with code 0 when another already serves its home. That
happens when a launcher is killed while its daemon is still starting: the
start lock frees, the next ``gaia daemon start`` spawns a second daemon, and
the first registers before the second checks. The start must report the
daemon that serves, not "exited early".
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from gaia.daemon import client
from gaia.daemon.errors import DaemonStartError, DaemonVersionError

# Captured at import, before tests/unit/conftest.py replaces it per test.
_REAL_SPAWN_AND_WAIT = client._spawn_and_wait

_OTHER = SimpleNamespace(pid=9999, port=51234, api_version="1.9")


class _Exited:
    pid = 4242

    def __init__(self, code: int):
        self.returncode = code

    def poll(self):
        return self.returncode


@pytest.fixture
def spawn(monkeypatch, tmp_path):
    host = tmp_path / "host"
    host.mkdir()
    checked = []
    monkeypatch.setattr(client.paths, "ensure_host_dir", lambda: host)
    monkeypatch.setattr(client.paths, "log_path", lambda: tmp_path / "daemon.log")
    monkeypatch.setattr(client, "_check_version", checked.append)

    def _run(code: int, recorded, live: bool = True):
        monkeypatch.setattr(client.subprocess, "Popen", lambda *a, **k: _Exited(code))
        monkeypatch.setattr(client, "read_instance", lambda: recorded)
        monkeypatch.setattr(client, "is_live", lambda inst: live)
        monkeypatch.setattr(client, "_is_spawned_daemon", lambda reg, spawned: False)
        return _REAL_SPAWN_AND_WAIT(timeout=5)

    _run.checked = checked
    return _run


def test_a_daemon_that_bowed_out_to_a_live_one_returns_that_one(spawn):
    assert spawn(0, _OTHER) is _OTHER
    assert spawn.checked == [_OTHER]


def test_a_clean_exit_with_no_daemon_recorded_still_fails(spawn):
    with pytest.raises(DaemonStartError, match=r"exited early \(code 0\)"):
        spawn(0, None)


def test_a_clean_exit_beside_a_dead_record_still_fails(spawn):
    with pytest.raises(DaemonStartError, match=r"exited early \(code 0\)"):
        spawn(0, _OTHER, live=False)


def test_a_crash_is_not_hidden_by_a_live_daemon(spawn):
    with pytest.raises(DaemonStartError, match=r"exited early \(code 1\)"):
        spawn(1, _OTHER)
    assert spawn.checked == []


def test_an_incompatible_winner_fails_loudly(spawn, monkeypatch):
    def _refuse(inst):
        raise DaemonVersionError("too old")

    monkeypatch.setattr(client, "_check_version", _refuse)
    with pytest.raises(DaemonVersionError, match="too old"):
        spawn(0, _OTHER)
