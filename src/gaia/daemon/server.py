# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Daemon process entrypoint: bind loopback port, mint token, serve, register.

Run as ``python -m gaia.daemon`` (the client spawns it detached). This process IS
the daemon — its pid is what instance.json records — so ``start_or_attach`` can
assert the file it reads back belongs to the child it launched.

Order matters: uvicorn binds the port during its startup phase; instance.json is
written from a startup hook so the registry only appears once the port is actually
accepting. On shutdown the registry is removed (guarded by pid so a newer daemon's
file is never clobbered).
"""

from __future__ import annotations

import json
import math
import os
import secrets
import socket
import sys
import time
from pathlib import Path
from typing import Callable, Dict, Optional

from gaia.daemon.app import create_app
from gaia.daemon.constants import HOST, RESERVED_PORT
from gaia.daemon.errors import DaemonStartError
from gaia.daemon.instance import DaemonInstance, remove_instance, write_instance
from gaia.daemon.scheduler.clock import DaemonClock, JobExecutor
from gaia.llm.lemonade_service import install_supervisor
from gaia.llm.lemonade_supervisor import LemonadeSupervisor
from gaia.logger import get_logger

logger = get_logger(__name__)

# Cap on uvicorn's graceful drain so `gaia daemon stop`/`restart` never waits
# behind a slow in-flight ensure (a first-run binary fetch can take minutes);
# shutdown_all() tree-kills the sidecars regardless.
_GRACEFUL_SHUTDOWN_TIMEOUT = 5.0


def _find_free_port(host: str = HOST) -> int:
    """OS-assigned free loopback port. Never returns the reserved 4001."""
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((host, 0))
            port = s.getsockname()[1]
        if port != RESERVED_PORT:
            return port
    raise DaemonStartError(
        "could not find a free loopback port for the daemon after 50 attempts — "
        "the ephemeral port range may be exhausted; check `gaia daemon logs`."
    )


def _load_extra_specs() -> dict:
    """Test-only spec seam (#2142 T4): ``GAIA_DAEMON_EXTRA_SPECS`` names a JSON
    file mapping ``agent_id -> spec fields``, merged over ``builtin_specs()``.

    Read once at daemon startup. This is how the integration suite registers
    its toy agent inside a real daemon process; production agents are added in
    ``builtin_specs()`` — there is deliberately NO runtime registration route.
    """
    path = os.environ.get("GAIA_DAEMON_EXTRA_SPECS")
    if not path:
        return {}
    from gaia.daemon.sidecars.spec import AgentSidecarSpec

    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise DaemonStartError(
            f"GAIA_DAEMON_EXTRA_SPECS points at {path} but it could not be "
            f"read as JSON: {e}. Fix or unset the variable, then restart the "
            "daemon."
        ) from e
    specs = {}
    for agent_id, fields in raw.items():
        data = dict(fields)
        data["agent_id"] = agent_id
        if data.get("dev_src_dir"):
            data["dev_src_dir"] = Path(data["dev_src_dir"])
        try:
            specs[agent_id] = AgentSidecarSpec(**data)
        except TypeError as e:
            raise DaemonStartError(
                f"GAIA_DAEMON_EXTRA_SPECS entry '{agent_id}' in {path} is not "
                f"a valid AgentSidecarSpec: {e}"
            ) from e
    return specs


def _build_registry(
    specs, forwarder, *, custody_auth=None, custody_base_url=None, keychain_auth=None
):
    """The daemon's sidecar registry, wired to the crash-reap ledger and the
    OAuth forward-out on-spawn push (#2154).

    When *custody_auth* + *custody_base_url* are given, the registry mints a
    per-agent custody secret at spawn and injects the /host/v1 wiring (#2153).
    """
    from gaia.daemon.sidecars import ledger
    from gaia.daemon.sidecars.registry import SidecarRegistry

    def _on_spawn(agent_id, manager) -> None:
        ledger.record_spawn(
            agent_id=agent_id,
            pid=manager.pid,
            port=manager.port,
            mode=manager.resolved_mode,
            argv=list(manager.spawn_argv or []),
            started_at=manager.started_at,
        )

    def _on_started(agent_id, manager) -> None:
        # Forward granted connector access tokens OUT once the sidecar is
        # healthy (its /v1/connections intake can now answer). Best-effort per
        # provider; the forwarder logs every failure — nothing is swallowed.
        if not manager.base_url:
            return
        forwarder.forward_all(
            agent_id, base_url=manager.base_url, bearer=manager.auth_token
        )

    return SidecarRegistry(
        specs,
        on_spawn=_on_spawn,
        on_stop=ledger.remove_entry,
        on_started=_on_started,
        custody_auth=custody_auth,
        custody_base_url=custody_base_url,
        keychain_auth=keychain_auth,
    )


def _build_clock(
    db_path: str, *, executors: Optional[Dict[str, JobExecutor]] = None
) -> DaemonClock:
    """The daemon's single scheduled-job clock (#2379).

    *executors* ships EMPTY in production — ``run()`` below calls this with no
    ``executors`` argument at all. This lands the clock machinery only; no job
    kind has a registered executor yet. Wiring a real one is a deliberate
    follow-up, not an oversight — reconciling jobs before an executor exists
    would permanently fail-mark every one of them on first fire.
    """
    from gaia.automations.daemon_tick import AutomationsTick

    # GAIA automations keep their own store; the clock only gives them a pass.
    return DaemonClock(db_path, executors=executors or {}, on_pass=[AutomationsTick()])


def _build_register(
    *,
    specs,
    pid,
    port,
    token,
    host,
    started_at,
    refresher,
    clock,
    lemonade_owner,
    lemonade_clients,
    lifetime=None,
) -> Callable[[], None]:
    """The daemon's ``on_startup`` hook: reap stale sidecars, publish
    instance.json, then start the connector-token refresher, the job clock and
    the *lifetime* watch.

    Crash-safety (#2379): ``app.py``'s lifespan calls ``on_startup()`` OUTSIDE
    its ``try``/``finally``, so if this raises, ``on_shutdown`` (the
    ``_deregister`` hook) never runs to clean up. Either ``refresher.start()``
    or ``clock.start()`` failing must therefore roll back everything already
    done here — stop the refresher (safe even if it never started —
    :meth:`ForwardRefresher.stop` is documented idempotent-when-unstarted) and
    remove the ``instance.json`` just written — before re-raising, so a failed
    startup never leaves a live polling thread or a stale registry entry
    pointing at a daemon that is about to die.
    """
    from gaia.daemon.sidecars import ledger

    def _register() -> None:
        # Reap identity-confirmed sidecar survivors of a previous daemon that
        # died hard (SIGKILL/OOM) BEFORE serving — never adopt them silently.
        killed = ledger.reap_stale(specs)
        if killed:
            logger.info("daemon: reaped stale sidecar pids %s", killed)
        from gaia import version

        write_instance(
            DaemonInstance(
                pid=pid,
                port=port,
                token=token,
                host=host,
                started_at=started_at,
                gaia_version=version.__version__,
                version_file=os.path.abspath(version.__file__),
            )
        )
        try:
            refresher.start()
            clock.start()
            if lifetime is not None:
                lifetime.start()
        except Exception:
            logger.exception(
                "daemon: startup failed after instance.json was written; "
                "rolling back registration"
            )
            refresher.stop()
            clock.stop()
            remove_instance(only_pid=pid)
            raise
        logger.info("daemon: registered instance pid=%s port=%s", pid, port)
        # Up by the time anything needs a model, without delaying registration.
        lemonade_owner.ensure_in_background()
        lemonade_clients.start()

    return _register


def _build_deregister(
    *,
    registry,
    custody_store,
    pid,
    refresher,
    clock,
    lemonade,
    lemonade_owner,
    lemonade_clients,
    lifetime=None,
) -> Callable[[], None]:
    """The daemon's ``on_shutdown`` hook: stop the refresher and the clock
    BEFORE tearing down sidecars, so neither races a sidecar mid-teardown, and
    stop embedded Lemonade only after the sidecars that use it."""
    from gaia.llm.lemonade_embedded import EmbeddedLemonadeError

    def _deregister() -> None:
        if lifetime is not None:
            lifetime.stop()
        lemonade_clients.stop()
        refresher.stop()
        clock.stop()
        registry.shutdown_all()
        # After the sidecars, never before: an agent mid-teardown may still be
        # finishing a model call, and pulling the server out from under it
        # would turn a clean shutdown into a wave of connection errors in the
        # logs. The supervisor reaps only a system server THIS daemon started;
        # GAIA's own embedded server is stopped unless another live daemon owns it.
        lemonade.shutdown()
        install_supervisor(None)
        try:
            lemonade_owner.stop()
        except EmbeddedLemonadeError as e:
            # Still deregister: a daemon that cannot exit cleanly is worse.
            logger.error("daemon: could not stop embedded Lemonade: %s", e)
        custody_store.close()
        remove_instance(only_pid=pid)
        logger.info("daemon: deregistered instance pid=%s", pid)

    return _deregister


def _keychain_auth():
    """The /host/v1/keychain credential store, or ``None`` off macOS.

    Only macOS ties keychain approval to the build asking; elsewhere the
    sidecar keeps reading the OS store itself and the routes are not mounted.
    """
    if sys.platform != "darwin":
        return None
    from gaia.daemon.custody.auth import CustodyAuth

    return CustodyAuth()


def run(host: str = HOST) -> None:
    """Start the daemon and serve until shutdown. Blocks."""
    from gaia.logger import configure

    configure()
    from gaia.daemon.singleton import hold_daemon_home

    # First, before anything is touched: a second daemon for this GAIA home
    # would take over the first one's Lemonade Server and stop it on exit.
    try:
        home_lock = hold_daemon_home()
    except DaemonStartError as e:
        logger.error("daemon: %s", e)
        raise
    try:
        _serve(host)
    finally:
        # Also on a failed start: a lock left held reads as a running daemon.
        home_lock.release()


def _serve(host: str) -> None:
    """Everything :func:`run` does while it holds the GAIA home's lock."""
    import uvicorn

    from gaia.login_path import apply_login_path
    from gaia.tls import use_os_trust_store

    use_os_trust_store()
    apply_login_path()

    from gaia.daemon.custody.auth import CustodyAuth
    from gaia.daemon.custody.store import CustodyStore
    from gaia.daemon.lifetime import (
        APPS_CLOSED_GRACE_SECONDS,
        DaemonIdle,
        LifetimeWatch,
        app_path_from_env,
        exit_with_pid_from_env,
        idle_exit_seconds_from_env,
        serving_daemon,
    )
    from gaia.daemon.migrate import run_migrations
    from gaia.daemon.paths import custody_db_path, host_dir, scheduler_db_path
    from gaia.daemon.retired_agents import clean_up_retired_agents
    from gaia.daemon.sidecars.spec import builtin_specs

    exit_with_pid = exit_with_pid_from_env()
    app_path = app_path_from_env()
    idle_limit = idle_exit_seconds_from_env()

    pid = os.getpid()
    # One daemon per home: a second would run the same agents and jobs, and
    # once it overwrote instance.json nothing could reach or stop the first.
    other = serving_daemon(pid)
    if other is not None:
        logger.warning(
            "daemon: another daemon (pid %s, port %s) already serves %s; exiting",
            other.pid,
            other.port,
            host_dir(),
        )
        return

    # One-time versioned state migration (§0.10 step 0). Runs before the port is
    # bound so a corrupt/unknown-newer custody schema refuses loudly (MigrationError
    # propagates and the daemon exits) rather than serving over ambiguous state.
    result = run_migrations()
    logger.info("daemon: custody schema %s", result)
    # An upgrade from a GAIA that shipped a since-retired agent leaves its
    # binary behind with nothing to supervise it.
    clean_up_retired_agents()

    port = _find_free_port(host)
    token = secrets.token_urlsafe(32)
    started_at = time.time()

    from gaia.daemon.forward import ConnectionForwarder

    # Custody backing (#2153): one SQLite store owned by the daemon, and the
    # in-memory secret→agent-id bindings. Constructed before the registry so the
    # registry can mint each sidecar's custody secret at spawn. The custody
    # callback URL is the daemon's own loopback address.
    custody_store = CustodyStore(custody_db_path())
    custody_auth = CustodyAuth()
    keychain_auth = _keychain_auth()
    custody_base_url = f"http://{host}:{port}"

    specs = {**builtin_specs(), **_load_extra_specs()}
    forwarder = ConnectionForwarder(specs)
    registry = _build_registry(
        specs,
        forwarder,
        custody_auth=custody_auth,
        custody_base_url=custody_base_url,
        keychain_auth=keychain_auth,
    )

    from gaia.daemon.forward_refresh import ForwardRefresher

    # Keep forwarded connector tokens fresh for the life of each sidecar (#2388
    # / #2159). Without this the on-spawn forward is the ONLY forward, so the
    # token expires (~1h) and the sidecar 401s until restarted. Started after
    # the port is up; stopped before shutdown_all so it never re-forwards to a
    # sidecar that is about to die.
    refresher = ForwardRefresher(registry, forwarder)

    from gaia.daemon.broker import ModelSlotBroker
    from gaia.daemon.constants import BROKER_URL_ENV_VAR

    broker = ModelSlotBroker()
    # Advertise the broker to the processes this daemon spawns. Sidecars inherit
    # os.environ at spawn (AgentSidecarManager builds spawn_env from it) and add
    # their own launch token as GAIA_MODEL_BROKER_TOKEN, so both host-side and
    # sidecar model loads route through the broker rather than racing the slot.
    os.environ[BROKER_URL_ENV_VAR] = f"http://{host}:{port}"

    # The daemon's single scheduled-job clock (#2379): built here so both the
    # register/deregister hooks and the status route share one instance. Ships
    # with NO executors — see _build_clock's docstring for why that is
    # deliberate, not an oversight.
    clock = _build_clock(str(scheduler_db_path()))

    # GAIA's own private, self-contained Lemonade instance (#3121), which the
    # daemon starts at boot and stops at shutdown.
    from gaia.daemon.lemonade import (
        EmbeddedLemonadeOwner,
        restore_cloud_keys_without_blocking,
    )
    from gaia.utils.end_with_me import end_with_me

    lemonade_owner = EmbeddedLemonadeOwner(
        owner_pid=pid,
        restore_keys=restore_cloud_keys_without_blocking,
        tie=end_with_me,
    )

    # The front ends using it: unload its models when the last app closes, and
    # stop it after the configured idle time with nobody connected.
    from gaia.daemon.lemonade_clients import LemonadeClients
    from gaia.daemon.relay import RelayTurns

    relay_turns = RelayTurns()

    # An idle sidecar does not hold the models; a turn relayed to one does.
    def _relaying() -> bool:
        return relay_turns.count > 0

    lemonade_clients = LemonadeClients(
        lemonade_owner,
        busy=_relaying,
        agent_pids=registry.process_ids,
        stop_agents=lambda: registry.stop_idle(busy=_relaying),
    )

    # The machine's model server. The daemon owns the process: front-ends ask
    # for it over /daemon/v1/lemonade/start and never spawn one, which is what
    # makes "one instance" true rather than a race that usually works.
    # install_supervisor lets in-daemon callers (host-side RAG, the UI server's
    # embedder) reach it directly instead of posting to their own loopback port.
    # Where GAIA's own server is installed, the supervisor starts it through
    # lemonade_owner rather than a system install.
    lemonade = LemonadeSupervisor(embedded=lemonade_owner)
    install_supervisor(lemonade)

    def _exit_on_own(_reason: str) -> None:
        server.should_exit = True

    def _slots_idle() -> Optional[float]:
        slots = broker.snapshot()
        if slots["active"] is not None or slots["waiting"]:
            return None
        ago = slots["last_activity_s_ago"]
        return math.inf if ago is None else ago

    idle = DaemonIdle(
        clients_idle=lambda: lemonade_clients.unused_seconds(idle_limit),
        slots_idle=_slots_idle,
        jobs_pending=lambda: bool(clock.job_counts()["pending"]),
        limit=idle_limit,
    )

    def _work_without_apps() -> bool:
        """Work this daemon does with no app open: jobs, automations, Discord."""
        if clock.job_counts()["pending"]:
            return True
        from gaia.automations import store as automations
        from gaia.messaging.discord import state as discord

        # The daemon's clock runs automations, and the Discord bridge relays
        # chats to its agents, while no app is open.
        return discord.is_running() or any(
            not item.paused for item in automations.snapshot()
        )

    idle_after_apps = DaemonIdle(
        clients_idle=lambda: lemonade_clients.unused_seconds(APPS_CLOSED_GRACE_SECONDS),
        slots_idle=_slots_idle,
        jobs_pending=_work_without_apps,
        limit=APPS_CLOSED_GRACE_SECONDS,
    )

    def _apps_closed() -> Optional[float]:
        if not lemonade_clients.snapshot()["app_seen"]:
            return None
        return idle_after_apps()

    # Exit once nothing can find this daemon (its home or instance.json is
    # gone, or records another daemon), the GAIA_DAEMON_EXIT_WITH_PID process
    # has exited, the app that started it was deleted, the last GAIA app it
    # served closed and nothing else uses it, or, outside the default home,
    # nothing has used it for the idle limit.
    lifetime = LifetimeWatch(
        _exit_on_own,
        exit_with_pid=exit_with_pid,
        idle=idle,
        idle_limit=idle_limit,
        app_path=app_path,
        own_pid=pid,
        apps_closed=_apps_closed,
    )

    _register = _build_register(
        specs=specs,
        pid=pid,
        port=port,
        token=token,
        host=host,
        started_at=started_at,
        refresher=refresher,
        clock=clock,
        lemonade_owner=lemonade_owner,
        lemonade_clients=lemonade_clients,
        lifetime=lifetime,
    )
    _deregister = _build_deregister(
        registry=registry,
        custody_store=custody_store,
        pid=pid,
        refresher=refresher,
        clock=clock,
        lemonade=lemonade,
        lemonade_owner=lemonade_owner,
        lemonade_clients=lemonade_clients,
        lifetime=lifetime,
    )

    app = create_app(
        token=token,
        port=port,
        pid=pid,
        started_at=started_at,
        on_startup=_register,
        on_shutdown=_deregister,
        registry=registry,
        forwarder=forwarder,
        broker=broker,
        custody_auth=custody_auth,
        custody_store=custody_store,
        keychain_auth=keychain_auth,
        clock=clock,
        lemonade=lemonade,
        lemonade_owner=lemonade_owner,
        lemonade_clients=lemonade_clients,
        relay_turns=relay_turns,
    )

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        timeout_graceful_shutdown=int(_GRACEFUL_SHUTDOWN_TIMEOUT),
    )
    server = uvicorn.Server(config)
    # Give the shutdown route a handle to trigger a graceful exit.
    app.state.server = server

    logger.info("daemon: starting on http://%s:%s (pid=%s)", host, port, pid)
    server.run()


if __name__ == "__main__":  # pragma: no cover - exercised via `python -m gaia.daemon`
    run()
