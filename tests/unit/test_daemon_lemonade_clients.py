# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""When GAIA's front ends close, GAIA's Lemonade gives its memory back.

Rule 1: the last app to close unloads the models, unless another GAIA client
is still using them. Rule 2: with nobody connected for the idle timeout, the
server is stopped. Both only ever reach GAIA's own server.
"""

import threading
import time
from unittest import mock

import pytest

from gaia.daemon import lifetime
from gaia.daemon.lemonade import (
    EmbeddedLemonadeOwner,
    LemonadeActivity,
    activity_from_health,
)
from gaia.daemon.lemonade_clients import ClientRejected, LemonadeClients
from gaia.llm.lemonade_embedded import EmbeddedLemonadeError, EmbeddedStatus


@pytest.fixture(autouse=True)
def _no_configured_server(monkeypatch):
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    monkeypatch.delenv("GAIA_LEMONADE_EMBEDDED", raising=False)


class _World:
    """Fake processes (pid -> start time), a fake clock and a fake owner."""

    def __init__(self):
        self.procs = {}
        self.now = 1000.0
        self.busy = False
        self.timeout = 15 * 60.0
        self.hidden_idle = 15 * 60.0
        # GAIA's server is up and serving nothing.
        self.activity = LemonadeActivity(busy=False, marker=("idle",))
        self.owner = mock.Mock()
        self.owner.unload_models.return_value = True
        self.owner.still_loading.return_value = False
        self.owner.awaited.return_value = False
        self.owner.stop.return_value = True
        # Sidecar agents the daemon runs, and each process's parent.
        self.agents = set()
        self.parents = {}
        self.stop_agents = mock.Mock(side_effect=self._stop_agents)

    def _stop_agents(self):
        for pid in list(self.agents):
            self.agents.discard(pid)
            for child in [c for c, p in self.parents.items() if p == pid]:
                self.procs.pop(child, None)
            self.procs.pop(pid, None)

    def ancestors(self, pid):
        chain = []
        while pid in self.parents:
            pid = self.parents[pid]
            chain.append(pid)
        return chain

    def sidecar(self, pid, child=None):
        """A sidecar agent; *child* is a one-file binary's worker process."""
        self.agents.add(self.spawn(pid))
        if child is not None:
            self.parents[self.spawn(child)] = pid
        return child or pid

    def spawn(self, pid, started=1.0):
        self.procs[pid] = started
        return pid

    def exit(self, pid):
        del self.procs[pid]

    def identity(self, pid):
        return (pid, self.procs[pid]) if pid in self.procs else None

    def clients(self):
        return LemonadeClients(
            self.owner,
            busy=lambda: self.busy,
            agent_pids=lambda: set(self.agents),
            stop_agents=self.stop_agents,
            ancestors=self.ancestors,
            activity=lambda: self.activity,
            timeout=lambda: self.timeout,
            hidden_idle=lambda: self.hidden_idle,
            identity=self.identity,
            clock=lambda: self.now,
        )


@pytest.fixture
def world():
    return _World()


class TestAppQuitUnloads:
    def test_closing_the_only_app_unloads_the_models(self, world):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)], "agent-ui")["client_id"]

        result = clients.release(app)

        assert result == {"clients": 0, "unloaded": True}
        world.owner.unload_models.assert_called_once()
        world.owner.stop.assert_not_called()

    def test_closing_the_app_while_a_model_loads_stops_the_server(self, world):
        world.owner.still_loading.return_value = True
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)], "agent-ui")["client_id"]

        clients.release(app)

        world.owner.stop.assert_called_once()
        assert world.owner.stop.call_args.kwargs["still_wanted"]() is True
        # An app opened meanwhile keeps the server.
        clients.register("app", [world.spawn(20)], "tui")
        assert world.owner.stop.call_args.kwargs["still_wanted"]() is False

    def test_a_load_a_headless_run_waits_for_is_left_alone(self, world):
        """``gaiacpp -p`` holds no lease, and /health lists no load."""
        world.owner.still_loading.return_value = True
        world.owner.awaited.return_value = True
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)], "agent-ui")["client_id"]
        clients.release(app)
        # A long load: the daemon would exit, and stop the server, at 30 s unused.
        for _ in range(24):
            world.now += 5
            clients.sweep()
            assert clients.unused_seconds(30) < 30
        world.owner.stop.assert_not_called()

        # Loaded: the run may think between two requests, so wait for quiet.
        world.owner.awaited.return_value = False
        world.activity = LemonadeActivity(
            busy=False, marker=("m", 1), models=(mock.Mock(kind="llm", busy=False),)
        )
        world.owner.unload_models.reset_mock()
        for _ in range(5):
            world.now += 5
            clients.sweep()
        world.owner.stop.assert_not_called()
        world.owner.unload_models.assert_not_called()

    def test_a_run_that_connects_as_the_server_stops_keeps_it(self, world):
        world.owner.still_loading.return_value = True
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)], "agent-ui")["client_id"]
        world.now += 60

        def connects_first(reason, still_wanted):
            world.owner.awaited.return_value = True
            assert still_wanted() is False
            return False

        world.owner.stop.side_effect = connects_first
        clients.release(app)
        world.owner.stop.assert_called_once()
        world.now += 5
        clients.sweep()  # still watched, and still counted as use
        world.owner.stop.assert_called_once()
        assert clients.unused_seconds(30) < 30

    @pytest.mark.parametrize("sweep", [True, False])
    @pytest.mark.parametrize(
        "cli",
        [
            "absent",
            "after_close",
            "stopping_agents",
            "last_health_check",
            "during_unload",
            "during_probe",
        ],
    )
    def test_a_wait_for_a_long_load_keeps_the_daemon_alive(
        self, world, tmp_path, monkeypatch, sweep, cli
    ):
        monkeypatch.setenv("GAIA_DAEMON_HOME", str(tmp_path))
        lifetime.paths.instance_path().touch()
        clients = world.clients()
        world.owner.still_loading.return_value = True
        world.owner.awaited.return_value = True
        app = clients.register("app", [world.spawn(10)])["client_id"]

        def brief_command():
            assert not clients._lock.locked()
            clients.register("cli", [world.spawn(11)], client_id="brief-cli")
            world.stop_agents.side_effect = None
            world.owner.still_loading.side_effect = None
            return True

        def last_health_check():
            brief_command()
            clients._activity = lambda: world.activity
            return world.activity

        def unload(still_wanted):
            if cli == "last_health_check" and world.owner.unload_models.call_count == 1:
                clients._activity = last_health_check
            if not still_wanted():
                return False
            if cli == "during_unload":
                brief_command()
            return True

        world.owner.unload_models.side_effect = unload
        if cli == "stopping_agents":
            world.stop_agents.side_effect = brief_command
        elif cli == "during_probe":
            world.owner.still_loading.side_effect = brief_command
        veto = cli in {"stopping_agents", "last_health_check"}
        assert clients.release(app)["unloaded"] is not veto
        if cli == "after_close":
            brief_command()
        if cli != "absent":
            assert clients.release("brief-cli")["unloaded"] is veto
        assert clients.snapshot()["app_seen"] is True
        limit = lifetime.APPS_CLOSED_GRACE_SECONDS
        idle = lifetime.DaemonIdle(
            clients_idle=lambda: clients.unused_seconds(limit),
            slots_idle=lambda: float("inf"),
            jobs_pending=lambda: False,
            limit=limit,
        )
        for _ in range(3):
            world.now += limit + 5
            if sweep:
                clients.sweep()
                assert clients.snapshot()["seconds_since_request"] == 0
            assert lifetime.exit_reason(apps_closed_seconds=idle()) is None
        world.owner.stop.assert_not_called()

        world.owner.awaited.return_value = False
        clients.sweep()
        clients.sweep()
        world.owner.stop.assert_called_once()
        assert world.owner.unload_models.call_count == (2 if veto else 1)
        world.now += limit
        assert "last GAIA app closed" in lifetime.exit_reason(
            apps_closed_seconds=idle()
        )

    def test_a_cli_keeps_an_unfinished_load_after_the_direct_waiter_leaves(self, world):
        clients = world.clients()
        world.owner.still_loading.return_value = True
        world.owner.awaited.return_value = True
        app = clients.register("app", [world.spawn(10)])["client_id"]
        clients.release(app)
        cli = clients.register("cli", [world.spawn(11)])["client_id"]
        world.owner.awaited.return_value = False
        clients.sweep()
        world.owner.stop.assert_not_called()
        clients.release(cli)
        clients.sweep()
        clients.sweep()
        world.owner.stop.assert_called_once()

    @pytest.mark.parametrize("arrival", ["traffic", "turn"])
    def test_a_direct_waiter_survives_a_deferred_unload(self, world, arrival):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]
        world.owner.still_loading.return_value = True
        world.owner.awaited.return_value = True

        def arrives():
            world.stop_agents.side_effect = None
            if arrival == "traffic":
                world.activity = LemonadeActivity(busy=False, marker=("served",))
            else:
                world.busy = True

        world.stop_agents.side_effect = arrives
        world.owner.unload_models.side_effect = lambda still_wanted: still_wanted()
        assert clients.release(app)["unloaded"] is False
        world.now += 35
        assert clients.unused_seconds(30) == 0
        world.owner.stop.assert_not_called()
        world.owner.awaited.return_value = False
        world.busy = False
        world.now += 61
        clients.sweep()
        clients.sweep()
        world.owner.stop.assert_called_once()

    @pytest.mark.parametrize("arrival", ["waiter", "turn", "app"])
    def test_a_late_arrival_vetoes_a_load_stop(self, world, arrival):
        clients = world.clients()
        world.owner.still_loading.return_value = True
        decisions = []

        def reopen_during_probe():
            assert not clients._lock.locked()
            clients.register("app", [world.spawn(11)])
            return False

        def stop(*, reason, still_wanted):
            if not decisions:
                if arrival == "waiter":
                    world.owner.awaited.return_value = True
                elif arrival == "turn":
                    world.busy = True
                else:
                    world.owner.awaited.side_effect = reopen_during_probe
            decisions.append(still_wanted())
            return decisions[-1]

        world.owner.stop.side_effect = stop
        app = clients.register("app", [world.spawn(10)])["client_id"]
        clients.release(app)
        assert decisions == [False]
        if arrival != "app":
            world.busy = False
            world.owner.awaited.return_value = False
        clients.sweep()
        clients.sweep()
        assert decisions == ([False] if arrival == "app" else [False, True])

    @pytest.mark.parametrize("loaded", [True, False])
    def test_a_stale_sweep_cannot_forget_a_new_close(self, world, loaded):
        clients = world.clients()
        world.owner.still_loading.return_value = True
        world.owner.awaited.return_value = True
        app = clients.register("app", [world.spawn(10)])["client_id"]
        clients.release(app)

        def close_again_during_probe():
            assert not clients._lock.locked()
            clients._activity = lambda: world.activity
            other = clients.register("app", [world.spawn(11)])["client_id"]
            clients.release(other)
            if loaded:
                return LemonadeActivity(
                    busy=False, marker=("old",), models=(mock.Mock(),)
                )
            return world.activity

        clients._activity = close_again_during_probe
        clients.sweep()
        world.owner.stop.assert_not_called()
        world.owner.awaited.return_value = False
        clients.sweep()
        clients.sweep()
        world.owner.stop.assert_called_once()

    def test_a_load_only_the_closing_app_waited_for_is_stopped(self, world):
        """The app signs off before its own request to the server drops."""
        world.owner.still_loading.return_value = True
        world.owner.awaited.return_value = True
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)], "agent-ui")["client_id"]
        clients.release(app)
        world.owner.stop.assert_not_called()

        world.owner.awaited.return_value = False
        world.now += 5
        clients.sweep()
        world.owner.stop.assert_called_once()
        clients.sweep()
        world.owner.stop.assert_called_once()

    def test_closing_the_app_never_touches_the_users_own_server(
        self, world, monkeypatch
    ):
        from gaia.daemon.lemonade import EmbeddedLemonadeOwner

        monkeypatch.setenv("LEMONADE_BASE_URL", "http://localhost:13305")
        factory = mock.Mock()
        world.owner = EmbeddedLemonadeOwner(factory=factory)
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)], "agent-ui")["client_id"]

        clients.release(app)
        clients.sweep()

        assert world.owner.still_loading() is False
        factory.assert_not_called()

    def test_two_apps_unload_only_when_the_second_closes(self, world):
        clients = world.clients()
        ui = clients.register("app", [world.spawn(10)], "agent-ui")["client_id"]
        tui = clients.register("app", [world.spawn(20)], "tui")["client_id"]

        assert clients.release(ui)["unloaded"] is False
        world.owner.unload_models.assert_not_called()

        assert clients.release(tui)["unloaded"] is True
        world.owner.unload_models.assert_called_once()

    def test_a_running_cli_command_keeps_the_models(self, world):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]
        clients.register("cli", [world.spawn(30)], "gaia chat")

        assert clients.release(app)["unloaded"] is False
        world.owner.unload_models.assert_not_called()

        # The command finishes; the app's unload was owed and now happens.
        world.exit(30)
        clients.sweep()
        world.owner.unload_models.assert_called_once()

    def test_a_cli_command_alone_never_unloads(self, world):
        """`gaia llm` twice in a row must not reload the model in between."""
        world.owner.still_loading.return_value = True
        clients = world.clients()
        cli = clients.register("cli", [world.spawn(30)])["client_id"]
        assert clients.release(cli)["unloaded"] is False
        world.exit(30)
        clients.sweep()
        world.owner.unload_models.assert_not_called()
        world.owner.still_loading.assert_not_called()
        world.owner.stop.assert_not_called()
        assert clients.snapshot()["app_seen"] is False

    def test_an_app_killed_without_releasing_still_unloads(self, world):
        """Electron on Windows terminates the backend: no exit hook runs."""
        clients = world.clients()
        clients.register("app", [world.spawn(10), world.spawn(11)], "agent-ui")

        world.exit(11)  # the Electron app is gone; the backend lingers
        clients.sweep()

        assert clients.snapshot()["clients"] == []
        world.owner.unload_models.assert_called_once()

    def test_a_recycled_pid_does_not_keep_a_dead_app_registered(self, world):
        clients = world.clients()
        clients.register("app", [world.spawn(10, started=1.0)])

        world.exit(10)
        world.spawn(10, started=99.0)  # another program, same pid
        clients.sweep()

        assert clients.snapshot()["clients"] == []
        world.owner.unload_models.assert_called_once()

    def test_an_open_agent_turn_keeps_the_models(self, world):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]
        world.busy = True

        assert clients.release(app)["unloaded"] is False
        world.busy = False
        clients.sweep()
        world.owner.unload_models.assert_called_once()

    def test_a_failed_unload_is_reported_not_swallowed(self, world):
        world.owner.unload_models.side_effect = EmbeddedLemonadeError("refused")
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]

        result = clients.release(app)
        assert result["unloaded"] is False
        assert result["unload_error"] == "refused"
        clients.sweep()
        clients.sweep()
        world.owner.unload_models.assert_called_once()

    def test_an_absent_server_is_not_retried_after_a_command(self, world):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]
        world.owner.unload_models.return_value = False
        world.stop_agents.side_effect = lambda: clients.register(
            "cli", [world.spawn(11)], client_id="brief-cli"
        )
        assert clients.release(app)["unloaded"] is False
        clients.release("brief-cli")
        clients.sweep()
        world.owner.unload_models.assert_called_once()

    def test_releasing_twice_is_a_key_error(self, world):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]
        clients.release(app)
        with pytest.raises(KeyError):
            clients.release(app)

    @pytest.mark.parametrize(
        "kind,pids", [("tablet", [1]), ("app", []), ("app", [404])]
    )
    def test_a_bad_registration_is_rejected(self, world, kind, pids):
        world.spawn(1)
        with pytest.raises(ClientRejected):
            world.clients().register(kind, pids)


class TestSidecarAgentsDoNotPinTheModels:
    """#8504: an idle sidecar kept 7.5 GB loaded after the app quit, for good."""

    def test_quitting_the_app_unloads_and_stops_the_idle_sidecar(self, world):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10), world.spawn(11)])
        # The frozen agent's worker process leases GAIA's server for its life.
        clients.register("cli", [world.sidecar(500, child=501)], "gaia-agent")

        assert clients.release(app["client_id"]) == {"clients": 0, "unloaded": True}
        world.stop_agents.assert_called_once()
        world.owner.unload_models.assert_called_once()

    def test_the_app_crashing_does_the_same(self, world):
        """Electron ended from Task Manager: no release, only its pid exits."""
        clients = world.clients()
        clients.register("app", [world.spawn(10), world.spawn(11)])
        clients.register("cli", [world.sidecar(500, child=501)], "gaia-agent")

        world.exit(11)
        clients.sweep()

        world.stop_agents.assert_called_once()
        world.owner.unload_models.assert_called_once()

    def test_the_app_lease_lapsing_does_the_same(self, world):
        """A hung backend that stops renewing still lets the models go."""
        clients = world.clients()
        clients.register("app", [world.spawn(10)])
        clients.register("cli", [world.sidecar(500, child=501)], "gaia-agent")

        for _ in range(30):
            world.now += 5
            clients.sweep()

        world.stop_agents.assert_called_once()
        world.owner.unload_models.assert_called_once()

    def test_agents_are_stopped_before_the_unload(self, world):
        order = []
        world.stop_agents.side_effect = lambda: order.append("agents")
        world.owner.unload_models.side_effect = lambda **_: order.append("unload")
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]
        world.sidecar(500)

        clients.release(app)
        assert order == ["agents", "unload"]

    def test_an_agents_lease_alone_lets_the_idle_timeout_fire(self, world):
        clients = world.clients()
        clients.register("cli", [world.sidecar(500, child=501)], "gaia-agent")

        world.now += world.timeout + 1
        clients.sweep()
        world.owner.stop.assert_called_once()

    def test_the_idle_timeout_stops_an_agent_a_command_started(self, world):
        """No app was ever open: the agent must not outlive the server."""
        clients = world.clients()
        cli = clients.register("cli", [world.spawn(20)], "gaia -p")["client_id"]
        world.sidecar(500)
        clients.release(cli)
        world.stop_agents.assert_not_called()

        order = []
        world.stop_agents.side_effect = lambda: order.append("agents")
        world.owner.stop.side_effect = lambda **_: order.append("server") or True
        world.now += world.timeout + 1
        clients.sweep()

        assert order == ["agents", "server"]

    def test_the_idle_timeout_leaves_an_agent_with_an_open_turn(self, world):
        clients = world.clients()
        world.sidecar(500)
        world.busy = True
        world.now += world.timeout + 1
        clients.sweep()

        world.stop_agents.assert_not_called()
        world.owner.stop.assert_not_called()

    def test_the_idle_timeout_stops_no_agent_before_it_is_due(self, world):
        clients = world.clients()
        world.sidecar(500)
        world.now += world.timeout - 1
        clients.sweep()

        world.stop_agents.assert_not_called()

    def test_an_agent_that_will_not_stop_still_lets_the_server_stop(self, world):
        from gaia.daemon.sidecars.errors import StopFailedError

        clients = world.clients()
        world.sidecar(500)
        world.stop_agents.side_effect = StopFailedError("pid 500 survived")
        world.now += world.timeout + 1
        clients.sweep()

        world.owner.stop.assert_called_once()

    def test_an_agents_lease_does_not_count_as_connected(self, world):
        clients = world.clients()
        result = clients.register("cli", [world.sidecar(500)], "gaia-agent")

        assert result["clients"] == 0
        assert clients.snapshot()["clients"][0]["agent"] is True
        assert clients.snapshot()["idle_seconds"] == 0

    def test_another_app_still_open_keeps_models_and_agents(self, world):
        clients = world.clients()
        ui = clients.register("app", [world.spawn(10)], "agent-ui")["client_id"]
        clients.register("app", [world.spawn(20)], "tui")
        clients.register("cli", [world.sidecar(500)], "gaia-agent")

        assert clients.release(ui)["unloaded"] is False
        world.stop_agents.assert_not_called()
        world.owner.unload_models.assert_not_called()

    def test_a_running_cli_command_keeps_models_and_agents(self, world):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]
        clients.register("cli", [world.spawn(30)], "gaia api")
        world.sidecar(500)

        clients.release(app)
        world.stop_agents.assert_not_called()

        world.exit(30)
        clients.sweep()
        world.stop_agents.assert_called_once()
        world.owner.unload_models.assert_called_once()

    def test_an_open_turn_defers_both_until_it_ends(self, world):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]
        world.sidecar(500)
        world.busy = True

        clients.release(app)
        clients.sweep()
        world.stop_agents.assert_not_called()
        world.owner.unload_models.assert_not_called()

        world.busy = False
        clients.sweep()
        world.stop_agents.assert_called_once()
        world.owner.unload_models.assert_called_once()

    def test_a_turn_opening_mid_decision_keeps_the_agent(self, world):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]
        world.sidecar(500)
        # Quiet when the unload is decided, a turn open by the time agents stop.
        answers = iter([False])
        clients._busy = lambda: next(answers, True)

        clients.release(app)
        world.stop_agents.assert_not_called()

    def test_a_client_arriving_mid_decision_keeps_the_agent(self, world):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]
        world.sidecar(500)
        real_observe = clients._observe

        def _observe():
            clients.register("app", [world.spawn(20)], "late")
            return real_observe()

        clients._observe = _observe
        clients.release(app)
        world.stop_agents.assert_not_called()
        still_wanted = world.owner.unload_models.call_args.kwargs["still_wanted"]
        assert still_wanted() is False

    def test_a_process_the_agent_did_not_start_is_a_client(self, world):
        """Only the agent's own process tree is discounted."""
        clients = world.clients()
        world.sidecar(500)
        assert clients.register("cli", [world.spawn(30)], "gaia llm")["clients"] == 1

        world.now += world.timeout + 1
        clients.sweep()
        world.owner.stop.assert_not_called()

    def test_a_lease_naming_an_agent_and_another_process_is_a_client(self, world):
        clients = world.clients()
        agent = world.sidecar(500)
        assert clients.register("app", [agent, world.spawn(10)])["clients"] == 1

    def test_an_orphaned_worker_is_a_client(self, world):
        """No parent reported (it exited, or a recycled pid is younger)."""
        clients = world.clients()
        world.sidecar(500)
        assert clients.register("cli", [world.spawn(600)])["clients"] == 1

    def test_an_agent_registering_calls_off_no_pending_decision(self, world):
        clients = world.clients()
        generation = clients._generation
        clients.register("cli", [world.sidecar(500)], "gaia-agent")
        assert clients._generation == generation

    def test_a_cli_command_leaving_does_not_stop_agents(self, world):
        """Rule 1 is for apps; `gaia llm` back to back keeps its sidecar."""
        clients = world.clients()
        cli = clients.register("cli", [world.spawn(30)])["client_id"]
        world.sidecar(500)
        clients.release(cli)
        world.stop_agents.assert_not_called()

    def test_an_agent_registered_as_an_app_does_not_unload_on_exit(self, world):
        clients = world.clients()
        lease = clients.register("app", [world.sidecar(500)])["client_id"]
        clients.release(lease)
        world.stop_agents.assert_not_called()
        world.owner.unload_models.assert_not_called()

    def test_an_agent_that_will_not_stop_is_logged_and_models_still_unload(
        self, world, caplog
    ):
        from gaia.daemon.sidecars.errors import StopFailedError

        world.stop_agents.side_effect = StopFailedError("pid 500 survived")
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]

        assert clients.release(app)["unloaded"] is True
        assert "pid 500 survived" in caplog.text

    def test_no_process_tree_is_walked_when_no_agent_runs(self, world):
        world.ancestors = mock.Mock(side_effect=AssertionError("walked"))
        clients = world.clients()
        assert clients.register("cli", [world.spawn(30)])["clients"] == 1


class TestAppSeen:
    """The daemon exits after the last app only if an app ever used it."""

    def test_no_app_yet(self, world):
        clients = world.clients()
        clients.register("cli", [world.spawn(30)], "gaia llm")
        assert clients.snapshot()["app_seen"] is False

    def test_an_app_is_remembered_after_it_exits(self, world):
        clients = world.clients()
        clients.register("app", [world.spawn(10), world.spawn(11)], "agent-ui")
        world.exit(11)
        clients.sweep()
        snap = clients.snapshot()
        assert snap["clients"] == [] and snap["app_seen"] is True
        assert snap["idle_seconds"] == 0.0

    def test_an_app_lease_from_inside_a_sidecar_is_not_an_app(self, world):
        clients = world.clients()
        clients.register("app", [world.sidecar(500, child=501)], "gaia-agent")
        assert clients.snapshot()["app_seen"] is False


class TestUnusedSeconds:
    """The daemon's exit clock also counts a program that never leased."""

    def _closed_app(self, world):
        clients = world.clients()
        clients.register("app", [world.spawn(10)], "agent-ui")
        world.exit(10)
        clients.sweep()
        return clients

    def test_a_request_in_flight_is_use(self, world):
        clients = self._closed_app(world)
        world.activity = LemonadeActivity(busy=True, marker=("idle",))
        for _ in range(12):
            world.now += 5
            clients.sweep()
        assert clients.snapshot()["idle_seconds"] == 60
        assert clients.unused_seconds(30) == 0

        world.activity = LemonadeActivity(busy=False, marker=("idle",))
        clients.sweep()
        world.now += 40
        clients.sweep()
        assert clients.unused_seconds(30) == 40

    def test_a_request_between_two_looks_is_use(self, world):
        clients = self._closed_app(world)
        world.now += 25
        world.activity = LemonadeActivity(busy=False, marker=("served",))
        clients.sweep()
        world.now += 10
        assert clients.unused_seconds(30) == 10

    @pytest.mark.parametrize("busy", [True, False])
    def test_a_request_since_the_last_sweep_is_use(self, world, busy):
        """The exit check and the sweep run on separate clocks."""
        clients = self._closed_app(world)
        world.now += 25
        clients.sweep()
        world.now += 5
        world.activity = LemonadeActivity(busy=busy, marker=("served",))
        assert clients.unused_seconds(30) == 0

    def test_the_server_is_read_only_once_the_limit_is_near(self, world):
        clients = self._closed_app(world)
        world.now += 5
        world.activity = LemonadeActivity(busy=True, marker=("idle",))
        assert clients.unused_seconds(30) == 5
        assert clients.unused_seconds(None) == 5

    def test_a_quiet_server_counts_from_the_last_client(self, world):
        clients = self._closed_app(world)
        world.now += 35
        clients.sweep()
        assert clients.unused_seconds(30) == 35

    def test_a_connected_client_is_use(self, world):
        clients = world.clients()
        clients.register("cli", [world.spawn(30)], "gaia llm")
        assert clients.unused_seconds(30) is None


class TestAncestorPids:
    """Real processes: a one-file sidecar's worker is the child of its pid."""

    def test_a_child_names_this_process_among_its_ancestors(self):
        import os
        import subprocess
        import sys

        from gaia.daemon.lemonade_clients import ancestor_pids

        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdin=subprocess.DEVNULL,
        )
        try:
            assert os.getpid() in ancestor_pids(child.pid)
        finally:
            child.kill()
            child.wait(timeout=10)

    @staticmethod
    def _chain(failure):
        """A process whose parent is 2, whose parent read raises *failure*."""
        grandparent = mock.Mock(pid=2)
        grandparent.parent.side_effect = failure
        child = mock.Mock(pid=3)
        child.parent.return_value = grandparent
        return child

    def test_a_denied_walk_keeps_the_parents_found_and_says_so(self, caplog):
        import psutil

        from gaia.daemon.lemonade_clients import ancestor_pids

        child = self._chain(psutil.AccessDenied(2))
        with mock.patch("psutil.Process", return_value=child):
            assert ancestor_pids(3) == [2]
        assert "could not read the parents of pid 3" in caplog.text

    def test_a_process_gone_mid_walk_is_not_an_error(self, caplog):
        import psutil

        from gaia.daemon.lemonade_clients import ancestor_pids

        child = self._chain(psutil.NoSuchProcess(2))
        with mock.patch("psutil.Process", return_value=child):
            assert ancestor_pids(3) == [2]
        assert "could not read" not in caplog.text

    def test_a_process_already_gone_has_no_ancestors(self):
        import psutil

        from gaia.daemon.lemonade_clients import ancestor_pids

        with mock.patch("psutil.Process", side_effect=psutil.NoSuchProcess(9)):
            assert ancestor_pids(9) == []


class TestHiddenAppsGiveTheModelsBack:
    """A GAIA left in the tray held 4 GB of models for as long as it ran."""

    LIMIT = 15 * 60.0

    def _app(self, world, clients, pid=10, hidden=None):
        return clients.register("app", [world.spawn(pid)], hidden=hidden)["client_id"]

    def _hide(self, world, clients, client_id, hidden=True):
        clients.register("app", [10], client_id=client_id, hidden=hidden)

    def test_a_showing_app_keeps_its_models_however_long_it_sits(self, world):
        clients = world.clients()
        self._app(world, clients)
        for _ in range(100):
            world.now += 600
            clients.sweep()
        world.owner.unload_models.assert_not_called()

    def test_models_unload_once_hidden_and_unused_for_the_limit(self, world):
        clients = world.clients()
        app = self._app(world, clients)
        clients.sweep()
        self._hide(world, clients, app)
        world.now += self.LIMIT - 10
        clients.sweep()
        world.owner.unload_models.assert_not_called()

        world.now += 20
        clients.sweep()
        world.owner.unload_models.assert_called_once()
        # The app is still open: its server and agents stay.
        world.owner.stop.assert_not_called()
        world.stop_agents.assert_not_called()

    def test_the_clock_starts_when_the_window_is_hidden(self, world):
        """Idle for an hour while showing, then minimised for a moment: kept."""
        clients = world.clients()
        app = self._app(world, clients)
        clients.sweep()
        world.now += 4 * self.LIMIT
        clients.sweep()
        self._hide(world, clients, app)
        world.now += 60
        clients.sweep()
        world.owner.unload_models.assert_not_called()

    def test_showing_the_window_again_calls_it_off(self, world):
        clients = world.clients()
        app = self._app(world, clients, hidden=True)
        clients.sweep()
        world.now += self.LIMIT - 10
        self._hide(world, clients, app, hidden=False)
        world.now += 20
        clients.sweep()
        world.owner.unload_models.assert_not_called()

        # Hidden again: a full quiet spell is needed from here.
        self._hide(world, clients, app)
        world.now += self.LIMIT - 10
        clients.sweep()
        world.owner.unload_models.assert_not_called()
        world.now += 20
        clients.sweep()
        world.owner.unload_models.assert_called_once()

    def test_an_app_that_starts_hidden_counts_from_its_start(self, world):
        clients = world.clients()
        self._app(world, clients, hidden=True)
        clients.sweep()
        world.now += self.LIMIT + 10
        clients.sweep()
        world.owner.unload_models.assert_called_once()

    def test_a_renewal_that_does_not_say_leaves_the_window_as_it_was(self, world):
        """An older backend renews without the field; it must not un-hide."""
        clients = world.clients()
        app = self._app(world, clients, hidden=True)
        clients.sweep()
        world.now += self.LIMIT / 2
        clients.register("app", [10], client_id=app)
        world.now += self.LIMIT / 2 + 10
        clients.sweep()
        world.owner.unload_models.assert_called_once()

    def test_an_app_that_never_says_counts_as_showing(self, world):
        """The terminal app and older builds send no window state."""
        clients = world.clients()
        self._app(world, clients)
        world.now += 10 * self.LIMIT
        clients.sweep()
        world.owner.unload_models.assert_not_called()

    def test_a_second_app_still_showing_keeps_the_models(self, world):
        clients = world.clients()
        self._app(world, clients, pid=10, hidden=True)
        self._app(world, clients, pid=11)
        world.now += 10 * self.LIMIT
        clients.sweep()
        world.owner.unload_models.assert_not_called()

    def test_a_running_command_keeps_the_models(self, world):
        clients = world.clients()
        self._app(world, clients, hidden=True)
        clients.register("cli", [world.spawn(20)])
        world.now += 10 * self.LIMIT
        clients.sweep()
        world.owner.unload_models.assert_not_called()

    def test_a_command_cannot_be_hidden(self, world):
        clients = world.clients()
        clients.register("cli", [world.spawn(20)], hidden=True)
        world.now += 10 * self.LIMIT
        clients.sweep()
        world.owner.unload_models.assert_not_called()

    def test_a_sidecar_agent_does_not_keep_the_models(self, world):
        clients = world.clients()
        self._app(world, clients, hidden=True)
        clients.register("cli", [world.sidecar(30)])
        clients.sweep()
        world.now += self.LIMIT + 10
        clients.sweep()
        world.owner.unload_models.assert_called_once()

    def test_it_unloads_once_not_on_every_sweep(self, world):
        clients = world.clients()
        self._app(world, clients, hidden=True)
        for _ in range(10):
            world.now += self.LIMIT
            clients.sweep()
        assert world.owner.unload_models.call_count == 1

    def test_the_unload_itself_is_not_taken_for_a_request(self, world):
        """Unloading changes what the server reports; that must not re-arm it."""
        clients = world.clients()
        self._app(world, clients, hidden=True)

        def unload(still_wanted):
            wanted = still_wanted()
            world.activity = LemonadeActivity(busy=False, marker=("nothing loaded",))
            return wanted

        world.owner.unload_models.side_effect = unload
        for _ in range(10):
            world.now += self.LIMIT + 10
            clients.sweep()
        assert world.owner.unload_models.call_count == 1

    def test_a_request_restarts_the_clock(self, world):
        """A scheduled run or a phone over mobile access uses a hidden app."""
        clients = world.clients()
        self._app(world, clients, hidden=True)
        clients.sweep()
        world.now += self.LIMIT - 10
        world.activity = LemonadeActivity(busy=False, marker=("used",))
        clients.sweep()
        world.now += 20
        clients.sweep()
        world.owner.unload_models.assert_not_called()

        world.now += self.LIMIT
        clients.sweep()
        world.owner.unload_models.assert_called_once()

    def test_models_used_again_are_unloaded_again_after_another_quiet_spell(
        self, world
    ):
        clients = world.clients()
        self._app(world, clients, hidden=True)
        clients.sweep()
        world.now += self.LIMIT + 10
        clients.sweep()
        world.activity = LemonadeActivity(busy=False, marker=("reloaded",))
        clients.sweep()
        world.now += self.LIMIT + 10
        clients.sweep()
        assert world.owner.unload_models.call_count == 2

    def test_a_request_in_flight_keeps_the_models(self, world):
        clients = world.clients()
        self._app(world, clients, hidden=True)
        world.activity = LemonadeActivity(busy=True, marker=("idle",))
        world.now += 10 * self.LIMIT
        clients.sweep()
        world.owner.unload_models.assert_not_called()

    def test_an_open_agent_turn_keeps_the_models(self, world):
        clients = world.clients()
        self._app(world, clients, hidden=True)
        world.busy = True
        world.now += 10 * self.LIMIT
        clients.sweep()
        world.owner.unload_models.assert_not_called()

    def test_a_request_landing_mid_decision_wins(self, world):
        clients = world.clients()
        self._app(world, clients, hidden=True)
        clients.sweep()
        world.now += self.LIMIT + 10

        def unload(still_wanted):
            world.activity = LemonadeActivity(busy=False, marker=("just used",))
            return still_wanted()

        world.owner.unload_models.side_effect = unload
        clients.sweep()
        assert world.owner.unload_models.call_count == 1
        world.now += 30
        clients.sweep()
        assert world.owner.unload_models.call_count == 1, "clock did not restart"

    def test_a_window_shown_mid_decision_wins(self, world):
        clients = world.clients()
        app = self._app(world, clients, hidden=True)
        clients.sweep()
        world.now += self.LIMIT + 10
        decided = []

        def unload(still_wanted):
            self._hide(world, clients, app, hidden=False)
            decided.append(still_wanted())
            return decided[-1]

        world.owner.unload_models.side_effect = unload
        clients.sweep()
        assert decided == [False]

    def test_zero_turns_it_off(self, world):
        world.hidden_idle = None
        clients = world.clients()
        self._app(world, clients, hidden=True)
        world.now += 100 * self.LIMIT
        clients.sweep()
        world.owner.unload_models.assert_not_called()

    def test_a_refused_unload_is_logged_and_tried_again(self, world, caplog):
        from gaia.llm.lemonade_embedded import EmbeddedLemonadeError

        clients = world.clients()
        self._app(world, clients, hidden=True)
        clients.sweep()
        world.owner.unload_models.side_effect = EmbeddedLemonadeError("refused")
        world.now += self.LIMIT + 10
        with caplog.at_level("ERROR"):
            clients.sweep()
        assert "could not unload idle models: refused" in caplog.text
        world.owner.unload_models.side_effect = None
        clients.sweep()
        assert world.owner.unload_models.call_count == 2

    def test_closing_a_hidden_app_still_unloads_at_once(self, world):
        """Rule 1 is untouched: quitting from the tray frees the models now."""
        clients = world.clients()
        app = self._app(world, clients, hidden=True)
        clients.release(app)
        world.owner.unload_models.assert_called_once()

    def test_the_default_is_fifteen_minutes_and_zero_is_off(
        self, tmp_path, monkeypatch
    ):
        from gaia.daemon.lemonade_clients import hidden_idle_unload_seconds

        config = tmp_path / "config.json"
        monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", config)
        assert hidden_idle_unload_seconds() == 15 * 60.0
        config.write_text('{"hidden_idle_unload_minutes": 0}')
        assert hidden_idle_unload_seconds() is None

    def test_the_client_list_says_which_apps_are_hidden(self, world):
        clients = world.clients()
        self._app(world, clients, pid=10, hidden=True)
        self._app(world, clients, pid=11)
        assert [c["hidden"] for c in clients.snapshot()["clients"]] == [True, False]


class TestIdleTimeout:
    def test_fires_once_the_timeout_passes_with_nobody_connected(self, world):
        clients = world.clients()
        world.now += world.timeout - 1
        clients.sweep()
        world.owner.stop.assert_not_called()

        world.now += 2
        clients.sweep()
        world.owner.stop.assert_called_once()
        assert "15 minutes" in world.owner.stop.call_args.kwargs["reason"]

        world.now += 10
        clients.sweep()
        assert world.owner.stop.call_count == 1, "idle stop repeated every sweep"

    def test_the_clock_starts_when_the_last_client_leaves(self, world):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]
        world.now += 10 * world.timeout
        clients.sweep()
        world.owner.stop.assert_not_called()

        clients.release(app)
        world.now += world.timeout - 1
        clients.sweep()
        world.owner.stop.assert_not_called()
        world.now += 2
        clients.sweep()
        world.owner.stop.assert_called_once()

    def test_an_open_agent_turn_holds_off_the_timeout(self, world):
        clients = world.clients()
        world.busy = True
        world.now += 10 * world.timeout
        clients.sweep()
        world.owner.stop.assert_not_called()

    def test_zero_turns_it_off(self, world):
        world.timeout = None
        clients = world.clients()
        world.now += 1e9
        clients.sweep()
        world.owner.stop.assert_not_called()

    def test_a_broken_config_stops_nothing_and_says_why(self, world, caplog):
        from gaia.config import GaiaConfigError

        clients = world.clients()
        clients._timeout = mock.Mock(side_effect=GaiaConfigError("bad json"))
        world.now += 1e9
        clients.sweep()
        world.owner.stop.assert_not_called()
        assert clients.snapshot()["idle_timeout_error"] == "bad json"
        assert "bad json" in caplog.text

    def test_the_default_is_fifteen_minutes(self, monkeypatch, tmp_path):
        from gaia.daemon.lemonade_clients import idle_timeout_seconds

        monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "none.json")
        assert idle_timeout_seconds() == 15 * 60.0


def _gaia_server():
    """A running embedded server stand-in."""
    embedded = mock.Mock()
    embedded.status.return_value = EmbeddedStatus(
        installed=True, running=True, version="1", port=1, pid=7
    )
    embedded.stop.return_value = True
    embedded.unload_models.return_value = True
    embedded.recorded_health.return_value = (True, {"all_models_loaded": []})
    return embedded


class TestOnlyGaiasServer:
    """Both rules act through the owner, so the user's Lemonade is unreachable."""

    def test_idle_timeout_stops_gaias_server(self, world):
        embedded = _gaia_server()
        owner = EmbeddedLemonadeOwner(factory=lambda: embedded, owner_pid=1)
        clients = LemonadeClients(
            owner,
            timeout=lambda: 60.0,
            identity=world.identity,
            clock=lambda: world.now,
        )
        world.now += 61
        clients.sweep()
        embedded.stop.assert_called_once_with(still_wanted=mock.ANY)

    def test_nothing_happens_to_a_configured_server(self, world, monkeypatch):
        monkeypatch.setenv("LEMONADE_BASE_URL", "http://localhost:13305")
        factory = mock.Mock()
        owner = EmbeddedLemonadeOwner(factory=factory, owner_pid=1)
        clients = LemonadeClients(
            owner,
            timeout=lambda: 60.0,
            identity=world.identity,
            clock=lambda: world.now,
        )
        app = clients.register("app", [world.spawn(10)])["client_id"]
        clients.release(app)
        world.now += 61
        clients.sweep()
        factory.assert_not_called()


class TestNoStopUnderANewClient:
    """A client that arrives while the daemon is deciding keeps its server."""

    def _owner(self, embedded):
        return EmbeddedLemonadeOwner(factory=lambda: embedded, owner_pid=1)

    def test_idle_stop_is_called_off_for_a_client_that_just_arrived(self, world):
        embedded = _gaia_server()
        clients = LemonadeClients(
            self._owner(embedded),
            identity=world.identity,
            clock=lambda: world.now,
        )

        def _timeout():
            # Lands after the sweep decided the server is idle.
            clients.register("app", [world.spawn(10)], "late")
            return 60.0

        clients._timeout = _timeout
        world.now += 61
        clients.sweep()

        embedded.stop.assert_not_called()

    def test_unload_is_called_off_for_a_client_that_just_arrived(
        self, world, monkeypatch
    ):
        embedded = _gaia_server()
        owner = self._owner(embedded)
        clients = LemonadeClients(
            owner, identity=world.identity, clock=lambda: world.now
        )
        app = clients.register("app", [world.spawn(10)])["client_id"]

        def _configured():
            # Lands after release decided to unload.
            clients.register("app", [world.spawn(20)], "late")
            return None

        monkeypatch.setattr(owner, "configured_url", _configured)
        assert clients.release(app)["unloaded"] is False
        embedded.unload_models.assert_not_called()

    def test_repeating_a_registration_adds_nothing(self, world):
        clients = world.clients()
        first = clients.register("app", [world.spawn(10)])
        again = clients.register("app", [10], client_id=first["client_id"])

        assert again == {
            "client_id": first["client_id"],
            "clients": 1,
            "added": False,
        }

    def test_a_restarted_daemon_learns_the_client_from_its_renewal(self, world):
        """The old daemon's id is accepted, so the release still finds it."""
        clients = world.clients()
        result = clients.register("app", [world.spawn(10)], client_id="abcdefgh1234")
        assert result["added"] is True
        assert clients.release("abcdefgh1234")["unloaded"] is True

    def test_a_malformed_client_id_is_rejected(self, world):
        with pytest.raises(ClientRejected):
            world.clients().register("app", [world.spawn(10)], client_id="../x")


def _wait_until(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


class TestEarlyRelease:
    """#8544: a quitting app is answered before the agents are stopped."""

    def _slow_stop(self, world):
        stopping, go_on = threading.Event(), threading.Event()

        def _stop():
            stopping.set()
            assert go_on.wait(5)

        world.stop_agents.side_effect = _stop
        return stopping, go_on

    def test_an_unload_cannot_erase_another_app_close(self, world):
        clients = world.clients()
        first = clients.register("app", [world.spawn(10)])["client_id"]

        def unload(still_wanted):
            assert still_wanted()
            world.owner.unload_models.side_effect = None
            other = clients.register("app", [world.spawn(11)])["client_id"]
            clients.release(other, wait=False)
            return True

        world.owner.unload_models.side_effect = unload
        assert clients.release(first)["unloaded"] is True
        clients.sweep()
        assert world.owner.unload_models.call_count == 2

    def test_the_release_is_answered_before_a_slow_agent_stop(self, world):
        clients = world.clients()
        world.sidecar(50)
        app = clients.register("app", [world.spawn(10)])["client_id"]
        stopping, go_on = self._slow_stop(world)

        started = time.monotonic()
        result = clients.release(app, wait=False)
        assert time.monotonic() - started < 1.0
        assert result == {"clients": 0, "unloaded": False, "unloading": True}
        assert stopping.wait(5)
        world.owner.unload_models.assert_not_called()  # agents stop first
        go_on.set()
        _wait_until(lambda: world.owner.unload_models.called)

    def test_a_sweep_during_the_late_unload_does_not_unload_twice(self, world):
        clients = world.clients()
        world.sidecar(50)
        app = clients.register("app", [world.spawn(10)])["client_id"]
        stopping, go_on = self._slow_stop(world)
        clients.release(app, wait=False)
        assert stopping.wait(5)
        sweeper = threading.Thread(target=clients.sweep)
        sweeper.start()
        go_on.set()
        sweeper.join(timeout=5)
        _wait_until(lambda: world.owner.unload_models.called)
        time.sleep(0.1)
        assert world.owner.unload_models.call_count == 1
        assert world.stop_agents.call_count == 1

    def test_a_failed_late_unload_is_logged_not_raised(self, world, caplog):
        clients = world.clients()
        app = clients.register("app", [world.spawn(10)])["client_id"]
        world.owner.unload_models.side_effect = RuntimeError("boom")
        clients.release(app, wait=False)
        _wait_until(lambda: "freeing memory after a release failed" in caplog.text)


class TestRoutes:
    def _client(self, world, owner=None):
        from fastapi.testclient import TestClient

        from gaia.daemon.app import create_app

        owner = owner or world.owner
        clients = LemonadeClients(
            owner,
            activity=lambda: world.activity,
            identity=world.identity,
            clock=lambda: world.now,
        )
        app = create_app(
            token="tok",
            port=1,
            pid=1,
            started_at=time.time(),
            lemonade_owner=owner,
            lemonade_clients=clients,
        )
        return TestClient(app)

    def test_register_then_release_unloads(self, world):
        http = self._client(world)
        auth = {"Authorization": "Bearer tok"}
        r = http.post(
            "/daemon/v1/lemonade/clients",
            json={"kind": "app", "pids": [world.spawn(10)], "name": "tui"},
            headers=auth,
        )
        assert r.status_code == 200
        # A client wants the server: bring it back if idle stopped it.
        world.owner.ensure_in_background.assert_called_once_with()

        listed = http.get("/daemon/v1/lemonade/clients", headers=auth).json()
        assert [c["name"] for c in listed["clients"]] == ["tui"]

        r = http.delete(
            f"/daemon/v1/lemonade/clients/{r.json()['client_id']}", headers=auth
        )
        assert r.status_code == 200
        # Answered before the unload, which follows on its own.
        assert r.json() == {"clients": 0, "unloaded": False, "unloading": True}
        _wait_until(lambda: world.owner.unload_models.called)

    def test_an_app_reports_its_window_hidden_through_the_route(self, world):
        http = self._client(world)
        auth = {"Authorization": "Bearer tok"}
        body = {"kind": "app", "pids": [world.spawn(10)], "name": "agent-ui"}
        first = http.post("/daemon/v1/lemonade/clients", json=body, headers=auth)
        listed = http.get("/daemon/v1/lemonade/clients", headers=auth).json()
        assert listed["clients"][0]["hidden"] is False

        r = http.post(
            "/daemon/v1/lemonade/clients",
            json={**body, "client_id": first.json()["client_id"], "hidden": True},
            headers=auth,
        )
        assert r.status_code == 200
        listed = http.get("/daemon/v1/lemonade/clients", headers=auth).json()
        assert listed["clients"][0]["hidden"] is True

    def test_a_field_this_daemon_does_not_know_is_ignored_not_refused(self, world):
        """A newer app sends fields an older daemon lacks, as this one sends
        ``hidden`` to daemons that predate it. A 422 there would drop the app's
        lease, and the daemon would unload the models under an open window."""
        http = self._client(world)
        r = http.post(
            "/daemon/v1/lemonade/clients",
            json={"kind": "app", "pids": [world.spawn(10)], "from_the_future": 1},
            headers={"Authorization": "Bearer tok"},
        )
        assert r.status_code == 200

    def test_a_renewal_does_not_restart_anything(self, world):
        http = self._client(world)
        auth = {"Authorization": "Bearer tok"}
        body = {"kind": "app", "pids": [world.spawn(10)]}
        first = http.post("/daemon/v1/lemonade/clients", json=body, headers=auth)
        http.post(
            "/daemon/v1/lemonade/clients",
            json={**body, "client_id": first.json()["client_id"]},
            headers=auth,
        )
        world.owner.ensure_in_background.assert_called_once_with()

    def test_a_dead_pid_is_a_400_naming_it(self, world):
        r = self._client(world).post(
            "/daemon/v1/lemonade/clients",
            json={"kind": "app", "pids": [404]},
            headers={"Authorization": "Bearer tok"},
        )
        assert r.status_code == 400
        assert "404" in r.json()["detail"]

    def test_an_unknown_client_is_a_404(self, world):
        r = self._client(world).delete(
            "/daemon/v1/lemonade/clients/nope",
            headers={"Authorization": "Bearer tok"},
        )
        assert r.status_code == 404

    def test_requires_the_daemon_token(self, world):
        r = self._client(world).post(
            "/daemon/v1/lemonade/clients", json={"kind": "app", "pids": [1]}
        )
        assert r.status_code == 401


class _BusyLemonade:
    """GAIA's embedded server as its ``/health`` describes it.

    ``request()`` is one request served start to finish between two looks;
    ``generating`` is one still streaming.
    """

    def __init__(self):
        self.generating = False
        self.last_use = 1000
        self.answering = True
        self.stopped = 0
        self.unloaded = 0
        # Runs once the owner holds its lock, just before it would stop.
        self.on_status = None

    def request(self):
        self.last_use += 1

    def recorded_health(self):
        if not self.answering:
            return True, None
        return True, {
            "model_loaded": "Gemma-4-E4B-it-GGUF",
            "all_models_loaded": [
                {
                    "model_name": "Gemma-4-E4B-it-GGUF",
                    "last_use": self.last_use,
                    "is_busy": self.generating,
                    "is_streaming": self.generating,
                }
            ],
        }

    def status(self):
        if self.on_status:
            self.on_status()
        return EmbeddedStatus(installed=True, running=True, version="1", port=1, pid=7)

    def stop(self, *, still_wanted):
        if not still_wanted():
            return False
        self.stopped += 1
        return True

    def unload_models(self):
        self.unloaded += 1
        return True

    def still_loading(self):
        return False


@pytest.fixture
def lemonade():
    return _BusyLemonade()


def _watching(world, lemonade, timeout=15 * 60.0):
    owner = EmbeddedLemonadeOwner(factory=lambda: lemonade, owner_pid=1)
    return LemonadeClients(
        owner,
        timeout=lambda: timeout,
        identity=world.identity,
        clock=lambda: world.now,
    )


def _sweep_for(world, clients, seconds, each=None, step=5.0):
    """Sweep every *step* seconds for *seconds*, calling *each* between looks."""
    end = world.now + seconds
    while world.now < end:
        world.now += step
        if each:
            each()
        clients.sweep()


class TestNeverStopsAServerInUse:
    """No GAIA client is registered in any of these: the only evidence of use
    is the server's own traffic, as for a process under another GAIA_HOME."""

    def test_a_generation_in_progress_is_never_stopped(self, world, lemonade):
        clients = _watching(world, lemonade)
        lemonade.generating = True
        _sweep_for(world, clients, 3 * 15 * 60.0)
        assert lemonade.stopped == 0

    def test_an_unregistered_process_streaming_turns_keeps_it(self, world, lemonade):
        """A turn is many short requests; a look rarely lands inside one."""
        clients = _watching(world, lemonade)
        _sweep_for(world, clients, 3 * 15 * 60.0, each=lemonade.request)
        assert lemonade.stopped == 0

    def test_requests_spaced_under_the_timeout_keep_it(self, world, lemonade):
        clients = _watching(world, lemonade)
        for _ in range(4):
            _sweep_for(world, clients, 14 * 60.0)
            lemonade.request()
        assert lemonade.stopped == 0

    def test_the_timeout_counts_from_the_last_request(self, world, lemonade):
        clients = _watching(world, lemonade)
        _sweep_for(world, clients, 20 * 60.0, each=lemonade.request)

        _sweep_for(world, clients, 14 * 60.0)
        assert lemonade.stopped == 0
        _sweep_for(world, clients, 2 * 60.0)
        assert lemonade.stopped == 1

    def test_a_server_that_does_not_answer_is_left_alone(self, world, lemonade):
        """It may be loading a large model."""
        clients = _watching(world, lemonade)
        lemonade.answering = False
        _sweep_for(world, clients, 3 * 15 * 60.0)
        assert lemonade.stopped == 0


class TestTrulyIdleStillStops:
    def test_stopped_once_the_timeout_passes(self, world, lemonade):
        clients = _watching(world, lemonade)
        _sweep_for(world, clients, 15 * 60.0 - 5)
        assert lemonade.stopped == 0
        _sweep_for(world, clients, 10)
        assert lemonade.stopped == 1

    def test_a_timeout_of_zero_never_stops(
        self, world, lemonade, tmp_path, monkeypatch
    ):
        from gaia.daemon.lemonade_clients import idle_timeout_seconds

        config = tmp_path / "config.json"
        config.write_text('{"lemonade_idle_timeout_minutes": 0}')
        monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", config)
        assert idle_timeout_seconds() is None

        owner = EmbeddedLemonadeOwner(factory=lambda: lemonade, owner_pid=1)
        clients = LemonadeClients(
            owner, identity=world.identity, clock=lambda: world.now
        )
        _sweep_for(world, clients, 24 * 60 * 60.0, step=600.0)
        assert lemonade.stopped == 0


class TestARequestMidDecisionWins:
    def test_a_stream_that_starts_as_the_stop_is_decided(self, world, lemonade):
        clients = _watching(world, lemonade, timeout=60.0)
        clients.sweep()

        def _arrives():
            lemonade.generating = True

        lemonade.on_status = _arrives
        world.now += 61
        clients.sweep()

        assert lemonade.stopped == 0

    def test_a_request_served_while_the_stop_is_decided(self, world, lemonade):
        clients = _watching(world, lemonade, timeout=60.0)
        clients.sweep()
        lemonade.on_status = lemonade.request
        world.now += 61
        clients.sweep()

        assert lemonade.stopped == 0
        # The request restarted the clock: no second attempt before it runs out.
        lemonade.on_status = None
        world.now += 30
        clients.sweep()
        assert lemonade.stopped == 0

    def test_a_request_served_while_the_unload_is_decided(
        self, world, lemonade, monkeypatch
    ):
        clients = _watching(world, lemonade)
        app = clients.register("app", [world.spawn(10)])["client_id"]
        owner = clients._owner
        real = owner.configured_url

        def _configured():
            lemonade.request()  # lands after release decided to unload
            return real()

        monkeypatch.setattr(owner, "configured_url", _configured)
        assert clients.release(app)["unloaded"] is False
        assert lemonade.unloaded == 0

        # Owed, not forgotten: once the server has been quiet, it happens.
        monkeypatch.setattr(owner, "configured_url", real)
        _sweep_for(world, clients, 2 * 60.0)
        assert lemonade.unloaded == 1


class TestLastAppClosesUnderAnotherProcess:
    def test_no_unload_while_another_process_is_mid_turn(self, world, lemonade):
        clients = _watching(world, lemonade)
        app = clients.register("app", [world.spawn(10)])["client_id"]
        lemonade.generating = True

        assert clients.release(app)["unloaded"] is False
        _sweep_for(world, clients, 10 * 60.0)
        assert lemonade.unloaded == 0

        # That process's turn goes on: more requests, no unload.
        lemonade.generating = False
        _sweep_for(world, clients, 10 * 60.0, each=lemonade.request)
        assert lemonade.unloaded == 0

        # It finishes; after a quiet minute the closed app's unload happens.
        _sweep_for(world, clients, 2 * 60.0)
        assert lemonade.unloaded == 1
        assert lemonade.stopped == 0

    def test_an_idle_server_still_unloads_at_once(self, world, lemonade):
        clients = _watching(world, lemonade)
        app = clients.register("app", [world.spawn(10)])["client_id"]
        assert clients.release(app)["unloaded"] is True
        assert lemonade.unloaded == 1


class TestReadingActivity:
    def test_busy_and_streaming_both_count(self):
        from gaia.daemon.lemonade import activity_from_health

        for flag in ("is_busy", "is_streaming"):
            seen = activity_from_health(
                {"all_models_loaded": [{"model_name": "m", "last_use": 1, flag: True}]}
            )
            assert seen.busy and "m" in seen.detail

    def test_the_marker_moves_with_last_use_and_loads(self):
        from gaia.daemon.lemonade import activity_from_health

        def marker(models):
            return activity_from_health({"all_models_loaded": models}).marker

        one = [{"model_name": "m", "last_use": 1}]
        assert marker(one) == marker([{"model_name": "m", "last_use": 1}])
        assert marker(one) != marker([{"model_name": "m", "last_use": 2}])
        assert marker(one) != marker(one + [{"model_name": "e", "last_use": 1}])

    def test_no_running_server_is_none(self):
        embedded = mock.Mock()
        embedded.recorded_health.return_value = (False, None)
        owner = EmbeddedLemonadeOwner(factory=lambda: embedded, owner_pid=1)
        assert owner.activity() is None

    def test_an_unanswering_server_counts_as_busy(self):
        embedded = mock.Mock()
        embedded.recorded_health.return_value = (True, None)
        owner = EmbeddedLemonadeOwner(factory=lambda: embedded, owner_pid=1)
        assert owner.activity().busy is True

    def test_a_stopped_server_is_not_busy(self, tmp_path, monkeypatch):
        """Read as busy, it kept an outdated daemon from being replaced."""
        import psutil

        from gaia.llm.lemonade_embedded import EmbeddedLemonade

        embedded = EmbeddedLemonade(home=tmp_path)
        embedded._write_state({"pid": 1, "port": 4321, "api_key": "k"})
        monkeypatch.setattr(EmbeddedLemonade, "_health", lambda self, port, key: None)

        def gone(pid):
            raise psutil.NoSuchProcess(pid)

        monkeypatch.setattr(psutil, "Process", gone)
        owner = EmbeddedLemonadeOwner(factory=lambda: embedded, owner_pid=1)
        assert owner.activity() is None

    def test_a_configured_server_is_never_read(self, monkeypatch):
        monkeypatch.setenv("LEMONADE_BASE_URL", "http://localhost:13305")
        factory = mock.Mock()
        owner = EmbeddedLemonadeOwner(factory=factory, owner_pid=1)
        assert owner.activity() is None
        factory.assert_not_called()


class TestLeases:
    """A lease lasts as long as its holder renews it, not as long as it sends
    requests: a process can sit quiet for an hour and still need its server."""

    def _renewing(self, world, clients, lease, seconds):
        return _sweep_for(
            world,
            clients,
            seconds,
            each=lambda: clients.register("cli", [10], client_id=lease),
            step=30.0,
        )

    def test_a_quiet_leased_process_is_not_stopped(self, world, lemonade):
        clients = _watching(world, lemonade)
        lease = clients.register("cli", [world.spawn(10)], "eval")["client_id"]
        self._renewing(world, clients, lease, 20 * 60.0)
        assert lemonade.stopped == 0
        assert [c["name"] for c in clients.snapshot()["clients"]] == ["eval"]

    def test_a_hung_process_whose_lease_lapses_lets_it_stop(self, world, lemonade):
        """Its pid lives on, but it stopped renewing."""
        from gaia.daemon.lemonade_clients import LEASE_TTL

        clients = _watching(world, lemonade)
        clients.register("cli", [world.spawn(10)], "hung")
        _sweep_for(world, clients, LEASE_TTL + 5)
        assert clients.snapshot()["clients"] == []

        _sweep_for(world, clients, 15 * 60.0 - 10)
        assert lemonade.stopped == 0
        _sweep_for(world, clients, 10)
        assert lemonade.stopped == 1

    def test_a_crashed_process_is_dropped_at_once(self, world, lemonade):
        clients = _watching(world, lemonade)
        clients.register("cli", [world.spawn(10)], "crashed")
        world.exit(10)
        clients.sweep()
        assert clients.snapshot()["clients"] == []

    def test_a_lapsed_lease_comes_back_on_its_next_renewal(self, world, lemonade):
        from gaia.daemon.lemonade_clients import LEASE_TTL

        clients = _watching(world, lemonade)
        lease = clients.register("app", [world.spawn(10)])["client_id"]
        _sweep_for(world, clients, LEASE_TTL + 5)
        assert clients.register("app", [10], client_id=lease)["added"] is True

    def test_a_sleeping_machine_lapses_no_lease(self, world, lemonade):
        """No client could renew while the daemon itself was suspended."""
        clients = _watching(world, lemonade)
        clients.register("app", [world.spawn(10)])
        world.now += 8 * 60 * 60.0
        clients.sweep()
        assert len(clients.snapshot()["clients"]) == 1
        assert lemonade.unloaded == 0


class TestDoneWithMedia:
    """Rule 4: a voice or picture model does not stay for the whole session."""

    IDLE = 5 * 60.0

    @pytest.fixture
    def server(self, world):
        """``/health`` as Lemonade 2026.50 reports it, by model name."""
        loaded = {}

        def use(name, kind, **extra):
            loaded[name] = {
                "model_name": name,
                "type": kind,
                "last_use": int(world.now * 1000),
                **extra,
            }
            self._read(world, loaded)

        def unload_model(name, still_wanted):
            if not still_wanted():
                return False
            del loaded[name]
            self._read(world, loaded)
            return True

        world.owner.unload_model.side_effect = unload_model
        use.loaded = loaded
        return use

    @staticmethod
    def _read(world, loaded):
        newest = max(loaded.values(), key=lambda m: m["last_use"], default={})
        world.activity = activity_from_health(
            {
                "model_loaded": newest.get("model_name"),
                "all_models_loaded": list(loaded.values()),
            }
        )

    @staticmethod
    def _pass(world, clients, seconds):
        for _ in range(int(seconds // 5)):
            world.now += 5
            for c in clients.snapshot()["clients"]:
                clients.register(c["kind"], c["pids"], c["name"], c["client_id"])
            clients.sweep()

    def _open(self, world, hidden=False):
        clients = world.clients()
        clients.register("app", [world.spawn(10)], "agent-ui", hidden=hidden)
        return clients

    def test_unused_media_models_go_while_the_window_is_open(self, world, server):
        clients = self._open(world)
        server("Qwen4", "llm")
        server("embed", "embedding")
        for name, kind in [
            ("kokoro-v1", "tts"),
            ("Whisper", "transcription"),
            ("SDXL-Turbo", "image"),
            ("music", "audio-generation"),
        ]:
            server(name, kind)
        self._pass(world, clients, self.IDLE - 30)
        assert len(server.loaded) == 6, "unloaded too soon"
        self._pass(world, clients, 90)
        assert set(server.loaded) == {"Qwen4", "embed"}
        world.owner.unload_models.assert_not_called()

    def test_each_use_restarts_that_models_wait(self, world, server):
        clients = self._open(world)
        server("kokoro-v1", "tts")
        server("SDXL-Turbo", "image")
        for _ in range(4):
            self._pass(world, clients, self.IDLE - 60)
            server("kokoro-v1", "tts")
        assert set(server.loaded) == {"kokoro-v1"}

    @pytest.mark.parametrize("held", [{"is_busy": True}, {"pinned": True}])
    def test_a_model_at_work_or_pinned_stays(self, world, server, held):
        clients = self._open(world)
        server("Whisper", "transcription", **held)
        self._pass(world, clients, 4 * self.IDLE)
        assert set(server.loaded) == {"Whisper"}

    def test_a_request_landing_mid_decision_wins(self, world, server):
        clients = self._open(world)
        server("SDXL-Turbo", "image")
        unload = world.owner.unload_model.side_effect

        def late(name, still_wanted):
            server("SDXL-Turbo", "image")
            return unload(name, still_wanted)

        world.owner.unload_model.side_effect = late
        self._pass(world, clients, self.IDLE + 60)
        assert world.owner.unload_model.call_count == 1
        assert set(server.loaded) == {"SDXL-Turbo"}

    def test_a_refused_unload_is_not_retried_on_every_check(self, world, server):
        clients = self._open(world)
        server("SDXL-Turbo", "image")
        world.owner.unload_model.side_effect = EmbeddedLemonadeError("refused")
        self._pass(world, clients, self.IDLE + 120)
        assert world.owner.unload_model.call_count == 1

    def test_it_does_not_put_off_unloading_a_hidden_apps_chat_model(
        self, world, server
    ):
        clients = self._open(world, hidden=True)
        server("Qwen4", "llm")
        server("SDXL-Turbo", "image")
        self._pass(world, clients, world.hidden_idle - 30)
        assert set(server.loaded) == {"Qwen4"}
        world.owner.unload_models.assert_not_called()
        self._pass(world, clients, 90)
        world.owner.unload_models.assert_called_once()
