# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Failing (red-phase) spec for issue #2142 T2: the multi-agent sidecar registry,
the spawn ledger (crash-reap), the ``/daemon/v1/agents/*`` routes, and the small
constants/paths additions they depend on.

None of the modules under test exist yet:
  - gaia.daemon.sidecars.registry   (SidecarRegistry, MAX_LIVE_SIDECARS)
  - gaia.daemon.sidecars.ledger     (record_spawn/remove_entry/read_entries/reap_stale)
  - gaia.daemon.sidecars.routes     (build_agents_router)
  - gaia.daemon.sidecars.errors new classes (UnknownAgentError, ModeConflictError,
    CapacityError, StopFailedError)
  - gaia.daemon.constants.DAEMON_API_VERSION bump to "1.1"
  - gaia.daemon.paths.atomic_write_json / sidecars_ledger_path

Every test that touches on-disk daemon state sets GAIA_DAEMON_HOME to a tmp_path
so it never touches the real ~/.gaia/host. No real subprocesses, no real network —
fakes/monkeypatching only.
"""

from __future__ import annotations

import json
import os
import threading
import time as _t

import pytest

from gaia.daemon.sidecars.spec import AgentSidecarSpec, builtin_specs

# ---------------------------------------------------------------------------
# Shared fixtures / toy specs
# ---------------------------------------------------------------------------


@pytest.fixture()
def daemon_home(tmp_path, monkeypatch):
    """Isolate all daemon on-disk state under a tmp dir for one test."""
    home = tmp_path / "host"
    monkeypatch.setenv("GAIA_DAEMON_HOME", str(home))
    return home


_TOY_A = AgentSidecarSpec(
    agent_id="toy-a",
    service_id="gaia-agent-toy-a",
    display_name="Toy Agent A",
    expected_api_major="1",
    token_env_var="GAIA_TOY_A_SIDECAR_TOKEN",
    token_file_env_var="GAIA_TOY_A_SIDECAR_TOKEN_FILE",
    secret_file_min_version="0.1.0",
    mode_env_var="GAIA_TOY_A_AGENT_MODE",
    cache_dir_name="toy-a",
)

_TOY_B = AgentSidecarSpec(
    agent_id="toy-b",
    service_id="gaia-agent-toy-b",
    display_name="Toy Agent B",
    expected_api_major="1",
    token_env_var="GAIA_TOY_B_SIDECAR_TOKEN",
    token_file_env_var="GAIA_TOY_B_SIDECAR_TOKEN_FILE",
    secret_file_min_version="0.1.0",
    mode_env_var="GAIA_TOY_B_AGENT_MODE",
    cache_dir_name="toy-b",
)


# ===========================================================================
# constants.py — version bump
# ===========================================================================


def test_daemon_api_version_is_at_least_1_1():
    """#2142's contract is a FLOOR, not a pin.

    The agents control plane needs MINOR >= 1; later additive routes (MINOR 2
    is ``/daemon/v1/lemonade/ensure``, MINOR 3 is ``/daemon/v1/lemonade/start``
    and ``/daemon/v1/lemonade/status``) keep satisfying it. Pinning the exact
    string here would turn every additive route into a test failure and push
    the next author toward not bumping MINOR at all — which is what actually
    breaks a client's floor check.
    """
    from gaia.daemon.constants import DAEMON_API_VERSION

    major, minor = (int(p) for p in DAEMON_API_VERSION.split(".")[:2])
    assert (major, minor) >= (1, 1)


def test_daemon_api_version_major_still_parses_to_1():
    from gaia.daemon.constants import DAEMON_API_VERSION

    assert int(DAEMON_API_VERSION.split(".")[0]) == 1


# ===========================================================================
# paths.py — atomic_write_json + sidecars_ledger_path
# ===========================================================================


def test_sidecars_ledger_path_under_host_dir(daemon_home):
    from gaia.daemon import paths

    p = paths.sidecars_ledger_path()
    assert p == paths.host_dir() / "sidecars.json"


def test_atomic_write_json_mode_0600_and_roundtrip(daemon_home, tmp_path):
    import os
    import stat

    from gaia.daemon import paths

    target = tmp_path / "somefile.json"
    payload = {"a": 1, "b": [1, 2, 3]}
    paths.atomic_write_json(target, payload)

    assert target.exists()
    if os.name != "nt":
        assert oct(stat.S_IMODE(os.stat(target).st_mode)) == "0o600"
    with open(target, encoding="utf-8") as f:
        assert json.load(f) == payload


# ===========================================================================
# sidecars/errors.py — new error classes
# ===========================================================================


def test_atomic_write_json_retries_transient_windows_replace_error(
    daemon_home, tmp_path, monkeypatch
):
    from gaia.daemon import paths

    target = tmp_path / "somefile.json"
    calls = 0
    delays = []
    real_replace = paths.os.replace

    def _replace(source, destination):
        nonlocal calls
        calls += 1
        if calls < 3:
            raise PermissionError("simulated transient share violation")
        real_replace(source, destination)

    monkeypatch.setattr(paths, "_is_windows", lambda: True)
    monkeypatch.setattr(paths.os, "replace", _replace)
    monkeypatch.setattr(paths.time, "sleep", delays.append)

    paths.atomic_write_json(target, {"ok": True})

    assert calls == 3
    assert delays == [0.05, 0.1]
    with open(target, encoding="utf-8") as f:
        assert json.load(f) == {"ok": True}


def test_atomic_write_json_cleans_temp_after_exhausting_windows_retries(
    daemon_home, tmp_path, monkeypatch
):
    from gaia.daemon import paths

    target = tmp_path / "somefile.json"
    calls = 0
    delays = []

    def _replace(source, destination):
        nonlocal calls
        calls += 1
        raise PermissionError("simulated persistent share violation")

    monkeypatch.setattr(paths, "_is_windows", lambda: True)
    monkeypatch.setattr(paths.os, "replace", _replace)
    monkeypatch.setattr(paths.time, "sleep", delays.append)

    with pytest.raises(PermissionError, match="persistent share violation"):
        paths.atomic_write_json(target, {"ok": True})

    assert calls == 5
    assert delays == [0.05, 0.1, 0.2, 0.4]
    assert not list(tmp_path.glob(".somefile.json.*.tmp"))


@pytest.mark.parametrize(
    "on_windows, error",
    [
        (False, PermissionError("denied")),  # POSIX never retries
        (True, FileNotFoundError("gone")),  # only PermissionError is retried
    ],
)
def test_atomic_write_json_fails_at_once_when_the_error_is_not_transient(
    daemon_home, tmp_path, monkeypatch, on_windows, error
):
    from gaia.daemon import paths

    target = tmp_path / "somefile.json"
    calls = 0
    delays = []

    def _replace(source, destination):
        nonlocal calls
        calls += 1
        raise error

    monkeypatch.setattr(paths, "_is_windows", lambda: on_windows)
    monkeypatch.setattr(paths.os, "replace", _replace)
    monkeypatch.setattr(paths.time, "sleep", delays.append)

    with pytest.raises(type(error)):
        paths.atomic_write_json(target, {"ok": True})

    assert calls == 1
    assert delays == []
    assert not list(tmp_path.glob(".somefile.json.*.tmp"))


def test_atomic_write_json_concurrent_threads_do_not_collide(daemon_home, tmp_path):
    from gaia.daemon import paths

    target = tmp_path / "state.json"
    errors = []

    def writer(tid):
        for i in range(40):
            try:
                paths.atomic_write_json(target, {"tid": tid, "i": i})
            except Exception as exc:  # noqa: BLE001 — asserted empty below
                errors.append((tid, i, type(exc).__name__, str(exc)))

    threads = [threading.Thread(target=writer, args=(t,)) for t in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert target.exists()
    with open(target, encoding="utf-8") as f:
        data = json.load(f)
    assert data in [{"tid": tid, "i": 39} for tid in range(4)]
    assert not list(tmp_path.glob(".state.json.*.tmp"))


def test_atomic_write_json_keeps_the_save_if_final_chmod_fails(tmp_path, monkeypatch):
    import errno
    from unittest.mock import patch

    from gaia.daemon import paths

    target = tmp_path / "state.json"

    def denied(path, mode):
        assert path == str(target)
        raise PermissionError(errno.EACCES, "private detail", path)

    monkeypatch.setattr(paths.os, "chmod", denied)
    with patch.object(paths.logger, "debug") as debug:
        assert paths.atomic_write_json(target, {"value": "private"}) is None
    assert json.loads(target.read_text()) == {"value": "private"}
    debug.assert_called_once_with(
        "Could not reapply permissions after saving JSON (errno %s)", errno.EACCES
    )


def test_windows_publication_lock_follows_path_and_expires(tmp_path, monkeypatch):
    import gc
    import weakref
    from pathlib import Path

    from gaia.daemon import paths

    monkeypatch.setattr(paths, "_is_windows", lambda: True)
    monkeypatch.chdir(tmp_path)
    lock = paths._publication_lock(Path("state.json"))
    assert paths._publication_lock(tmp_path / "sub" / ".." / "state.json") is lock
    if os.name == "nt":
        assert paths._publication_lock(tmp_path / "STATE.JSON") is lock
    ref = weakref.ref(lock)
    del lock
    gc.collect()
    assert ref() is None


@pytest.mark.parametrize("pause_at", ["replace", "chmod"])
def test_atomic_write_json_windows_serializes_only_publication_to_the_same_file(
    daemon_home, tmp_path, monkeypatch, pause_at
):
    from concurrent.futures import ThreadPoolExecutor

    from gaia.daemon import paths

    target = tmp_path / "state.json"
    other = tmp_path / "different" / target.name
    paused = threading.Event()
    release = threading.Event()
    staged = threading.Event()
    overlap = threading.Event()
    replace, chmod, fsync = os.replace, os.chmod, os.fsync

    def hold():
        paused.set()
        assert release.wait(5)

    def publishing(src, dst):
        if dst == str(target):
            if paused.is_set() and not release.is_set():
                overlap.set()
            elif pause_at == "replace" and not paused.is_set():
                hold()
        replace(src, dst)

    def setting_mode(dst, mode):
        if dst == str(target) and pause_at == "chmod" and not paused.is_set():
            hold()
        chmod(dst, mode)

    def synced(fd):
        fsync(fd)
        if paused.is_set():
            staged.set()

    monkeypatch.setattr(paths, "_is_windows", lambda: True)
    monkeypatch.setattr(paths.os, "replace", publishing)
    monkeypatch.setattr(paths.os, "chmod", setting_mode)
    monkeypatch.setattr(paths.os, "fsync", synced)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(paths.atomic_write_json, target, {"writer": 1})
        try:
            assert paused.wait(5)
            second = pool.submit(paths.atomic_write_json, target, {"writer": 2})
            assert staged.wait(5)
            independent = pool.submit(paths.atomic_write_json, other, {"writer": 3})
            independent.result(timeout=5)
            assert not overlap.wait(0.1)
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert json.loads(target.read_text()) == {"writer": 2}
    assert json.loads(other.read_text()) == {"writer": 3}
    assert not list(tmp_path.rglob("*.tmp"))


def test_atomic_write_json_fails_at_once_on_permission_error_creating_temp(
    daemon_home, tmp_path, monkeypatch
):
    from gaia.daemon import paths

    target = tmp_path / "denied.json"
    calls = 0

    def _open(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise PermissionError("access denied")

    monkeypatch.setattr(paths.os, "open", _open)

    with pytest.raises(PermissionError, match="access denied"):
        paths.atomic_write_json(target, {"ok": True})

    assert calls == 1
    assert not list(tmp_path.glob(".denied.json.*.tmp"))


def test_new_registry_error_classes_are_sidecar_errors():
    from gaia.daemon.sidecars.errors import (
        CapacityError,
        ModeConflictError,
        SidecarError,
        StopFailedError,
        UnknownAgentError,
    )

    for cls in (UnknownAgentError, ModeConflictError, CapacityError, StopFailedError):
        assert issubclass(cls, SidecarError)


# ===========================================================================
# sidecars/registry.py — SidecarRegistry
# ===========================================================================


class _FakeManager:
    """Records start()/shutdown() calls and mimics AgentSidecarManager's public
    surface used by SidecarRegistry, with a controllable delay for concurrency
    testing."""

    _next_pid = [9000]

    def __init__(self, spec, mode=None, *, delay=0.0, **kwargs):
        self.spec = spec
        self._mode_override = mode
        self._delay = delay
        self._running = False
        self.port = None
        self.base_url = None
        self.api_version = "1.0"
        self.agent_version = "0.1.0"
        self.resolved_mode = None
        self.auth_token = f"tok-{spec.agent_id}"
        self.pid = None
        self.started_at = None
        self.start_calls = 0

    @property
    def mode(self):
        import os

        return self._mode_override or os.environ.get(self.spec.mode_env_var) or "user"

    uses_ignored_lemonade = False
    exited_unexpectedly = False

    @property
    def is_running(self):
        return self._running

    def start(self):
        self.start_calls += 1
        if self._delay:
            _t.sleep(self._delay)
        self.resolved_mode = self.mode
        _FakeManager._next_pid[0] += 1
        self.pid = _FakeManager._next_pid[0]
        self.port = 50000 + self.pid
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.started_at = _t.time()
        self._running = True
        return self.base_url

    def shutdown(self):
        self._running = False


def _make_registry(specs=None, *, max_live=3, manager_cls=_FakeManager):
    """Build a SidecarRegistry wired to inject _FakeManager instead of the real
    AgentSidecarManager. Uses the registry's manager-construction seam."""
    from gaia.daemon.sidecars.registry import SidecarRegistry

    reg = SidecarRegistry(specs or {"gaia": builtin_specs()["gaia"]}, max_live=max_live)
    # Injection seam: the registry must expose an overridable manager factory so
    # tests never spawn a real AgentSidecarManager/subprocess.
    reg._manager_factory = manager_cls  # type: ignore[attr-defined]
    return reg


def test_max_live_sidecars_default_constant():
    from gaia.daemon.sidecars.registry import MAX_LIVE_SIDECARS

    assert MAX_LIVE_SIDECARS == 3


def test_registry_default_max_live_matches_constant():
    from gaia.daemon.sidecars.registry import MAX_LIVE_SIDECARS, SidecarRegistry

    reg = SidecarRegistry({"gaia": builtin_specs()["gaia"]})
    assert reg.max_live == MAX_LIVE_SIDECARS


def test_ensure_unknown_agent_raises_and_lists_registered_ids():
    from gaia.daemon.sidecars.errors import UnknownAgentError

    reg = _make_registry({"gaia": builtin_specs()["gaia"]})
    with pytest.raises(UnknownAgentError) as exc_info:
        reg.ensure("bogus-agent")
    assert "gaia" in str(exc_info.value)


def test_ensure_starts_and_returns_expected_fields():
    reg = _make_registry({"toy-a": _TOY_A})
    result = reg.ensure("toy-a")
    assert result["agent_id"] == "toy-a"
    assert result["state"] == "running"
    assert result["mode"] in ("user", "dev")
    assert isinstance(result["pid"], int)
    assert isinstance(result["port"], int)
    assert result["base_url"].startswith("http://127.0.0.1:")
    assert result["api_version"]
    assert result["agent_version"]
    assert result["started_at"]
    assert "dev_src_dir" in result
    assert result["token"]  # ensure() includes the token


def test_ensure_is_idempotent_when_already_running():
    reg = _make_registry({"toy-a": _TOY_A})
    first = reg.ensure("toy-a")
    second = reg.ensure("toy-a")
    assert first["pid"] == second["pid"]
    assert first["port"] == second["port"]


def test_ensure_concurrent_first_calls_spawn_exactly_one_manager():
    """N=4 threads calling ensure() for the SAME never-before-started agent must
    collapse to exactly one spawned manager / one start() call."""
    created = []

    class _SlowFakeManager(_FakeManager):
        def __init__(self, spec, mode=None, **kwargs):
            super().__init__(spec, mode=mode, delay=0.2, **kwargs)
            created.append(self)

    reg = _make_registry({"toy-a": _TOY_A}, manager_cls=_SlowFakeManager)

    results = []

    def _run():
        results.append(reg.ensure("toy-a"))

    threads = [threading.Thread(target=_run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert len(created) == 1, "exactly one manager instance must be constructed"
    assert created[0].start_calls == 1, "start() must be invoked exactly once"
    pids = {r["pid"] for r in results}
    assert pids == {created[0].pid}


def test_ensure_mode_conflict_raises_naming_both_modes(monkeypatch):
    from gaia.daemon.sidecars.errors import ModeConflictError

    monkeypatch.setenv(_TOY_A.mode_env_var, "dev")
    reg = _make_registry({"toy-a": _TOY_A})
    reg.ensure("toy-a", mode="dev")
    with pytest.raises(ModeConflictError) as exc_info:
        reg.ensure("toy-a", mode="user")
    msg = str(exc_info.value)
    assert "dev" in msg and "user" in msg


def test_ensure_reensure_matches_captured_resolved_mode_not_live_env(monkeypatch):
    """Start in 'dev', then the env var changes to 'user' (a live-mode change with
    no restart). A subsequent ensure(mode='dev') must NOT conflict — it compares
    against the manager's captured resolved_mode. ensure(mode='user') DOES
    conflict, since the running sidecar is still actually 'dev'."""
    from gaia.daemon.sidecars.errors import ModeConflictError

    monkeypatch.setenv(_TOY_A.mode_env_var, "dev")
    reg = _make_registry({"toy-a": _TOY_A})
    reg.ensure("toy-a", mode="dev")

    monkeypatch.setenv(_TOY_A.mode_env_var, "user")

    # No conflict: matches the captured resolved_mode ("dev"), not the live env.
    result = reg.ensure("toy-a", mode="dev")
    assert result["state"] == "running"

    with pytest.raises(ModeConflictError):
        reg.ensure("toy-a", mode="user")


def test_ensure_capacity_error_names_running_agents():
    from gaia.daemon.sidecars.errors import CapacityError

    reg = _make_registry({"toy-a": _TOY_A, "toy-b": _TOY_B}, max_live=1)
    reg.ensure("toy-a")
    with pytest.raises(CapacityError) as exc_info:
        reg.ensure("toy-b")
    assert "toy-a" in str(exc_info.value)


def test_ensure_concurrent_different_agents_respect_cap():
    """Cap TOCTOU fence: while agent A is still STARTING (slot reserved, start()
    not yet returned), an ensure of agent B against max_live=1 must 409 — not
    slip past the cap check and overshoot."""
    from gaia.daemon.sidecars.errors import CapacityError

    entered = threading.Event()
    release = threading.Event()

    class _BlockingManager(_FakeManager):
        def start(self):
            if self.spec.agent_id == "toy-a":
                entered.set()
                assert release.wait(5), "test deadlock: release never set"
            return super().start()

    reg = _make_registry(
        {"toy-a": _TOY_A, "toy-b": _TOY_B}, max_live=1, manager_cls=_BlockingManager
    )
    results = {}

    def _run_a():
        results["a"] = reg.ensure("toy-a")

    ta = threading.Thread(target=_run_a)
    ta.start()
    assert entered.wait(5), "toy-a never entered start()"
    with pytest.raises(CapacityError) as exc_info:
        reg.ensure("toy-b")
    assert "toy-a" in str(exc_info.value)
    release.set()
    ta.join(10)
    assert results["a"]["state"] == "running"


def test_ensure_without_explicit_mode_attaches_regardless_of_running_mode(monkeypatch):
    """Attaching without an explicit mode is not a mode request: a no-mode
    ensure against a dev-mode sidecar attaches cleanly even when the daemon
    env would resolve to 'user'."""
    monkeypatch.setenv(_TOY_A.mode_env_var, "dev")
    reg = _make_registry({"toy-a": _TOY_A})
    first = reg.ensure("toy-a", mode="dev")

    monkeypatch.setenv(_TOY_A.mode_env_var, "user")
    second = reg.ensure("toy-a")  # no explicit mode -> attach, never conflict
    assert second["pid"] == first["pid"]
    assert second["mode"] == "dev"


def test_list_agents_includes_every_registered_spec_running_or_not():
    reg = _make_registry({"toy-a": _TOY_A, "toy-b": _TOY_B})
    reg.ensure("toy-a")
    entries = {e["agent_id"]: e for e in reg.list_agents()}
    assert set(entries) == {"toy-a", "toy-b"}
    assert entries["toy-a"]["state"] == "running"
    assert entries["toy-a"]["pid"] is not None
    assert entries["toy-b"]["state"] == "stopped"
    assert entries["toy-b"]["pid"] is None
    assert entries["toy-b"]["port"] is None
    assert entries["toy-b"]["base_url"] is None


def test_list_agents_entries_never_contain_a_token_key():
    reg = _make_registry({"toy-a": _TOY_A, "toy-b": _TOY_B})
    reg.ensure("toy-a")
    for entry in reg.list_agents():
        assert "token" not in entry


def test_stop_unknown_agent_raises():
    from gaia.daemon.sidecars.errors import UnknownAgentError

    reg = _make_registry({"toy-a": _TOY_A})
    with pytest.raises(UnknownAgentError):
        reg.stop("bogus-agent")


def test_stop_not_running_is_a_noop_returning_stopped_state():
    reg = _make_registry({"toy-a": _TOY_A})
    result = reg.stop("toy-a")
    assert result["agent_id"] == "toy-a"
    assert result["state"] == "stopped"


def test_stop_running_shuts_down_and_verifies_pid_gone(monkeypatch):
    reg = _make_registry({"toy-a": _TOY_A})
    reg.ensure("toy-a")

    import gaia.daemon.sidecars.registry as registry_mod

    monkeypatch.setattr(registry_mod, "pid_alive", lambda pid: False)
    result = reg.stop("toy-a")
    assert result["state"] == "stopped"


def test_stop_survivor_pid_raises_stop_failed_error(monkeypatch):
    from gaia.daemon.sidecars.errors import StopFailedError

    reg = _make_registry({"toy-a": _TOY_A})
    ensured = reg.ensure("toy-a")

    import gaia.daemon.sidecars.registry as registry_mod

    # shutdown() "succeeds" but the pid stubbornly still exists afterward.
    monkeypatch.setattr(registry_mod, "pid_alive", lambda pid: True)
    with pytest.raises(StopFailedError) as exc_info:
        reg.stop("toy-a")
    assert str(ensured["pid"]) in str(exc_info.value)


@pytest.mark.skipif(os.name == "nt", reason="Windows has no zombie processes")
def test_stop_treats_an_unreaped_zombie_as_gone(monkeypatch):
    """A killed sidecar the OS has not reaped yet still has a pid, and
    ``psutil.pid_exists`` calls that alive — which would 500 an uninstall for a
    process that has already exited. Liveness must exclude zombies (#3228)."""
    import psutil

    reg = _make_registry({"toy-a": _TOY_A})
    ensured = reg.ensure("toy-a")

    class _Zombie:
        def status(self):
            return psutil.STATUS_ZOMBIE

    monkeypatch.setattr(psutil, "pid_exists", lambda pid: pid == ensured["pid"])
    monkeypatch.setattr(psutil, "Process", lambda pid: _Zombie())
    assert reg.stop("toy-a")["state"] == "stopped"


def test_shutdown_all_stops_every_running_manager():
    reg = _make_registry({"toy-a": _TOY_A, "toy-b": _TOY_B})
    reg.ensure("toy-a")
    reg.ensure("toy-b")
    reg.shutdown_all()
    entries = {e["agent_id"]: e for e in reg.list_agents()}
    assert entries["toy-a"]["state"] == "stopped"
    assert entries["toy-b"]["state"] == "stopped"


def test_process_ids_names_only_running_sidecars():
    reg = _make_registry({"toy-a": _TOY_A, "toy-b": _TOY_B})
    a = reg.ensure("toy-a")
    b = reg.ensure("toy-b")
    assert reg.process_ids() == {a["pid"], b["pid"]}

    reg._managers["toy-b"][0].shutdown()
    assert reg.process_ids() == {a["pid"]}


def test_stop_idle_stops_every_running_sidecar(monkeypatch):
    """#8504: the app quit, so nobody is left for an agent to serve."""
    monkeypatch.setattr("gaia.daemon.sidecars.registry.pid_alive", lambda pid: False)
    reg = _make_registry({"toy-a": _TOY_A, "toy-b": _TOY_B})
    reg.ensure("toy-a")
    reg.ensure("toy-b")

    assert sorted(reg.stop_idle()) == ["toy-a", "toy-b"]
    assert reg.process_ids() == set()
    assert reg.stop_idle() == []


def test_stop_idle_never_waits_on_an_agent_being_started_or_installed(monkeypatch):
    monkeypatch.setattr("gaia.daemon.sidecars.registry.pid_alive", lambda pid: False)
    reg = _make_registry({"toy-a": _TOY_A, "toy-b": _TOY_B})
    reg.ensure("toy-a")
    reg.ensure("toy-b")
    reg._managers["toy-a"][1].acquire()  # an ensure or install holds it
    try:
        result = []
        worker = threading.Thread(target=lambda: result.append(reg.stop_idle()))
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive(), "stop_idle blocked on a held agent lock"
    finally:
        reg._managers["toy-a"][1].release()

    assert result == [["toy-b"]]
    assert reg._managers["toy-a"][0].is_running


def test_stop_idle_stops_nothing_once_a_turn_has_opened(monkeypatch):
    """#8544: a relayed turn opened after the caller's busy check still wins."""
    monkeypatch.setattr("gaia.daemon.sidecars.registry.pid_alive", lambda pid: False)
    reg = _make_registry({"toy-a": _TOY_A})
    reg.ensure("toy-a")
    turns = []
    reg.open_turn("toy-a", lambda: turns.append(1))

    assert reg.stop_idle(busy=lambda: bool(turns)) == []
    assert reg._managers["toy-a"][0].is_running
    turns.clear()
    assert reg.stop_idle(busy=lambda: bool(turns)) == ["toy-a"]


def test_a_turn_opens_only_after_a_stop_in_progress_has_finished(monkeypatch):
    """Under the agent's lock: the stop sees the turn, or ends before it opens."""
    monkeypatch.setattr("gaia.daemon.sidecars.registry.pid_alive", lambda pid: False)
    reg = _make_registry({"toy-a": _TOY_A})
    reg.ensure("toy-a")
    opened = threading.Event()
    reg._managers["toy-a"][1].acquire()  # a stop is under way
    try:
        worker = threading.Thread(target=reg.open_turn, args=("toy-a", opened.set))
        worker.start()
        assert not opened.wait(0.3), "the turn opened while the agent was stopping"
    finally:
        reg._managers["toy-a"][1].release()
    worker.join(timeout=5)
    assert opened.is_set()


def test_a_turn_does_not_wait_out_an_install(monkeypatch):
    """A held lock (install, start) answers promptly instead of tying up a worker."""
    from gaia.daemon.sidecars.errors import SidecarNotRunningError

    monkeypatch.setattr("gaia.daemon.sidecars.registry.pid_alive", lambda pid: False)
    reg = _make_registry({"toy-a": _TOY_A})
    reg.ensure("toy-a")
    opened = []
    reg._managers["toy-a"][1].acquire()  # an install holds it
    try:
        with pytest.raises(SidecarNotRunningError, match="retry|again"):
            reg.open_turn("toy-a", lambda: opened.append(1), timeout=0.2)
    finally:
        reg._managers["toy-a"][1].release()
    assert opened == []
    assert not reg._managers["toy-a"][1].locked()


def test_open_turn_names_an_unknown_agent():
    from gaia.daemon.sidecars.errors import UnknownAgentError

    reg = _make_registry({"toy-a": _TOY_A})
    with pytest.raises(UnknownAgentError):
        reg.open_turn("nope", lambda: None)


def test_stop_idle_reports_a_survivor_after_stopping_the_rest(monkeypatch):
    from gaia.daemon.sidecars.errors import StopFailedError

    reg = _make_registry({"toy-a": _TOY_A, "toy-b": _TOY_B})
    survivor = reg.ensure("toy-a")["pid"]
    reg.ensure("toy-b")
    monkeypatch.setattr(
        "gaia.daemon.sidecars.registry.pid_alive", lambda pid: pid == survivor
    )

    with pytest.raises(StopFailedError, match=str(survivor)):
        reg.stop_idle()
    assert not reg._managers["toy-b"][0].is_running
    assert not reg._managers["toy-a"][1].locked()


# ===========================================================================
# sidecars/ledger.py — spawn ledger for crash-reap
# ===========================================================================


def test_record_spawn_then_read_entries_roundtrip(daemon_home):
    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="gaia",
        pid=1234,
        port=55123,
        mode="dev",
        argv=["uvicorn", "server:app"],
        started_at=1234567890.0,
    )
    entries = ledger.read_entries()
    assert len(entries) == 1
    e = entries[0]
    assert e["agent_id"] == "gaia"
    assert e["pid"] == 1234
    assert e["port"] == 55123
    assert e["mode"] == "dev"
    assert e["argv"] == ["uvicorn", "server:app"]
    assert e["started_at"] == 1234567890.0


def test_record_spawn_keeps_an_earlier_pid_of_the_same_agent(daemon_home):
    # A respawn must not erase a predecessor that may have outlived its
    # shutdown — otherwise that orphan is invisible to the next reap (#2474).
    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="gaia", pid=1, port=100, mode="user", argv=["a"], started_at=1.0
    )
    ledger.record_spawn(
        agent_id="gaia", pid=2, port=200, mode="dev", argv=["b"], started_at=2.0
    )
    entries = ledger.read_entries()
    assert [(e["agent_id"], e["pid"], e["port"]) for e in entries] == [
        ("gaia", 1, 100),
        ("gaia", 2, 200),
    ]


def test_record_spawn_replaces_a_reused_pid(daemon_home):
    # Two live processes cannot share a pid, so a recorded pid seen again
    # means the old process is gone: one entry per pid, the newest wins.
    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="gaia", pid=7, port=100, mode="user", argv=["a"], started_at=1.0
    )
    ledger.record_spawn(
        agent_id="toy-a", pid=7, port=200, mode="user", argv=["b"], started_at=2.0
    )
    entries = ledger.read_entries()
    assert len(entries) == 1
    assert entries[0]["agent_id"] == "toy-a"
    assert entries[0]["port"] == 200


def test_remove_entry_with_pid_drops_only_that_pid(daemon_home):
    from gaia.daemon.sidecars import ledger

    for pid in (1, 2):
        ledger.record_spawn(
            agent_id="gaia",
            pid=pid,
            port=100 + pid,
            mode="user",
            argv=["a"],
            started_at=float(pid),
        )
    ledger.remove_entry("gaia", 2)
    assert [e["pid"] for e in ledger.read_entries()] == [1]


def test_remove_entry_ignores_a_pid_recorded_for_another_agent(daemon_home):
    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="toy-a", pid=5, port=100, mode="user", argv=["a"], started_at=1.0
    )
    ledger.remove_entry("gaia", 5)
    assert [e["agent_id"] for e in ledger.read_entries()] == ["toy-a"]


def test_remove_entry_with_no_pid_drops_nothing(daemon_home):
    # A reap that cannot name its pid must not wipe the agent's survivors.
    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="gaia", pid=1, port=100, mode="user", argv=["a"], started_at=1.0
    )
    ledger.remove_entry("gaia", None)
    assert [e["pid"] for e in ledger.read_entries()] == [1]


def test_remove_entry_of_an_unrecorded_pid_is_a_no_op(daemon_home):
    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="gaia", pid=1, port=100, mode="user", argv=["a"], started_at=1.0
    )
    ledger.remove_entry("gaia", 999)
    assert [e["pid"] for e in ledger.read_entries()] == [1]


def test_remove_entry_deletes_only_the_named_agent(daemon_home):
    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="gaia", pid=1, port=100, mode="user", argv=["a"], started_at=1.0
    )
    ledger.record_spawn(
        agent_id="toy-a", pid=2, port=200, mode="user", argv=["b"], started_at=2.0
    )
    ledger.remove_entry("gaia", 1)
    entries = ledger.read_entries()
    assert len(entries) == 1
    assert entries[0]["agent_id"] == "toy-a"


def test_ledger_file_never_contains_a_token_field(daemon_home):
    from gaia.daemon import paths
    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="gaia", pid=1, port=100, mode="user", argv=["a"], started_at=1.0
    )
    ledger.record_spawn(
        agent_id="toy-a", pid=2, port=200, mode="dev", argv=["b"], started_at=2.0
    )
    ledger.remove_entry("gaia", 1)
    ledger.record_spawn(
        agent_id="gaia", pid=3, port=300, mode="user", argv=["c"], started_at=3.0
    )
    raw = paths.sidecars_ledger_path().read_text(encoding="utf-8")
    assert "token" not in raw


def test_concurrent_record_spawn_for_different_agents_no_lost_update(daemon_home):
    """Two threads doing read-modify-write record_spawn calls for TWO DIFFERENT
    agent ids, interleaved 20x each, must never lose an update — every entry
    survives."""
    from gaia.daemon.sidecars import ledger

    failures = []

    def _hammer(agent_id, base_port):
        try:
            for i in range(20):
                ledger.record_spawn(
                    agent_id=agent_id,
                    pid=base_port + i,
                    port=base_port + i,
                    mode="user",
                    argv=[agent_id],
                    started_at=float(i),
                )
        except Exception as exc:
            failures.append(exc)

    t1 = threading.Thread(target=_hammer, args=("toy-a", 10000))
    t2 = threading.Thread(target=_hammer, args=("toy-b", 20000))
    t1.start()
    t2.start()
    t1.join(10)
    t2.join(10)

    assert not t1.is_alive()
    assert not t2.is_alive()
    assert not failures

    pids = sorted(e["pid"] for e in ledger.read_entries())
    assert pids == sorted(
        [10000 + i for i in range(20)] + [20000 + i for i in range(20)]
    )


# --- ledger records from Popen onward (R3) ----------------------------------


def _toy_dev_spec(tmp_path):
    import dataclasses as _dc

    src = tmp_path / "toy-src"
    (src / "packaging").mkdir(parents=True, exist_ok=True)
    return _dc.replace(_TOY_A, dev_src_dir=src)


def _wire_manager_ledger(m, agent_id):
    from gaia.daemon.sidecars import ledger

    m.on_process_spawned = lambda pid, port, argv: ledger.record_spawn(
        agent_id=agent_id,
        pid=pid,
        port=port,
        mode=m.resolved_mode,
        argv=argv,
        started_at=m.started_at,
    )
    m.on_process_reaped = lambda: ledger.remove_entry(agent_id, m.pid)


def test_ledger_entry_exists_from_popen_through_health_wait(
    daemon_home, monkeypatch, tmp_path
):
    """kill-9 of the daemon DURING the health wait must find a ledger entry —
    the record is written the moment Popen returns, not after health passes."""
    from gaia.daemon.sidecars import ledger
    from gaia.daemon.sidecars import manager as mgr_mod

    spec = _toy_dev_spec(tmp_path)
    monkeypatch.setenv(spec.mode_env_var, "dev")

    class _Proc:
        pid = 7777
        returncode = None

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(mgr_mod.subprocess, "Popen", lambda argv, **kw: _Proc())
    monkeypatch.setattr(mgr_mod.atexit, "register", lambda fn: None)
    monkeypatch.setattr(mgr_mod.atexit, "unregister", lambda fn: None)

    m = mgr_mod.AgentSidecarManager(spec, cache_dir=tmp_path, log_dir=tmp_path / "logs")
    _wire_manager_ledger(m, spec.agent_id)

    during_health = []

    class _Resp:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload
            self.text = str(payload)

        def json(self):
            return self._payload

    def _http(url, timeout):
        if url.endswith("/health"):
            during_health.append(ledger.read_entries())
            return _Resp({"status": "ok", "service": spec.service_id})
        return _Resp({"apiVersion": "1.0", "agentVersion": "0.0.1"})

    monkeypatch.setattr(m, "_http_get", _http)
    m.start()

    assert during_health, "health probe never ran"
    first = during_health[0]
    assert len(first) == 1
    assert first[0]["pid"] == 7777
    assert first[0]["port"] == m.port
    assert first[0]["agent_id"] == spec.agent_id


def test_ledger_entry_removed_when_start_fails(daemon_home, monkeypatch, tmp_path):
    """A failed start (early exit every attempt) must not leave a stale ledger
    entry behind — each reaped attempt removes its record."""
    from gaia.daemon.sidecars import ledger
    from gaia.daemon.sidecars import manager as mgr_mod
    from gaia.daemon.sidecars.errors import SidecarSpawnError

    spec = _toy_dev_spec(tmp_path)
    monkeypatch.setenv(spec.mode_env_var, "dev")

    class _DeadProc:
        pid = 8888
        returncode = 1

        def poll(self):
            return 1

        def wait(self, timeout=None):
            return 1

    monkeypatch.setattr(mgr_mod.subprocess, "Popen", lambda argv, **kw: _DeadProc())
    monkeypatch.setattr(mgr_mod.atexit, "register", lambda fn: None)
    monkeypatch.setattr(mgr_mod.atexit, "unregister", lambda fn: None)

    m = mgr_mod.AgentSidecarManager(spec, cache_dir=tmp_path, log_dir=tmp_path / "logs")
    _wire_manager_ledger(m, spec.agent_id)
    monkeypatch.setattr(m, "_http_get", lambda url, timeout: None)
    # The fake pid is not ours: a real host process may hold that number.
    monkeypatch.setattr(m, "_tree_survives", lambda pid: False)

    with pytest.raises(SidecarSpawnError):
        m.start(max_attempts=2)
    assert ledger.read_entries() == []


# --- reap_stale() identity matrix ------------------------------------------


def _reap_specs():
    return {"toy-a": _TOY_A, "toy-b": _TOY_B}


def test_reap_stale_kills_live_pid_when_cmdline_gate_passes(daemon_home, monkeypatch):
    # Live pid + cmdline gate (recorded argv[0] AND --port both present) →
    # tree-kill. The port probe is irrelevant for a live pid's kill decision.
    from gaia.daemon.sidecars import ledger

    argv = ["/path/to/toy-a-agent", "--port", "51002"]
    ledger.record_spawn(
        agent_id="toy-a", pid=4243, port=51002, mode="user", argv=argv, started_at=1.0
    )

    killed = []
    monkeypatch.setattr(ledger, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(ledger, "_probe_health", lambda port: None)
    monkeypatch.setattr(
        ledger,
        "_pid_cmdline",
        lambda pid: "/path/to/toy-a-agent --host 127.0.0.1 --port 51002",
    )
    monkeypatch.setattr(ledger, "_tree_kill", lambda pid: killed.append(pid))

    result = ledger.reap_stale(_reap_specs())
    assert result == [4243]
    assert killed == [4243]
    assert ledger.read_entries() == []


def test_reap_stale_does_not_kill_on_pid_reuse_no_identity_match(
    daemon_home, monkeypatch
):
    from gaia.daemon.sidecars import ledger

    argv = ["/path/to/toy-a-agent", "--port", "51003"]
    ledger.record_spawn(
        agent_id="toy-a", pid=4244, port=51003, mode="user", argv=argv, started_at=1.0
    )

    killed = []
    monkeypatch.setattr(ledger, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(ledger, "_probe_health", lambda port: None)  # probe fails
    # Cmdline belongs to a totally unrelated process now sitting on the reused pid.
    monkeypatch.setattr(ledger, "_pid_cmdline", lambda pid: "/usr/bin/some-other-proc")
    monkeypatch.setattr(ledger, "_tree_kill", lambda pid: killed.append(pid))

    result = ledger.reap_stale(_reap_specs())
    assert result == []
    assert killed == []
    # The ledger is truncated to [] after the pass regardless of outcome.
    assert ledger.read_entries() == []


def test_reap_stale_never_kills_live_pid_on_port_evidence_alone(
    daemon_home, monkeypatch
):
    # The recorded pid was reused by an INNOCENT process while our orphaned
    # child still serves the port: the probe confirms our service, but the
    # live pid's cmdline is not ours — kill NOTHING, warn loudly.
    from gaia.daemon.sidecars import ledger

    argv = ["/path/to/toy-a-agent", "--port", "51004"]
    ledger.record_spawn(
        agent_id="toy-a", pid=4245, port=51004, mode="user", argv=argv, started_at=1.0
    )

    killed = []
    group_killed = []
    monkeypatch.setattr(ledger, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(
        ledger, "_probe_health", lambda port: {"service": "gaia-agent-toy-a"}
    )
    monkeypatch.setattr(ledger, "_pid_cmdline", lambda pid: "/usr/bin/innocent-proc")
    monkeypatch.setattr(ledger, "_tree_kill", lambda pid: killed.append(pid))
    monkeypatch.setattr(ledger, "_group_kill", lambda pid: group_killed.append(pid))

    result = ledger.reap_stale(_reap_specs())
    assert result == []
    assert killed == []
    assert group_killed == []
    assert ledger.read_entries() == []


@pytest.mark.skipif(
    os.name == "nt", reason="Windows cannot group-kill a dead leader's survivors"
)
def test_reap_stale_dead_leader_live_child_group_kills_pid_as_pgid(
    daemon_home, monkeypatch
):
    # The recorded leader pid is DEAD but a re-parented child still serves the
    # port with our service identity → SIGKILL the process group using the
    # recorded pid AS the pgid (POSIX: the group id survives its leader).
    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="toy-a",
        pid=4242,
        port=51001,
        mode="user",
        argv=["/path/to/toy-a-agent", "--port", "51001"],
        started_at=1.0,
    )

    killed = []
    group_killed = []
    monkeypatch.setattr(ledger, "_pid_alive", lambda pid: False)
    monkeypatch.setattr(
        ledger,
        "_probe_health",
        lambda port: {"service": "gaia-agent-toy-a"} if port == 51001 else None,
    )
    monkeypatch.setattr(ledger, "_pid_cmdline", lambda pid: None)
    monkeypatch.setattr(ledger, "_tree_kill", lambda pid: killed.append(pid))
    monkeypatch.setattr(ledger, "_group_kill", lambda pid: group_killed.append(pid))

    result = ledger.reap_stale(_reap_specs())
    assert result == [4242]
    assert group_killed == [4242]
    assert killed == []  # never the live-pid path for a dead leader
    assert ledger.read_entries() == []


def _fake_pid_status(monkeypatch, status):
    """Make every pid exist with process status *status* (real `_pid_alive`)."""
    import psutil

    class _FakeProcess:
        def __init__(self, pid):
            self.pid = pid

        def status(self):
            return status

        def cmdline(self):
            return []  # a zombie's cmdline reads empty on Linux

    monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
    monkeypatch.setattr(psutil, "Process", _FakeProcess)


@pytest.mark.skipif(os.name == "nt", reason="Windows has no zombie processes")
def test_pid_alive_excludes_zombies(monkeypatch):
    # A zombie has exited and is only waiting to be reaped — not alive.
    import psutil

    from gaia.daemon.sidecars import ledger

    _fake_pid_status(monkeypatch, psutil.STATUS_ZOMBIE)
    assert ledger._pid_alive(4321) is False

    _fake_pid_status(monkeypatch, psutil.STATUS_RUNNING)
    assert ledger._pid_alive(4321) is True


@pytest.mark.skipif(
    os.name == "nt", reason="Windows cannot group-kill a dead leader's survivors"
)
def test_reap_stale_zombie_leader_takes_the_group_kill_path(
    daemon_home, monkeypatch, fake_os_name
):
    # An unreaped leader has already exited, so its re-parented child is what
    # still serves the port: group-kill, NOT the "pid reused, leave it" branch.
    import psutil

    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="toy-a",
        pid=4246,
        port=51005,
        mode="user",
        argv=["/path/to/toy-a-agent", "--port", "51005"],
        started_at=1.0,
    )

    killed = []
    group_killed = []
    _fake_pid_status(monkeypatch, psutil.STATUS_ZOMBIE)
    fake_os_name(ledger, "posix")
    monkeypatch.setattr(
        ledger,
        "_probe_health",
        lambda port: {"service": "gaia-agent-toy-a"} if port == 51005 else None,
    )
    monkeypatch.setattr(ledger, "_tree_kill", lambda pid: killed.append(pid))
    monkeypatch.setattr(ledger, "_group_kill", lambda pid: group_killed.append(pid))

    result = ledger.reap_stale(_reap_specs())
    assert result == [4246]
    assert group_killed == [4246]
    assert killed == []
    assert ledger.read_entries() == []


def _all_alive_and_ours(monkeypatch, ledger, killed):
    monkeypatch.setattr(ledger, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(ledger, "_probe_health", lambda port: None)
    by_pid = {
        e["pid"]: " ".join(e["argv"]) + " --host 127.0.0.1"
        for e in ledger.read_entries()
    }
    monkeypatch.setattr(ledger, "_pid_cmdline", lambda pid: by_pid.get(pid))
    monkeypatch.setattr(ledger, "_tree_kill", lambda pid: killed.append(pid))


def test_reap_stale_kills_every_orphan_of_the_same_agent(daemon_home, monkeypatch):
    # Repeated spawns of ONE agent that all outlived their daemon must all be
    # reaped — not just the most recently recorded one (#2474).
    from gaia.daemon.sidecars import ledger

    for i in range(3):
        port = 52000 + i
        ledger.record_spawn(
            agent_id="toy-a",
            pid=6000 + i,
            port=port,
            mode="user",
            argv=["/path/to/toy-a-agent", "--port", str(port)],
            started_at=float(i),
        )
    killed = []
    _all_alive_and_ours(monkeypatch, ledger, killed)

    assert ledger.reap_stale(_reap_specs()) == [6000, 6001, 6002]
    assert killed == [6000, 6001, 6002]
    assert ledger.read_entries() == []


def test_reap_stale_kills_a_live_orphan_of_an_uninstalled_agent(
    daemon_home, monkeypatch
):
    # The agent's spec is gone (uninstalled), but the recorded pid is alive and
    # its cmdline is ours: the cmdline gate alone is enough to reap it.
    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="gone-agent",
        pid=6100,
        port=52100,
        mode="user",
        argv=["/path/to/gone-agent", "--port", "52100"],
        started_at=1.0,
    )
    killed = []
    _all_alive_and_ours(monkeypatch, ledger, killed)

    assert ledger.reap_stale(_reap_specs()) == [6100]
    assert killed == [6100]
    assert ledger.read_entries() == []


def test_reap_stale_spares_a_reused_pid_of_an_uninstalled_agent(
    daemon_home, monkeypatch
):
    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="gone-agent",
        pid=6101,
        port=52101,
        mode="user",
        argv=["/path/to/gone-agent", "--port", "52101"],
        started_at=1.0,
    )
    killed = []
    group_killed = []
    monkeypatch.setattr(ledger, "_pid_alive", lambda pid: True)
    # Same binary, different port: a fresh process that is not this orphan.
    monkeypatch.setattr(
        ledger, "_pid_cmdline", lambda pid: "/path/to/gone-agent --port 52999"
    )
    monkeypatch.setattr(ledger, "_tree_kill", lambda pid: killed.append(pid))
    monkeypatch.setattr(ledger, "_group_kill", lambda pid: group_killed.append(pid))

    assert ledger.reap_stale(_reap_specs()) == []
    assert killed == [] and group_killed == []
    assert ledger.read_entries() == []


def test_reap_stale_never_group_kills_a_dead_uninstalled_agent(
    daemon_home, monkeypatch
):
    # No spec means no service id to confirm the port against, so a dead
    # leader is only logged — never a guessed group-kill.
    from gaia.daemon.sidecars import ledger

    ledger.record_spawn(
        agent_id="gone-agent",
        pid=6102,
        port=52102,
        mode="user",
        argv=["/path/to/gone-agent", "--port", "52102"],
        started_at=1.0,
    )
    killed = []
    group_killed = []
    monkeypatch.setattr(ledger, "_pid_alive", lambda pid: False)
    monkeypatch.setattr(ledger, "_probe_health", lambda port: {"service": "x"})
    monkeypatch.setattr(ledger, "_tree_kill", lambda pid: killed.append(pid))
    monkeypatch.setattr(ledger, "_group_kill", lambda pid: group_killed.append(pid))

    assert ledger.reap_stale(_reap_specs()) == []
    assert killed == [] and group_killed == []


class _HookManager:
    """Bare manager the registry can wire its ledger hooks onto."""

    def __init__(self, spec, mode=None, expected_api_version=None):
        self.spec = spec
        self.resolved_mode = mode or "user"
        self.pid = None
        self.port = None
        self.spawn_argv = []
        self.started_at = 0.0
        self.on_process_spawned = None
        self.on_process_reaped = None

    def spawn(self, pid, port):
        self.pid, self.port = pid, port
        self.spawn_argv = ["/path/to/toy-a-agent", "--port", str(port)]
        self.on_process_spawned(pid, port, self.spawn_argv)

    def reap(self):
        self.on_process_reaped()
        self.pid = None


def _daemon_registry():
    from gaia.daemon.server import _build_registry

    reg = _build_registry({"toy-a": _TOY_A}, forwarder=None)
    reg._manager_factory = _HookManager
    return reg


def test_registry_keeps_a_survivor_entry_across_a_respawn(daemon_home):
    # Attempt 1 outlives its shutdown (no reap fires), attempt 2 spawns and is
    # cleanly reaped: attempt 1's pid must still be in the ledger.
    from gaia.daemon.sidecars import ledger

    reg = _daemon_registry()
    m = reg._new_manager("toy-a", _TOY_A, None)
    m.spawn(7001, 53001)
    m.spawn(7002, 53002)
    m.reap()

    entries = ledger.read_entries()
    assert [(e["agent_id"], e["pid"], e["port"]) for e in entries] == [
        ("toy-a", 7001, 53001)
    ]
    assert entries[0]["argv"] == ["/path/to/toy-a-agent", "--port", "53001"]


def test_registry_clean_stop_drops_only_its_own_pid(daemon_home):
    from gaia.daemon.sidecars import ledger

    reg = _daemon_registry()
    m = reg._new_manager("toy-a", _TOY_A, None)
    m.spawn(7101, 53101)
    m.reap()
    assert ledger.read_entries() == []

    m.spawn(7102, 53102)
    assert [e["pid"] for e in ledger.read_entries()] == [7102]


# ===========================================================================
# sidecars/routes.py — build_agents_router() HTTP mapping
# ===========================================================================


class _FakeRegistry:
    """Duck-typed registry stub for route-layer tests. Route tests verify HTTP
    status/body mapping only — registry logic is covered above."""

    def __init__(
        self,
        *,
        ensure_result=None,
        ensure_error=None,
        list_result=None,
        stop_result=None,
        stop_error=None,
    ):
        self._ensure_result = ensure_result
        self._ensure_error = ensure_error
        self._list_result = list_result if list_result is not None else []
        self._stop_result = stop_result or {"agent_id": "gaia", "state": "stopped"}
        self._stop_error = stop_error
        self.ensure_calls = []
        self.stop_calls = []

    def ensure(self, agent_id, mode=None, dev_src_dir=None):
        self.ensure_calls.append((agent_id, mode, dev_src_dir))
        if self._ensure_error:
            raise self._ensure_error
        return self._ensure_result

    def list_agents(self):
        return self._list_result

    def stop(self, agent_id):
        self.stop_calls.append(agent_id)
        if self._stop_error:
            raise self._stop_error
        return self._stop_result


def _routes_client(registry, token="secret-tok"):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from gaia.daemon.sidecars.routes import build_agents_router

    app = FastAPI()
    app.include_router(build_agents_router(token, registry))
    return TestClient(app, raise_server_exceptions=False)


def _auth(token="secret-tok"):
    return {"Authorization": f"Bearer {token}"}


def test_get_agents_returns_list_agents_payload():
    reg = _FakeRegistry(
        list_result=[
            {"agent_id": "gaia", "state": "stopped", "mode": "user", "pid": None}
        ]
    )
    client = _routes_client(reg)
    r = client.get("/daemon/v1/agents", headers=_auth())
    assert r.status_code == 200
    body = r.json()
    assert body["agents"][0]["agent_id"] == "gaia"


def test_get_agents_entries_never_contain_token():
    reg = _FakeRegistry(
        list_result=[{"agent_id": "gaia", "state": "stopped", "mode": "user"}]
    )
    client = _routes_client(reg)
    r = client.get("/daemon/v1/agents", headers=_auth())
    for entry in r.json()["agents"]:
        assert "token" not in entry


def test_post_ensure_returns_token_in_body():
    reg = _FakeRegistry(
        ensure_result={
            "agent_id": "gaia",
            "state": "running",
            "mode": "user",
            "pid": 111,
            "port": 55000,
            "base_url": "http://127.0.0.1:55000",
            "api_version": "2.0",
            "agent_version": "0.2.0",
            "started_at": 123.0,
            "dev_src_dir": None,
            "token": "the-sidecar-token",
        }
    )
    client = _routes_client(reg)
    r = client.post("/daemon/v1/agents/gaia/ensure", headers=_auth(), json={})
    assert r.status_code == 200
    assert r.json()["token"] == "the-sidecar-token"


def test_post_ensure_omitted_body_defaults_mode_to_none():
    reg = _FakeRegistry(
        ensure_result={
            "agent_id": "gaia",
            "state": "running",
            "mode": "user",
            "token": "t",
        }
    )
    client = _routes_client(reg)
    r = client.post("/daemon/v1/agents/gaia/ensure", headers=_auth())
    assert r.status_code == 200
    assert reg.ensure_calls == [("gaia", None, None)]


def test_post_ensure_passes_mode_through():
    reg = _FakeRegistry(
        ensure_result={
            "agent_id": "gaia",
            "state": "running",
            "mode": "dev",
            "token": "t",
        }
    )
    client = _routes_client(reg)
    r = client.post(
        "/daemon/v1/agents/gaia/ensure", headers=_auth(), json={"mode": "dev"}
    )
    assert r.status_code == 200
    assert reg.ensure_calls == [("gaia", "dev", None)]


def test_post_ensure_passes_dev_src_dir_through():
    """#2588: the caller sends the dev_src_dir it believes it's asking for
    alongside mode, and the route must forward it verbatim to the registry's
    new comparison gate."""
    reg = _FakeRegistry(
        ensure_result={
            "agent_id": "gaia",
            "state": "running",
            "mode": "dev",
            "token": "t",
        }
    )
    client = _routes_client(reg)
    r = client.post(
        "/daemon/v1/agents/gaia/ensure",
        headers=_auth(),
        json={"mode": "dev", "dev_src_dir": "/some/path"},
    )
    assert r.status_code == 200
    assert reg.ensure_calls == [("gaia", "dev", "/some/path")]


def test_post_ensure_omitted_dev_src_dir_defaults_to_none():
    reg = _FakeRegistry(
        ensure_result={
            "agent_id": "gaia",
            "state": "running",
            "mode": "dev",
            "token": "t",
        }
    )
    client = _routes_client(reg)
    r = client.post(
        "/daemon/v1/agents/gaia/ensure", headers=_auth(), json={"mode": "dev"}
    )
    assert r.status_code == 200
    assert reg.ensure_calls[0][2] is None


def test_post_stop_returns_stopped_state():
    reg = _FakeRegistry(stop_result={"agent_id": "gaia", "state": "stopped"})
    client = _routes_client(reg)
    r = client.post("/daemon/v1/agents/gaia/stop", headers=_auth())
    assert r.status_code == 200
    assert r.json() == {"agent_id": "gaia", "state": "stopped"}


@pytest.mark.parametrize(
    "method,url",
    [
        ("get", "/daemon/v1/agents"),
        ("post", "/daemon/v1/agents/gaia/ensure"),
        ("post", "/daemon/v1/agents/gaia/stop"),
    ],
)
def test_all_agent_routes_require_a_valid_token(method, url):
    reg = _FakeRegistry()
    client = _routes_client(reg)
    r = getattr(client, method)(url)  # no Authorization header
    assert r.status_code == 401
    detail = r.json()["detail"]
    assert "Authorization" in detail


@pytest.mark.parametrize(
    "method,url",
    [
        ("get", "/daemon/v1/agents"),
        ("post", "/daemon/v1/agents/gaia/ensure"),
        ("post", "/daemon/v1/agents/gaia/stop"),
    ],
)
def test_all_agent_routes_reject_wrong_token(method, url):
    reg = _FakeRegistry()
    client = _routes_client(reg)
    r = getattr(client, method)(url, headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401


def test_unknown_agent_error_maps_to_404_listing_registered_ids():
    from gaia.daemon.sidecars.errors import UnknownAgentError

    reg = _FakeRegistry(
        ensure_error=UnknownAgentError("unknown agent 'bogus'; registered: gaia")
    )
    client = _routes_client(reg)
    r = client.post("/daemon/v1/agents/bogus/ensure", headers=_auth(), json={})
    assert r.status_code == 404
    assert "gaia" in r.json()["detail"]


def test_mode_conflict_error_maps_to_409_naming_both_modes():
    from gaia.daemon.sidecars.errors import ModeConflictError

    reg = _FakeRegistry(
        ensure_error=ModeConflictError(
            "gaia is running in 'dev' but 'user' was requested; stop it first"
        )
    )
    client = _routes_client(reg)
    r = client.post(
        "/daemon/v1/agents/gaia/ensure", headers=_auth(), json={"mode": "user"}
    )
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert "dev" in detail and "user" in detail


def test_dev_src_dir_resolution_error_maps_to_400():
    """#2588: a non-absolute dev_src_dir arriving over the wire (or any other
    dev-src-dir resolution failure surfaced by the registry gate) is a client
    error, not a 409 mode conflict and not a 502 spawn failure."""
    from gaia.daemon.sidecars.errors import DevSrcDirResolutionError

    distinctive = "DISTINCTIVE-DEV-SRC-DIR-ERROR"
    reg = _FakeRegistry(ensure_error=DevSrcDirResolutionError(distinctive))
    client = _routes_client(reg)
    r = client.post(
        "/daemon/v1/agents/gaia/ensure",
        headers=_auth(),
        json={"mode": "dev", "dev_src_dir": "relative/path"},
    )
    assert r.status_code == 400
    assert distinctive in r.json()["detail"]


def test_capacity_error_maps_to_409_naming_running_agents():
    from gaia.daemon.sidecars.errors import CapacityError

    reg = _FakeRegistry(
        ensure_error=CapacityError("capacity reached (max 3); running: gaia, toy-a")
    )
    client = _routes_client(reg)
    r = client.post("/daemon/v1/agents/toy-b/ensure", headers=_auth(), json={})
    assert r.status_code == 409
    assert "gaia" in r.json()["detail"]


@pytest.mark.parametrize(
    "err_cls_name",
    ["SidecarSpawnError", "HealthTimeoutError", "VersionMismatchError"],
)
def test_manager_level_ensure_errors_map_to_502_with_verbatim_detail(err_cls_name):
    from gaia.daemon.sidecars import errors as sidecar_errors

    err_cls = getattr(sidecar_errors, err_cls_name)
    distinctive = f"DISTINCTIVE-{err_cls_name}-MESSAGE"
    reg = _FakeRegistry(ensure_error=err_cls(distinctive))
    client = _routes_client(reg)
    r = client.post("/daemon/v1/agents/gaia/ensure", headers=_auth(), json={})
    assert r.status_code == 502
    assert distinctive in r.json()["detail"]


@pytest.mark.parametrize(
    ("err_cls_name", "kind"),
    [
        ("UnknownAgentError", "not_installed"),
        ("ModeConflictError", "mode_conflict"),
        ("DevSrcDirResolutionError", "mode_conflict"),
        ("CapacityError", "capacity"),
        ("SidecarSpawnError", "start_failed"),
        ("HealthTimeoutError", "start_failed"),
        ("VersionMismatchError", "out_of_date"),
    ],
)
def test_ensure_errors_name_their_kind_in_a_header(err_cls_name, kind):
    """A client picks the user's next step from this, not from the detail text."""
    from gaia.daemon.sidecars import errors as sidecar_errors

    reg = _FakeRegistry(ensure_error=getattr(sidecar_errors, err_cls_name)("x"))
    client = _routes_client(reg)
    r = client.post("/daemon/v1/agents/gaia/ensure", headers=_auth(), json={})
    assert r.headers[sidecar_errors.ERROR_KIND_HEADER] == kind


def test_stop_failed_error_maps_to_500_naming_surviving_pid():
    from gaia.daemon.sidecars.errors import StopFailedError

    reg = _FakeRegistry(stop_error=StopFailedError("pid 4242 survived shutdown"))
    client = _routes_client(reg)
    r = client.post("/daemon/v1/agents/gaia/stop", headers=_auth())
    assert r.status_code == 500
    assert "4242" in r.json()["detail"]


def test_stop_unknown_agent_maps_to_404():
    from gaia.daemon.sidecars.errors import UnknownAgentError

    reg = _FakeRegistry(
        stop_error=UnknownAgentError("unknown agent 'bogus'; registered: gaia")
    )
    client = _routes_client(reg)
    r = client.post("/daemon/v1/agents/bogus/stop", headers=_auth())
    assert r.status_code == 404
    assert "gaia" in r.json()["detail"]


# ===========================================================================
# app.py wiring — create_app(..., registry=...) mounts /daemon/v1/agents
# ===========================================================================


def test_create_app_mounts_agents_router_when_registry_given():
    from fastapi.testclient import TestClient

    from gaia.daemon.app import create_app

    reg = _FakeRegistry(list_result=[])
    app = create_app(
        token="tok-1",
        port=4001,
        pid=1,
        started_at=_t.time(),
        registry=reg,
    )
    client = TestClient(app)
    r = client.get("/daemon/v1/agents", headers=_auth("tok-1"))
    assert r.status_code == 200


def test_create_app_without_registry_does_not_mount_agents_routes():
    from fastapi.testclient import TestClient

    from gaia.daemon.app import create_app

    app = create_app(
        token="tok-1",
        port=4001,
        pid=1,
        started_at=_t.time(),
        registry=None,
    )
    client = TestClient(app)
    r = client.get("/daemon/v1/agents", headers=_auth("tok-1"))
    assert r.status_code == 404


@pytest.mark.skipif(os.name != "nt", reason="taskkill is the Windows kill path")
def test_tree_kill_names_the_pid_when_taskkill_hangs(monkeypatch):
    import subprocess

    from gaia.daemon.sidecars import ledger

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(ledger.subprocess, "run", hang)
    with pytest.raises(RuntimeError, match=r"pid 4321 hung.*within 30s"):
        ledger._tree_kill(4321)
