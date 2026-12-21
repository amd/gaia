# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which program the daemon's GAIA agent runs, and what an ensure may ask of it.

A client that talks to the Python agent must never be handed gaiacpp (or the
reverse) just because another client started the shared sidecar first.
"""

from __future__ import annotations

import pytest

from gaia.daemon.sidecars import fetch
from gaia.daemon.sidecars.spec import builtin_specs

_LIVE_FAKE_PIDS: set = set()


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    from gaia.daemon.sidecars import registry as registry_mod

    monkeypatch.setenv("GAIA_DAEMON_HOME", str(tmp_path / "host"))
    # The fake pids are made up; a real process on the runner may hold one.
    _LIVE_FAKE_PIDS.clear()
    monkeypatch.setattr(registry_mod, "pid_alive", _LIVE_FAKE_PIDS.__contains__)


@pytest.fixture()
def saved(monkeypatch):
    """The saved ``flagship_agent``; gaiacpp unless a test sets it."""
    choice = {"value": fetch.NATIVE_FLAGSHIP}
    monkeypatch.setattr(fetch, "saved_flagship", lambda: choice["value"])
    return choice


class _Manager:
    """Starts on ``requested_program`` or the saved choice, like the real one."""

    def __init__(self, spec, mode=None, **kwargs):
        self.spec = spec
        self.mode = "user"
        self.resolved_mode = None
        self.mode_agnostic = True
        self.requested_program = None
        self.program = None
        self.port = self.base_url = self.pid = self.started_at = None
        self.api_version = "1.0"
        self.agent_version = "0.1.0"
        self.auth_token = "tok"
        self.uses_ignored_lemonade = False
        self.exited_unexpectedly = False
        self._running = False
        self.starts = 0
        self.stops = 0
        self.busy = 0  # turns in flight, as /health reports them; None = not reported

    def active_runs(self):
        return self.busy

    @property
    def is_running(self):
        return self._running

    def start(self):
        self.starts += 1
        self.program = self.requested_program or fetch.saved_flagship()
        self.resolved_mode = "user"
        self.pid = 4000 + self.starts
        self.port = 50000 + self.starts
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._running = True
        _LIVE_FAKE_PIDS.add(self.pid)
        return self.base_url

    def shutdown(self):
        self.stops += 1
        self._running = False
        _LIVE_FAKE_PIDS.discard(self.pid)


def _registry():
    from gaia.daemon.sidecars.registry import SidecarRegistry

    reg = SidecarRegistry({"gaia": builtin_specs()["gaia"]})
    reg._manager_factory = _Manager
    return reg


def _manager(reg):
    return reg._managers["gaia"][0]


def test_entry_names_the_program_that_runs(saved):
    reg = _registry()
    assert reg.ensure("gaia")["program"] == fetch.NATIVE_FLAGSHIP
    listed = {a["agent_id"]: a for a in reg.list_agents()}
    assert listed["gaia"]["program"] == fetch.NATIVE_FLAGSHIP


def test_stopped_entry_names_no_program(saved):
    listed = {a["agent_id"]: a for a in _registry().list_agents()}
    assert listed["gaia"]["program"] is None


def test_expecting_another_program_than_the_running_one_is_refused(saved):
    from gaia.daemon.sidecars.errors import KIND_PROGRAM_CONFLICT, ProgramConflictError

    reg = _registry()
    reg.ensure("gaia")
    with pytest.raises(ProgramConflictError) as e:
        reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP)
    assert e.value.kind == KIND_PROGRAM_CONFLICT
    assert "running on gaiacpp, not gaiapy" in str(e.value)
    assert _manager(reg).stops == 0
    assert _manager(reg).program == fetch.NATIVE_FLAGSHIP


def test_expecting_a_program_that_is_not_saved_does_not_start_it(saved):
    from gaia.daemon.sidecars.errors import ProgramConflictError

    reg = _registry()
    with pytest.raises(ProgramConflictError, match="set to start on gaiacpp"):
        reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP)
    assert _manager(reg).starts == 0


def test_expecting_the_running_program_attaches(saved):
    reg = _registry()
    reg.ensure("gaia")
    entry = reg.ensure("gaia", program=fetch.NATIVE_FLAGSHIP)
    assert entry["program"] == fetch.NATIVE_FLAGSHIP
    assert _manager(reg).starts == 1


def test_replace_restarts_the_agent_on_the_program_asked_for(saved):
    reg = _registry()
    reg.ensure("gaia")
    entry = reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP, replace_program=True)
    manager = _manager(reg)
    assert entry["program"] == fetch.PYTHON_FLAGSHIP
    assert (manager.stops, manager.starts) == (1, 2)
    # Another client that expects it now attaches rather than conflicting.
    assert reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP)["program"] == "gaiapy"
    assert manager.starts == 2


@pytest.mark.parametrize(
    "busy, says", [(1, "another window is answering"), (None, "doesn't say")]
)
def test_replace_never_cuts_off_an_answer(saved, busy, says):
    from gaia.daemon.sidecars.errors import KIND_PROGRAM_BUSY, ProgramBusyError

    reg = _registry()
    reg.ensure("gaia")
    _manager(reg).busy = busy
    with pytest.raises(ProgramBusyError) as e:
        reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP, replace_program=True)
    assert e.value.kind == KIND_PROGRAM_BUSY
    assert says in str(e.value) and "running on gaiacpp" in str(e.value)
    manager = _manager(reg)
    assert (manager.stops, manager.starts, manager.program) == (0, 1, "gaiacpp")


def test_replace_starts_a_stopped_agent_on_the_program_asked_for(saved):
    reg = _registry()
    entry = reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP, replace_program=True)
    assert entry["program"] == fetch.PYTHON_FLAGSHIP


def test_an_explicit_switch_makes_the_saved_choice_start_again(saved):
    reg = _registry()
    reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP, replace_program=True)
    reg.stop("gaia", switch_to=fetch.NATIVE_FLAGSHIP)
    assert reg.ensure("gaia")["program"] == fetch.NATIVE_FLAGSHIP


@pytest.mark.parametrize(
    "agent_id, program",
    [("gaia", "gaia-agent"), ("other", fetch.PYTHON_FLAGSHIP)],
)
def test_check_program_rejects_what_is_not_a_flagship_program(agent_id, program):
    from gaia.daemon.sidecars.registry import check_program

    with pytest.raises(ValueError):
        check_program(agent_id, program)


def _client(registry):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from gaia.daemon.sidecars.routes import build_agents_router

    app = FastAPI()
    app.include_router(build_agents_router("tok", registry))
    return TestClient(app, raise_server_exceptions=False)


_AUTH = {"Authorization": "Bearer tok"}


def test_route_maps_a_program_conflict_to_409_with_its_kind(saved):
    from gaia.daemon.sidecars.errors import ERROR_KIND_HEADER, KIND_PROGRAM_CONFLICT

    reg = _registry()
    reg.ensure("gaia")
    r = _client(reg).post(
        "/daemon/v1/agents/gaia/ensure", json={"program": "gaiapy"}, headers=_AUTH
    )
    assert r.status_code == 409
    assert r.headers[ERROR_KIND_HEADER] == KIND_PROGRAM_CONFLICT


def test_route_passes_replace_through(saved):
    reg = _registry()
    reg.ensure("gaia")
    r = _client(reg).post(
        "/daemon/v1/agents/gaia/ensure",
        json={"program": "gaiapy", "replace_program": True},
        headers=_AUTH,
    )
    assert r.status_code == 200
    assert r.json()["program"] == "gaiapy"


def test_route_maps_a_busy_agent_to_409_with_its_kind(saved):
    from gaia.daemon.sidecars.errors import ERROR_KIND_HEADER, KIND_PROGRAM_BUSY

    reg = _registry()
    reg.ensure("gaia")
    _manager(reg).busy = 2
    r = _client(reg).post(
        "/daemon/v1/agents/gaia/ensure",
        json={"program": "gaiapy", "replace_program": True},
        headers=_AUTH,
    )
    assert r.status_code == 409
    assert r.headers[ERROR_KIND_HEADER] == KIND_PROGRAM_BUSY


@pytest.mark.parametrize(
    "body",
    [
        {"program": "nope"},
        {"program": 3},
        {"program": "gaiapy", "replace_program": "yes"},
    ],
)
def test_route_refuses_a_malformed_program_with_400(saved, body):
    r = _client(_registry()).post(
        "/daemon/v1/agents/gaia/ensure", json=body, headers=_AUTH
    )
    assert r.status_code == 400


@pytest.mark.parametrize(
    "body, count", [({"status": "ok", "active_runs": 3}, 3), ({"status": "ok"}, None)]
)
def test_the_manager_reads_active_runs_from_health(tmp_path, body, count):
    from gaia.daemon.sidecars import manager as mgr

    class _Resp:
        status_code = 200

        def json(self):
            return body

    m = mgr.AgentSidecarManager(
        builtin_specs()["gaia"], cache_dir=tmp_path, log_dir=tmp_path / "logs"
    )
    m.check_responsive = lambda timeout=None: None
    m.base_url = "http://127.0.0.1:1"
    m._http_get = lambda url, timeout: _Resp()
    assert m.active_runs() == count


# ---------------------------------------------------------------------------
# A terminal's move outlives an ordinary stop; only a real switch undoes it.
# ---------------------------------------------------------------------------


def _moved_by_a_terminal(reg):
    """The Agent UI runs gaiacpp; a terminal session moves it onto gaiapy."""
    reg.ensure("gaia")
    reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP, replace_program=True)
    return _manager(reg)


@pytest.mark.parametrize(
    "stop",
    [
        pytest.param(lambda reg: reg.stop("gaia"), id="settings-toggle-stop"),
        pytest.param(lambda reg: reg.stop_idle(), id="idle-stop"),
    ],
)
def test_an_ordinary_stop_keeps_the_terminal_session_on_its_program(saved, stop):
    reg = _registry()
    _moved_by_a_terminal(reg)
    stop(reg)
    assert not _manager(reg).is_running

    # The terminal's next turn: no false "switched elsewhere".
    entry = reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP)
    assert entry["program"] == fetch.PYTHON_FLAGSHIP


def test_the_agent_ui_restarting_a_stopped_agent_brings_it_back_on_the_pin(saved):
    reg = _registry()
    _moved_by_a_terminal(reg)
    reg.stop("gaia")
    assert reg.ensure("gaia")["program"] == fetch.PYTHON_FLAGSHIP
    assert reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP)["program"] == "gaiapy"


def test_a_daemon_restart_keeps_the_terminal_session_on_its_program(saved):
    reg = _registry()
    _moved_by_a_terminal(reg)
    reg.shutdown_all()

    fresh = _registry()  # a new daemon process: only the pin file remains
    entry = fresh.ensure("gaia", program=fetch.PYTHON_FLAGSHIP)
    assert entry["program"] == fetch.PYTHON_FLAGSHIP


def test_a_crash_mid_stream_restarts_on_the_terminals_program(saved):
    reg = _registry()
    manager = _moved_by_a_terminal(reg)
    manager.busy = 1  # a turn is streaming when the sidecar dies
    manager._running = False
    manager.exited_unexpectedly = True

    assert reg.restart_if_crashed("gaia")
    assert _manager(reg).program == fetch.PYTHON_FLAGSHIP
    assert reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP)["program"] == "gaiapy"


def test_a_plain_stop_mid_stream_is_still_a_stop_not_a_switch(saved):
    reg = _registry()
    manager = _moved_by_a_terminal(reg)
    reg.relayed_turns = lambda agent_id: 1
    manager.busy = 1
    reg.stop("gaia")  # e.g. `gaia daemon stop-agent gaia`
    assert not manager.is_running
    reg.relayed_turns = lambda agent_id: 0
    assert reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP)["program"] == "gaiapy"


def test_a_real_switch_is_reported_as_one(saved):
    from gaia.daemon.sidecars.errors import ProgramConflictError

    reg = _registry()
    _moved_by_a_terminal(reg)
    reg.stop("gaia", switch_to=fetch.NATIVE_FLAGSHIP)
    with pytest.raises(ProgramConflictError, match="set to start on gaiacpp"):
        reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP)


def test_the_pin_lapses_once_the_saved_choice_changes(saved):
    reg = _registry()
    _moved_by_a_terminal(reg)
    reg.stop("gaia")
    assert fetch.pinned_flagship() == fetch.PYTHON_FLAGSHIP
    saved["value"] = fetch.PYTHON_FLAGSHIP
    assert fetch.pinned_flagship() is None
    saved["value"] = fetch.NATIVE_FLAGSHIP  # back to the value the pin was over
    assert fetch.pinned_flagship() == fetch.PYTHON_FLAGSHIP


def test_a_replace_onto_the_saved_program_leaves_no_pin(saved):
    saved["value"] = fetch.PYTHON_FLAGSHIP
    reg = _registry()
    reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP, replace_program=True)
    assert not fetch._flagship_pin_path().exists()


@pytest.mark.parametrize(
    "content", ["not json", '{"program": "gaia-agent", "over": "gaiacpp"}', "[]"]
)
def test_a_damaged_pin_file_is_a_loud_error_naming_it(saved, content):
    from gaia.daemon.sidecars.errors import SidecarError

    path = fetch._flagship_pin_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    with pytest.raises(SidecarError, match="Delete that file"):
        fetch.pinned_flagship()


# ---------------------------------------------------------------------------
# A switch from Settings never cuts off an answer, the terminal's included.
# ---------------------------------------------------------------------------


def test_a_switch_mid_turn_in_the_terminal_is_refused(saved):
    from gaia.daemon.sidecars.errors import KIND_PROGRAM_BUSY, ProgramBusyError

    reg = _registry()
    manager = _moved_by_a_terminal(reg)
    reg.relayed_turns = lambda agent_id: 1 if agent_id == "gaia" else 0
    manager.busy = None  # a gaiapy too old to count its turns
    with pytest.raises(ProgramBusyError) as e:
        reg.stop("gaia", switch_to=fetch.NATIVE_FLAGSHIP)
    assert e.value.kind == KIND_PROGRAM_BUSY
    assert "terminal" in str(e.value) and "Nothing was changed" in str(e.value)
    assert manager.is_running and manager.stops == 1  # only the terminal's replace
    # The refused switch changed nothing: the terminal keeps its program.
    assert fetch.pinned_flagship() == fetch.PYTHON_FLAGSHIP


def test_a_switch_while_the_agent_counts_an_open_turn_is_refused(saved):
    from gaia.daemon.sidecars.errors import ProgramBusyError

    reg = _registry()
    manager = _moved_by_a_terminal(reg)
    manager.busy = 2
    with pytest.raises(ProgramBusyError, match="another window"):
        reg.stop("gaia", switch_to=fetch.NATIVE_FLAGSHIP)
    assert manager.is_running


def test_a_switch_goes_through_once_the_answer_finishes(saved):
    from gaia.daemon.sidecars.errors import ProgramBusyError

    reg = _registry()
    manager = _moved_by_a_terminal(reg)
    turns = {"open": 1}
    reg.relayed_turns = lambda agent_id: turns["open"]
    with pytest.raises(ProgramBusyError):
        reg.stop("gaia", switch_to=fetch.NATIVE_FLAGSHIP)
    turns["open"] = 0
    manager.busy = None  # doesn't count; the Agent UI vouches for its own chats
    assert reg.stop("gaia", switch_to=fetch.NATIVE_FLAGSHIP)["state"] == "stopped"
    assert reg.ensure("gaia")["program"] == fetch.NATIVE_FLAGSHIP


def test_a_switch_to_the_program_already_running_stops_nothing(saved):
    reg = _registry()
    manager = _moved_by_a_terminal(reg)
    manager.busy = 1  # answering, which a no-op switch must not disturb
    saved["value"] = fetch.NATIVE_FLAGSHIP
    assert reg.stop("gaia", switch_to=fetch.PYTHON_FLAGSHIP)["state"] == "running"
    assert manager.is_running and manager.stops == 1


def test_a_terminal_launch_mid_turn_in_another_terminal_is_refused(saved):
    from gaia.daemon.sidecars.errors import ProgramBusyError

    reg = _registry()
    reg.ensure("gaia")
    _manager(reg).busy = 0
    reg.relayed_turns = lambda agent_id: 1
    with pytest.raises(ProgramBusyError):
        reg.ensure("gaia", program=fetch.PYTHON_FLAGSHIP, replace_program=True)
    assert _manager(reg).program == fetch.NATIVE_FLAGSHIP


def test_route_maps_a_switch_mid_turn_to_409_program_busy(saved):
    from gaia.daemon.sidecars.errors import ERROR_KIND_HEADER, KIND_PROGRAM_BUSY

    reg = _registry()
    _moved_by_a_terminal(reg)
    reg.relayed_turns = lambda agent_id: 1
    r = _client(reg).post(
        "/daemon/v1/agents/gaia/stop", json={"switch_to": "gaiacpp"}, headers=_AUTH
    )
    assert r.status_code == 409
    assert r.headers[ERROR_KIND_HEADER] == KIND_PROGRAM_BUSY
    assert _manager(reg).is_running


@pytest.mark.parametrize("body", [{"switch_to": "nope"}, {"switch_to": 1}])
def test_route_refuses_a_malformed_switch_with_400(saved, body):
    r = _client(_registry()).post(
        "/daemon/v1/agents/gaia/stop", json=body, headers=_AUTH
    )
    assert r.status_code == 400


def test_route_stop_without_a_body_still_stops(saved):
    reg = _registry()
    reg.ensure("gaia")
    r = _client(reg).post("/daemon/v1/agents/gaia/stop", headers=_AUTH)
    assert r.status_code == 200
    assert not _manager(reg).is_running


def test_relayed_turns_are_counted_per_agent():
    from gaia.daemon.relay import RelayTurns

    turns = RelayTurns()
    end = turns.hold("gaia")
    other = turns.hold("other")
    assert (turns.count, turns.count_for("gaia"), turns.count_for("other")) == (2, 1, 1)
    end()
    end()  # ending twice counts once
    other()
    assert (turns.count, turns.count_for("gaia")) == (0, 0)


def test_a_hung_agent_with_nothing_relayed_can_still_be_switched_away_from(saved):
    from gaia.daemon.sidecars.errors import HealthTimeoutError

    reg = _registry()
    manager = _moved_by_a_terminal(reg)

    def _hung():
        raise HealthTimeoutError("no answer from /health")

    manager.active_runs = _hung
    assert reg.stop("gaia", switch_to=fetch.NATIVE_FLAGSHIP)["state"] == "stopped"


def test_a_stop_whose_process_survives_still_fails_loudly(saved):
    from gaia.daemon.sidecars.errors import StopFailedError

    reg = _registry()
    reg.ensure("gaia")
    manager = _manager(reg)
    survivor = manager.pid

    def shutdown_that_leaves_the_process():
        _Manager.shutdown(manager)
        _LIVE_FAKE_PIDS.add(survivor)

    manager.shutdown = shutdown_that_leaves_the_process
    with pytest.raises(StopFailedError, match="survived the tree-kill"):
        reg.stop("gaia")


def test_a_real_process_on_a_fake_pid_does_not_fail_a_stop(saved):
    import os

    reg = _registry()
    reg.ensure("gaia")
    # Pretend the runner already has a real process on the fake pid.
    _manager(reg).pid = os.getpid()
    reg.stop("gaia")
    assert not _manager(reg).is_running
