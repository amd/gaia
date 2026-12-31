# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A daemon exits on its own once nothing can reach it (#5293).

Test runs used to leave dozens of daemons polling a deleted temp home forever.
"""

from __future__ import annotations

import logging
import math
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from gaia.daemon import instance as instance_mod
from gaia.daemon import lifetime
from gaia.daemon import server as daemon_server
from gaia.daemon import singleton
from gaia.daemon.errors import DaemonStartError


@pytest.fixture()
def daemon_home(tmp_path, monkeypatch):
    home = tmp_path / "host"
    monkeypatch.setenv("GAIA_DAEMON_HOME", str(home))
    return home


@pytest.fixture()
def registered(daemon_home):
    instance_mod.write_instance(
        instance_mod.DaemonInstance(pid=os.getpid(), port=1, token="t")
    )
    return daemon_home


@pytest.fixture()
def dead_pid():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=30)
    return proc.pid


# -- GAIA_DAEMON_EXIT_WITH_PID ------------------------------------------------


def test_exit_with_pid_unset_means_no_tie(monkeypatch):
    monkeypatch.delenv(lifetime.EXIT_WITH_PID_ENV, raising=False)
    assert lifetime.exit_with_pid_from_env() is None


@pytest.mark.parametrize("raw", ["", "   "])
def test_exit_with_pid_blank_means_no_tie(monkeypatch, raw):
    monkeypatch.setenv(lifetime.EXIT_WITH_PID_ENV, raw)
    assert lifetime.exit_with_pid_from_env() is None


def test_exit_with_pid_reads_a_pid(monkeypatch):
    monkeypatch.setenv(lifetime.EXIT_WITH_PID_ENV, " 4321 ")
    assert lifetime.exit_with_pid_from_env() == 4321


@pytest.mark.parametrize("raw", ["abc", "12x", "0", "-5", "1.5"])
def test_exit_with_pid_rejects_a_non_pid_loudly(monkeypatch, raw):
    monkeypatch.setenv(lifetime.EXIT_WITH_PID_ENV, raw)
    with pytest.raises(DaemonStartError, match=lifetime.EXIT_WITH_PID_ENV):
        lifetime.exit_with_pid_from_env()


def test_test_session_ties_its_daemons_to_itself():
    # Set by the root conftest; every daemon a test starts inherits it.
    assert os.environ[lifetime.EXIT_WITH_PID_ENV] == str(os.getpid())


# -- exit_reason ---------------------------------------------------------------


def test_no_reason_while_home_and_state_file_exist(registered):
    assert lifetime.exit_reason() is None
    assert lifetime.exit_reason(os.getpid()) is None


def test_reason_when_home_is_gone(daemon_home):
    reason = lifetime.exit_reason()
    assert reason is not None and str(daemon_home) in reason


def test_reason_when_home_was_deleted_after_registering(registered):
    shutil.rmtree(registered, ignore_errors=True)
    assert lifetime.exit_reason() is not None


def test_reason_when_only_the_state_file_is_gone(registered):
    # What a Windows rmtree leaves when the daemon holds its log open.
    (registered / "daemon.log").write_text("held open", encoding="utf-8")
    instance_mod.remove_instance()
    reason = lifetime.exit_reason()
    assert reason is not None and "instance.json" in reason


def test_a_state_path_that_is_a_folder_is_not_a_state_file(registered):
    instance_mod.remove_instance()
    (registered / "instance.json").mkdir()
    assert lifetime.exit_reason() is not None


def test_reason_when_the_tied_process_has_exited(registered, dead_pid):
    reason = lifetime.exit_reason(dead_pid)
    assert reason is not None
    assert str(dead_pid) in reason and lifetime.EXIT_WITH_PID_ENV in reason


def test_home_is_checked_before_the_tied_pid(daemon_home, dead_pid):
    reason = lifetime.exit_reason(dead_pid)
    assert str(daemon_home) in reason


# -- GAIA_APP_PATH: the desktop app that started the daemon (#6682) -------------


@pytest.fixture()
def app_file(tmp_path):
    app = tmp_path / "GAIA.AppImage"
    app.write_text("app", encoding="utf-8")
    return app


@pytest.fixture()
def app_bundle(tmp_path):
    exe = tmp_path / "Applications" / "GAIA.app" / "Contents" / "MacOS" / "GAIA"
    exe.parent.mkdir(parents=True)
    exe.write_text("app", encoding="utf-8")
    return exe


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_app_path_unset_means_no_tie(monkeypatch, raw):
    if raw is None:
        monkeypatch.delenv(lifetime.APP_PATH_ENV, raising=False)
    else:
        monkeypatch.setenv(lifetime.APP_PATH_ENV, raw)
    assert lifetime.app_path_from_env() is None


def test_app_path_reads_an_existing_app(monkeypatch, app_file):
    monkeypatch.setenv(lifetime.APP_PATH_ENV, f" {app_file} ")
    assert lifetime.app_path_from_env() == str(app_file)


def test_a_relative_app_path_is_refused(monkeypatch, app_file):
    monkeypatch.chdir(app_file.parent)
    monkeypatch.setenv(lifetime.APP_PATH_ENV, app_file.name)
    with pytest.raises(DaemonStartError, match=lifetime.APP_PATH_ENV):
        lifetime.app_path_from_env()


def test_an_app_already_removed_at_start_is_refused_loudly(monkeypatch, tmp_path):
    missing = tmp_path / "Trash" / "GAIA.AppImage"
    monkeypatch.setenv(lifetime.APP_PATH_ENV, str(missing))
    with pytest.raises(DaemonStartError) as err:
        lifetime.app_path_from_env()
    assert str(missing) in str(err.value)
    assert lifetime.APP_PATH_ENV in str(err.value)


def test_no_reason_while_the_app_is_installed(registered, app_file):
    assert lifetime.exit_reason(app_path=str(app_file)) is None


def test_reason_when_the_appimage_is_deleted(registered, app_file):
    app_file.unlink()
    reason = lifetime.exit_reason(app_path=str(app_file))
    assert reason is not None and str(app_file) in reason


def test_reason_when_the_mac_app_is_moved_to_the_trash(registered, app_bundle):
    bundle = app_bundle.parents[2]
    trash = bundle.parent.parent / ".Trash"
    trash.mkdir()
    shutil.move(str(bundle), str(trash / bundle.name))
    reason = lifetime.exit_reason(app_path=str(app_bundle))
    assert reason is not None and str(app_bundle) in reason


def test_a_replaced_app_at_the_same_path_keeps_the_daemon(registered, app_file):
    # An in-place upgrade writes the new app where the old one was.
    app_file.unlink()
    app_file.write_text("new app", encoding="utf-8")
    assert lifetime.exit_reason(app_path=str(app_file)) is None


def test_home_is_checked_before_the_app(daemon_home, tmp_path):
    reason = lifetime.exit_reason(app_path=str(tmp_path / "gone"))
    assert str(daemon_home) in reason


# -- LifetimeWatch ---------------------------------------------------------------


def _watch(on_exit, **kwargs):
    return lifetime.LifetimeWatch(on_exit, interval=0.02, **kwargs)


@pytest.mark.parametrize(
    "bad_interval", [0, -1, float("nan"), float("inf"), float("-inf"), 1e12]
)
def test_watch_rejects_a_non_positive_interval(bad_interval):
    with pytest.raises(ValueError, match="interval"):
        lifetime.LifetimeWatch(lambda _r: None, interval=bad_interval)


def test_watch_does_nothing_while_the_daemon_is_reachable(registered):
    calls = []
    watch = _watch(calls.append)
    watch.start()
    try:
        threading.Event().wait(0.2)
    finally:
        watch.stop()
    assert calls == []


def test_watch_exits_once_when_the_state_file_disappears(registered, caplog):
    fired = threading.Event()
    calls = []

    def on_exit(reason):
        calls.append(reason)
        fired.set()

    watch = _watch(on_exit)
    with caplog.at_level(logging.WARNING, logger="gaia.daemon.lifetime"):
        watch.start()
        try:
            instance_mod.remove_instance()
            assert fired.wait(5), "the watch never noticed instance.json was gone"
            threading.Event().wait(0.2)  # would a second call follow?
        finally:
            watch.stop()
    assert len(calls) == 1 and "instance.json" in calls[0]
    # Only this module's records: another test's leftover thread may log too.
    warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and r.name == "gaia.daemon.lifetime"
    ]
    assert len(warnings) == 1
    assert str(registered) in warnings[0].getMessage()


def test_watch_exits_when_the_tied_process_exits(registered):
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
    )
    fired = threading.Event()
    watch = _watch(lambda _r: fired.set(), exit_with_pid=proc.pid)
    watch.start()
    try:
        threading.Event().wait(0.1)
        assert not fired.is_set()
        proc.kill()
        proc.wait(timeout=30)
        assert fired.wait(5)
    finally:
        watch.stop()
        if proc.poll() is None:
            proc.kill()


def test_watch_exits_when_the_app_is_removed(registered, app_file):
    fired = threading.Event()
    calls = []

    def on_exit(reason):
        calls.append(reason)
        fired.set()

    watch = _watch(on_exit, app_path=str(app_file))
    watch.start()
    try:
        threading.Event().wait(0.1)
        assert not fired.is_set()
        app_file.unlink()
        assert fired.wait(5), "the watch never noticed the app was removed"
    finally:
        watch.stop()
    assert len(calls) == 1 and str(app_file) in calls[0]


def test_watch_stop_is_safe_before_start_and_twice():
    watch = _watch(lambda _r: None)
    watch.stop()
    watch.start()
    watch.stop()
    watch.stop()


def test_watch_stop_from_its_own_callback_does_not_deadlock(daemon_home):
    done = threading.Event()
    holder = {}

    def on_exit(_reason):
        holder["watch"].stop()
        done.set()

    holder["watch"] = _watch(on_exit)
    holder["watch"].start()
    assert done.wait(5)


# -- server wiring ---------------------------------------------------------------


def _register(lifetime_watch, **overrides):
    kwargs = dict(
        specs={},
        pid=4242,
        port=55123,
        token="tok",
        host="127.0.0.1",
        started_at=1.0,
        refresher=mock.Mock(),
        clock=mock.Mock(),
        lemonade_owner=mock.Mock(),
        lemonade_clients=mock.Mock(),
        lifetime=lifetime_watch,
    )
    kwargs.update(overrides)
    return daemon_server._build_register(**kwargs)


def test_register_starts_the_watch_after_instance_json_exists(daemon_home):
    seen = []
    watch = mock.Mock()
    watch.start.side_effect = lambda: seen.append(
        instance_mod.read_instance() is not None
    )
    _register(watch)()
    assert seen == [True]


def test_watch_start_failure_rolls_back_registration(daemon_home):
    watch = mock.Mock()
    watch.start.side_effect = RuntimeError("watch exploded")
    refresher, clock = mock.Mock(), mock.Mock()
    register = _register(watch, refresher=refresher, clock=clock)
    with pytest.raises(RuntimeError, match="watch exploded"):
        register()
    refresher.stop.assert_called_once()
    clock.stop.assert_called_once()
    assert instance_mod.read_instance() is None


def test_deregister_stops_the_watch_first(daemon_home):
    calls = []
    watch = mock.Mock()
    watch.stop.side_effect = lambda: calls.append("lifetime.stop")
    clients = mock.Mock()
    clients.stop.side_effect = lambda: calls.append("clients.stop")
    daemon_server._build_deregister(
        registry=mock.Mock(),
        custody_store=mock.Mock(),
        pid=1,
        refresher=mock.Mock(),
        clock=mock.Mock(),
        lemonade=mock.Mock(),
        lemonade_owner=mock.Mock(),
        lemonade_clients=clients,
        lifetime=watch,
    )()
    assert calls[:2] == ["lifetime.stop", "clients.stop"]


# -- idle exit outside the default home ----------------------------------------


def test_idle_limit_defaults_to_two_hours(monkeypatch):
    monkeypatch.delenv(lifetime.IDLE_EXIT_ENV, raising=False)
    assert lifetime.idle_exit_seconds_from_env() == 120 * 60.0


def test_idle_limit_reads_minutes_and_zero_turns_it_off(monkeypatch):
    monkeypatch.setenv(lifetime.IDLE_EXIT_ENV, " 30 ")
    assert lifetime.idle_exit_seconds_from_env() == 1800.0
    monkeypatch.setenv(lifetime.IDLE_EXIT_ENV, "0")
    assert lifetime.idle_exit_seconds_from_env() is None


@pytest.mark.parametrize("raw", ["abc", "1.5", "-1"])
def test_idle_limit_rejects_a_bad_value_loudly(monkeypatch, raw):
    monkeypatch.setenv(lifetime.IDLE_EXIT_ENV, raw)
    with pytest.raises(DaemonStartError, match=lifetime.IDLE_EXIT_ENV):
        lifetime.idle_exit_seconds_from_env()


def test_a_scratch_home_is_not_the_default(registered):
    assert lifetime.is_default_home() is False


def test_the_machine_home_is_the_default(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("GAIA_DAEMON_HOME", str(tmp_path / ".gaia" / "host"))
    assert lifetime.is_default_home() is True


def test_an_unused_scratch_daemon_exits_after_the_limit(registered):
    reason = lifetime.exit_reason(idle_seconds=7200.0, idle_limit=7200.0)
    assert reason is not None and "nothing has used it" in reason


@pytest.mark.parametrize("idle", [None, 7199.0])
def test_a_used_or_recently_used_daemon_stays(registered, idle):
    assert lifetime.exit_reason(idle_seconds=idle, idle_limit=7200.0) is None


def test_no_limit_means_no_idle_exit(registered):
    assert lifetime.exit_reason(idle_seconds=10**9, idle_limit=None) is None


def test_the_default_home_never_idles_out(registered, monkeypatch):
    monkeypatch.setattr(lifetime, "is_default_home", lambda: True)
    assert lifetime.exit_reason(idle_seconds=10**9, idle_limit=60.0) is None


def test_the_watch_shuts_an_idle_scratch_daemon_down(registered):
    reasons = []
    done = threading.Event()

    def on_exit(reason):
        reasons.append(reason)
        done.set()

    watch = lifetime.LifetimeWatch(
        on_exit, idle=lambda: 120.0, idle_limit=60.0, interval=0.05
    )
    watch.start()
    try:
        assert done.wait(5)
    finally:
        watch.stop()
    assert "nothing has used it" in reasons[0]


def test_a_failing_idle_probe_does_not_stop_the_home_checks(registered, caplog):
    reasons = []
    done = threading.Event()

    def on_exit(reason):
        reasons.append(reason)
        done.set()

    def broken_probe():
        raise RuntimeError("database is locked")

    watch = lifetime.LifetimeWatch(
        on_exit, idle=broken_probe, idle_limit=60.0, interval=0.05
    )
    with caplog.at_level(logging.ERROR, logger="gaia.daemon.lifetime"):
        watch.start()
        try:
            threading.Event().wait(0.2)
            assert reasons == []
            instance_mod.remove_instance()
            assert done.wait(5), "a failing idle probe killed the lifetime watch"
        finally:
            watch.stop()
    assert "instance.json" in reasons[0]
    assert any("idle check failed" in r.getMessage() for r in caplog.records)


# -- one daemon per home -------------------------------------------------------


def _record(pid, port=1):
    instance_mod.write_instance(
        instance_mod.DaemonInstance(pid=pid, port=port, token="t")
    )


def test_a_daemon_still_recorded_keeps_running(registered):
    assert lifetime.exit_reason(own_pid=os.getpid()) is None


def test_a_daemon_another_one_replaced_in_instance_json_exits(registered, dead_pid):
    # Dead or alive, the recorded daemon is what every client now reaches.
    _record(dead_pid)
    reason = lifetime.exit_reason(own_pid=os.getpid())
    assert reason is not None and f"another daemon (pid {dead_pid})" in reason


def test_without_its_own_pid_the_record_is_not_compared(registered, dead_pid):
    _record(dead_pid)
    assert lifetime.exit_reason() is None


def test_the_watch_exits_once_another_daemon_takes_the_home(registered, dead_pid):
    fired = threading.Event()
    calls = []

    def on_exit(reason):
        calls.append(reason)
        fired.set()

    watch = _watch(on_exit, own_pid=os.getpid())
    watch.start()
    try:
        threading.Event().wait(0.1)
        assert not fired.is_set()
        _record(dead_pid)
        assert fired.wait(5), "the watch never noticed it was replaced"
    finally:
        watch.stop()
    assert "another daemon" in calls[0]


def test_no_serving_daemon_without_a_record(daemon_home):
    assert lifetime.serving_daemon(os.getpid()) is None


def test_its_own_record_is_not_another_daemon(registered, monkeypatch):
    monkeypatch.setattr(lifetime, "is_live", lambda _inst: True)
    assert lifetime.serving_daemon(os.getpid()) is None


def test_a_stale_record_is_not_a_serving_daemon(daemon_home, dead_pid):
    _record(dead_pid)
    assert lifetime.serving_daemon(os.getpid()) is None


def test_a_live_daemon_in_the_record_is_found(daemon_home, monkeypatch):
    _record(4321, port=5555)
    monkeypatch.setattr(lifetime, "is_live", lambda inst: inst.pid == 4321)
    found = lifetime.serving_daemon(os.getpid())
    assert found is not None and (found.pid, found.port) == (4321, 5555)


def test_a_second_daemon_exits_before_binding_a_port(
    daemon_home, monkeypatch, caplog, tmp_path
):
    # run() locks the GAIA home first; keep that off the worker's shared one.
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    _record(4321, port=5555)
    other = instance_mod.read_instance()
    monkeypatch.setattr(lifetime, "serving_daemon", lambda _pid: other)
    # Process-wide setup run() does first; not what this test is about.
    for target in (
        "gaia.logger.configure",
        "gaia.tls.use_os_trust_store",
        "gaia.login_path.apply_login_path",
    ):
        monkeypatch.setattr(target, mock.Mock())
    for target, what in (
        ("gaia.daemon.migrate.run_migrations", "migrations ran"),
        ("gaia.daemon.server.find_free_port", "a port was bound"),
    ):
        monkeypatch.setattr(target, mock.Mock(side_effect=AssertionError(what)))
    with caplog.at_level(logging.WARNING, logger="gaia.daemon.server"):
        daemon_server.run()
    assert any(
        "another daemon (pid 4321, port 5555)" in r.getMessage() for r in caplog.records
    )
    assert instance_mod.read_instance() == other  # still the other daemon's
    # A lock left held reads as a busy daemon to every later start in this home.
    assert singleton._held is None
    assert not singleton.held_elsewhere()


# -- exit after the last app closes --------------------------------------------


def test_a_daemon_stays_while_an_app_or_other_work_uses_it(registered):
    assert lifetime.exit_reason(apps_closed_seconds=None) is None


def test_a_daemon_stays_through_a_quick_relaunch(registered):
    almost = lifetime.APPS_CLOSED_GRACE_SECONDS - 1
    assert lifetime.exit_reason(apps_closed_seconds=almost) is None


def test_a_daemon_exits_once_the_last_app_has_been_gone_a_while(registered):
    reason = lifetime.exit_reason(
        apps_closed_seconds=lifetime.APPS_CLOSED_GRACE_SECONDS
    )
    assert reason is not None and "last GAIA app closed" in reason


def test_the_default_home_also_exits_after_the_last_app(registered, monkeypatch):
    monkeypatch.setattr(lifetime, "is_default_home", lambda: True)
    reason = lifetime.exit_reason(apps_closed_seconds=600.0)
    assert reason is not None and "last GAIA app closed" in reason


def test_the_watch_shuts_down_a_daemon_its_apps_left(registered):
    reasons = []
    done = threading.Event()
    gone_for = [None]

    def on_exit(reason):
        reasons.append(reason)
        done.set()

    watch = lifetime.LifetimeWatch(
        on_exit, apps_closed=lambda: gone_for[0], interval=0.02
    )
    watch.start()
    try:
        threading.Event().wait(0.1)
        assert not done.is_set()
        gone_for[0] = lifetime.APPS_CLOSED_GRACE_SECONDS
        assert done.wait(5), "the daemon outlived the app it served"
    finally:
        watch.stop()
    assert "last GAIA app closed" in reasons[0]


def test_a_failing_apps_probe_only_delays_the_exit(registered, caplog):
    calls = []

    def broken():
        calls.append(1)
        raise RuntimeError("automations file is locked")

    reasons = []
    watch = lifetime.LifetimeWatch(reasons.append, apps_closed=broken, interval=0.02)
    with caplog.at_level(logging.ERROR, logger="gaia.daemon.lifetime"):
        watch.start()
        try:
            threading.Event().wait(0.2)
        finally:
            watch.stop()
    assert calls and reasons == []


# -- DaemonIdle: what counts as use --------------------------------------------


class _Fake:
    def __init__(self):
        self.clients_idle = 0.0
        self.slots_idle = math.inf
        self.jobs_pending = False
        self.job_reads = 0

    def jobs(self):
        self.job_reads += 1
        return self.jobs_pending

    def idle(self, limit=600.0):
        return lifetime.DaemonIdle(
            clients_idle=lambda: self.clients_idle,
            slots_idle=lambda: self.slots_idle,
            jobs_pending=self.jobs,
            limit=limit,
        )


def test_a_connected_client_means_in_use():
    fake = _Fake()
    fake.clients_idle = None
    assert fake.idle()() is None


def test_a_held_or_queued_model_slot_means_in_use():
    fake = _Fake()
    fake.clients_idle = 10_000.0
    fake.slots_idle = None
    assert fake.idle()() is None


def test_a_recent_slot_lease_keeps_the_idle_time_short():
    fake = _Fake()
    fake.clients_idle = 10_000.0
    fake.slots_idle = 30.0
    assert fake.idle()() == 30.0


def test_a_pending_job_keeps_it_only_once_past_the_limit():
    fake = _Fake()
    fake.jobs_pending = True
    fake.clients_idle = 100.0
    assert fake.idle()() == 100.0
    assert fake.job_reads == 0
    fake.clients_idle = 700.0
    assert fake.idle()() is None
    assert fake.job_reads == 1


def test_past_the_limit_with_nothing_pending_reports_the_idle_time():
    fake = _Fake()
    fake.clients_idle = 700.0
    assert fake.idle()() == 700.0


# -- ModelSlotBroker: when the slot was last used ------------------------------


def test_the_broker_reports_how_long_the_slot_sat_unused():
    from gaia.daemon.broker import ModelSlotBroker

    now = [100.0]
    broker = ModelSlotBroker(time_fn=lambda: now[0])
    assert broker.snapshot()["last_activity_s_ago"] is None
    lease = broker.acquire("m", holder="t", timeout=1)
    now[0] = 103.0
    broker.release(lease.lease_id)
    now[0] = 110.0
    assert broker.snapshot()["last_activity_s_ago"] == 7.0


@pytest.mark.parametrize(
    "pending,running_bridge,paused,keeps_alive",
    [
        (1, None, (), True),
        (0, "discord", (), True),
        (0, "slack", (), True),
        (0, None, (False,), True),
        (0, None, (True, False), True),
        (0, None, (True,), False),
        (0, None, (), False),
    ],
    ids=[
        "pending-job",
        "discord",
        "slack",
        "automation",
        "mixed-automations",
        "paused",
        "none",
    ],
)
def test_startup_keeps_the_daemon_for_work_after_apps_close(
    registered, monkeypatch, tmp_path, pending, running_bridge, paused, keeps_alive
):
    """Exercise run()'s real apps-closed callback, without starting services."""
    from gaia.automations import store as automations

    # run() locks the GAIA home first; keep that off the worker's shared one.
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    from gaia.daemon.constants import BROKER_URL_ENV_VAR
    from gaia.messaging.discord import state as discord
    from gaia.messaging.slack import state as slack

    # Startup side effects are outside this test; retain DaemonIdle and the
    # actual closure passed from run() to LifetimeWatch. No sockets or threads.
    for target in (
        "gaia.logger.configure",
        "gaia.tls.use_os_trust_store",
        "gaia.login_path.apply_login_path",
        "gaia.daemon.migrate.run_migrations",
        "gaia.daemon.retired_agents.clean_up_retired_agents",
        "gaia.daemon.custody.store.CustodyStore",
        "gaia.daemon.lemonade.EmbeddedLemonadeOwner",
        "gaia.daemon.server.LemonadeSupervisor",
        "gaia.daemon.server.install_supervisor",
        "uvicorn.Server.run",
    ):
        monkeypatch.setattr(target, mock.Mock())
    monkeypatch.setenv(BROKER_URL_ENV_VAR, "test-before-startup")
    monkeypatch.setattr(lifetime, "serving_daemon", lambda _pid: None)
    monkeypatch.setattr(daemon_server, "find_free_port", lambda _host: 12345)
    monkeypatch.setattr(daemon_server, "_keychain_auth", mock.Mock())
    monkeypatch.setattr(daemon_server, "_build_registry", mock.Mock())
    monkeypatch.setattr(daemon_server, "_load_extra_specs", lambda: {})
    monkeypatch.setattr("gaia.daemon.sidecars.spec.builtin_specs", lambda: {})
    monkeypatch.setattr(
        daemon_server,
        "create_app",
        lambda **_kwargs: SimpleNamespace(state=SimpleNamespace()),
    )
    counts = {"pending": pending}
    clock = mock.Mock()
    clock.job_counts.side_effect = lambda: counts
    monkeypatch.setattr(daemon_server, "_build_clock", lambda _path: clock)
    clients = {"app_seen": True}
    client_tracker = mock.Mock()
    client_tracker.snapshot.side_effect = lambda: clients
    client_tracker.unused_seconds.return_value = lifetime.APPS_CLOSED_GRACE_SECONDS
    monkeypatch.setattr(
        "gaia.daemon.lemonade_clients.LemonadeClients",
        mock.Mock(return_value=client_tracker),
    )
    entries = [
        automations.Automation(id=str(i), name="test", kind="summary", paused=value)
        for i, value in enumerate(paused)
    ]
    monkeypatch.setattr(automations, "snapshot", lambda: entries)
    bridge = [running_bridge]
    monkeypatch.setattr(discord, "is_running", lambda: bridge[0] == "discord")
    monkeypatch.setattr(slack, "is_running", lambda: bridge[0] == "slack")
    watches = []
    watch_type = lifetime.LifetimeWatch

    def capture_watch(*args, **kwargs):
        watch = watch_type(*args, **kwargs)
        watches.append(watch)
        return watch

    monkeypatch.setattr(lifetime, "LifetimeWatch", capture_watch)
    daemon_server.run()
    assert singleton._held is None
    assert len(watches) == 1
    probe = watches[0]._apps_closed
    assert probe is not None
    reason = lifetime.exit_reason(apps_closed_seconds=probe())
    if keeps_alive:
        assert reason is None
    else:
        assert reason is not None and "last GAIA app closed" in reason

    # Work finishing must release the daemon, not latch it alive forever.
    counts["pending"] = 0
    bridge[0] = None
    for entry in entries:
        entry.paused = True
    assert "last GAIA app closed" in lifetime.exit_reason(apps_closed_seconds=probe())
    clients["app_seen"] = False
    assert probe() is None
