# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""conftest for unit tests.

The CI ``test_unit.yml`` workflow sets ``GAIA_MEMORY_DISABLED=1`` so that
agents that import ``MemoryMixin`` can be instantiated without a running
Lemonade embedding server.  However the memory unit tests (test_memory_*.py)
mock out the embedder and need ``init_memory()`` to run its real flow.

This conftest auto-clears ``GAIA_MEMORY_DISABLED`` when collecting tests
from any ``test_memory_*.py`` file so the per-test mocks take effect.
"""

import importlib.util
import os
import socket
import sys
import tempfile
import venv
from pathlib import Path

import pytest

# Session guard: compares the real ~/.gaia before and after the run.
from tests.unit.real_home_guard import (  # noqa: F401  pylint: disable=unused-import
    _guard_real_gaia_home_session,
    is_temporary_home,
    is_within,
    protected_gaia_home,
    restore_environ,
)


@pytest.fixture(scope="session")
def _pip_python(tmp_path_factory):
    """A Python with ``-m pip``, which a ``uv venv`` dev environment does not have."""
    if importlib.util.find_spec("pip") is not None:
        return sys.executable
    env_dir = tmp_path_factory.mktemp("pip-venv")
    venv.create(env_dir, with_pip=True)
    bin_dir = "Scripts" if sys.platform == "win32" else "bin"
    return str(env_dir / bin_dir / Path(sys.executable).name)


@pytest.fixture
def python_with_pip(_pip_python, tmp_path_factory, monkeypatch):
    """A Python with a real pip that keeps its cache out of the checkout."""
    # With the home redirected, Windows pip caches in ./pip, which then imports as pip.
    monkeypatch.setenv("PIP_CACHE_DIR", str(tmp_path_factory.mktemp("pip-cache")))
    yield _pip_python
    assert not Path("pip").exists(), "a pip run left its cache in the checkout"


@pytest.fixture
def pip_available(monkeypatch):
    """Make ``python -m pip`` the installer, as on a dev box with pip.

    GAIA's own installer builds a pip-less venv, where the product stops at
    "Cannot install Python packages" before a mocked install is reached. A test
    that patches ``_pip_available`` itself still wins: its patch comes later.
    """
    monkeypatch.setattr("gaia.agents.install_hints._pip_available", lambda: True)


@pytest.fixture
def gh_on_path(monkeypatch):
    """Make every binary the shell tool looks up, ``gh`` included, look installed.

    Without it a machine with no ``gh`` gets the "not installed here" refusal
    before the behaviour a test checks.
    """
    monkeypatch.setattr(
        "gaia.agents.tools.shell_tools.shutil.which", lambda name: f"/usr/bin/{name}"
    )


class _OsNamed:
    """``os`` as one module sees it, with only ``name`` overridden."""

    def __init__(self, name):
        self.name = name

    def __getattr__(self, attr):
        return getattr(os, attr)


@pytest.fixture
def fake_os_name(monkeypatch):
    """Make one module see another ``os.name`` without touching the real one.

    Patching the real os.name makes pathlib, pytest and coverage build the
    wrong Path flavour, which crashes the xdist worker.
    """

    def _set(module, name):
        monkeypatch.setattr(module, "os", _OsNamed(name))

    return _set


@pytest.fixture
def mock_home(tmp_path, monkeypatch):
    """Redirect the process home directory at a per-test ``tmp_path``.

    Patches ``HOME``, ``USERPROFILE``, ``Path.home()``, and
    ``os.path.expanduser`` so code resolving the home dir through env vars,
    pathlib, or ``os.path`` lands in the sandbox — a real ``~/.gaia`` is never
    read or written. Returns the fake home so tests can build expected paths
    under it.
    """
    real_expanduser = os.path.expanduser

    def fake_expanduser(path):
        # Like the real one, accept any path-like (matplotlib passes a Path).
        path = os.fspath(path)
        if path == "~":
            return str(tmp_path)
        if path.startswith(("~/", "~\\")):
            return str(tmp_path) + path[1:]
        return real_expanduser(path)

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(os.path, "expanduser", fake_expanduser)
    monkeypatch.delenv("GAIA_HOME", raising=False)
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    return tmp_path


@pytest.fixture(autouse=True)
def _restore_environ():
    """Undo any ``os.environ`` change a test leaves behind, so none depends on order.

    The code under test can write the environment too (a PATH refresh, a
    popped flag); without this the next test inherits it.
    """
    saved = dict(os.environ)
    yield
    restore_environ(os.environ, saved)


@pytest.fixture(autouse=True)
def _no_tool_result_summaries(monkeypatch):
    """Keep large tool results on the condensing path unless a test asks for summaries.

    A summary is a model call; unit-test agents have no model to make it.
    Tests of the summaries set ``GAIA_TOOL_RESULT_SUMMARIES=on`` themselves.
    """
    monkeypatch.setenv("GAIA_TOOL_RESULT_SUMMARIES", "off")


@pytest.fixture(autouse=True)
def _isolate_gaia_config(tmp_path_factory, monkeypatch):
    """Keep unit tests off the developer's real ``~/.gaia/config.json``.

    ``GAIA_CONFIG_FILE`` is resolved at import time, so patching ``HOME`` is
    not enough.

    The config gets its own folder, not ``tmp_path``: any config read leaves
    ``config.json.lock`` beside the file, and ``tmp_path`` belongs to the test.
    """
    from gaia import config as config_mod

    config_dir = tmp_path_factory.mktemp("gaia-config")
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", config_dir / "config.json")


@pytest.fixture(autouse=True)
def _stub_daemon_scheduler_notifications(request, monkeypatch):
    """Keep unit tests from opening real desktop notifications."""
    if request.node.get_closest_marker("real_sinks"):
        yield
        return

    from gaia.schedule import sinks

    monkeypatch.setattr(sinks, "dispatch", lambda *args, **kwargs: None)
    yield


@pytest.fixture(autouse=True)
def _no_failure_records(request, monkeypatch):
    """A real problem report probes Lemonade and scans every process (~2 s); only its own tests save one."""
    if request.node.get_closest_marker("failure_records"):
        return
    from gaia.llm import failure_record

    monkeypatch.setattr(failure_record, "record_failure", lambda *_a, **_k: None)
    monkeypatch.setattr(failure_record, "record_local_failure", lambda *_a, **_k: None)


@pytest.fixture(autouse=True)
def _no_sidecar_preload(request, monkeypatch):
    """A relayed turn's model load needs Lemonade; only its own tests run it."""
    if request.node.get_closest_marker("sidecar_preload"):
        return
    # Suites installed without the [ui] extra can't import the chat helpers.
    if importlib.util.find_spec("fastapi") is None:
        return
    from gaia.ui import _chat_helpers

    monkeypatch.setattr(_chat_helpers, "_load_for_sidecar_turn", lambda *_a: None)


@pytest.fixture(autouse=True)
def _forget_crashed_loads(monkeypatch):
    """A load one test crashed must not be refused, unsent, in the next."""
    from gaia.llm import lemonade_client

    monkeypatch.setattr(lemonade_client, "_CRASHED_LOADS", {})


@pytest.fixture(autouse=True)
def _forget_machine_memory(monkeypatch):
    """One test's memory reading must not size the next test's context window."""
    from gaia.llm import lemonade_client

    monkeypatch.setattr(lemonade_client, "_CAPACITY_CACHE", {})
    monkeypatch.setattr(lemonade_client, "_SYSTEM_INFO_CACHE", {})


@pytest.fixture(autouse=True)
def _forget_cloud_provider_vision_cache():
    """One test's upstream vision probe must not carry into the next."""
    from gaia.llm import cloud_providers

    cloud_providers.clear_vision_cache()
    yield
    cloud_providers.clear_vision_cache()


@pytest.fixture(autouse=True)
def _isolate_learned_reasoning(tmp_path, monkeypatch):
    """Start each test with nothing learned about cloud reasoning, and keep
    probes off the developer's real ``~/.gaia/gateway.json``."""
    from gaia.llm import gateway
    from gaia.llm import lemonade_client as lc

    monkeypatch.setattr(gateway, "GATEWAY_STATE_FILE", tmp_path / "gateway.json")
    monkeypatch.setattr(
        lc,
        "_CLOUD_REASONING",
        lc._LearnedCapability(
            "reasoning",
            "reasoning_models",
            "no_reasoning_models",
            "reasoning_probe_failures",
        ),
    )


@pytest.fixture(autouse=True)
def _forget_engine_start_failure(monkeypatch):
    """A failed start one test staged must not fail the next test's model call."""
    from gaia.llm import lemonade_client

    monkeypatch.setattr(lemonade_client, "_ENGINE_START_FAILURE", None)


@pytest.fixture(autouse=True)
def _forget_agent_registry():
    """A server test's startup leaves its agent registry behind; the next chat test must not inherit it.

    With no hub agents installed (as in CI) that registry is empty, so a later
    chat turn answers "GAIA's assistant isn't installed" instead of running.
    Cleared before the test, since a ``monkeypatch`` undo can put it back after.
    """
    helpers = sys.modules.get("gaia.ui._chat_helpers")
    if helpers is not None:
        helpers.set_agent_registry(None)


#: The home this run started with; a test that moves it keeps ``<its home>/.gaia``.
_RUN_HOME = Path.home()

#: A run started with a temporary ``HOME`` has no developer install to protect;
#: ``<that HOME>/.gaia`` is a test folder, not the person's own.
_RUN_HOME_IS_TEMPORARY = is_temporary_home(_RUN_HOME)

#: The real ``~/.gaia``, which no unit test may create or write into. Under a
#: temporary ``HOME`` it is the account's own ``.gaia``; ``None`` if unknown.
_REAL_GAIA_HOME = protected_gaia_home()
_REAL_GAIA_PREFIXES = (
    tuple({str(_REAL_GAIA_HOME), os.path.realpath(_REAL_GAIA_HOME)})
    if _REAL_GAIA_HOME is not None
    else ()
)
#: Whether it existed, updated once a test is failed for creating it.
_real_gaia_home_existed = [_REAL_GAIA_HOME is None or os.path.exists(_REAL_GAIA_HOME)]
#: Bound now: a test may still have ``os.stat`` patched when the guard runs.
_STAT = os.stat
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND
#: Writes into the real ``~/.gaia`` seen in this process since the last check.
_real_home_writes: list = []


def _exists(path) -> bool:
    try:
        _STAT(path)
    except OSError:
        return False
    return True


def _in_real_gaia_home(path) -> bool:
    try:
        candidate = os.fsdecode(path)
    except TypeError:  # a file descriptor
        return False
    if _RUN_HOME_IS_TEMPORARY:
        # The run's own home is a test folder, but the person's real GAIA state
        # is still their own, and stays protected however the test reached it.
        if _REAL_GAIA_HOME is None:
            return True
        try:
            return is_within(candidate, _REAL_GAIA_HOME)
        except (OSError, ValueError):
            # Cannot verify the path (e.g. realpath broken): refuse rather than
            # allow a write into the protected home.
            return True
    return any(
        candidate == p or candidate.startswith(p + os.sep) for p in _REAL_GAIA_PREFIXES
    )


def _audit_real_gaia_home(event, args):
    # Called for every audit event in the process: keep the miss path cheap.
    if event == "open":
        path, mode, flags = args
        if mode is not None and not any(c in mode for c in "wax+"):
            return
        if mode is None and not (flags or 0) & _WRITE_FLAGS:
            return
    elif event in ("os.mkdir", "os.rename", "os.replace"):
        path = args[1] if event != "os.mkdir" else args[0]
    else:
        return
    if _in_real_gaia_home(path):
        _real_home_writes.append(f"{event} {os.fsdecode(path)}")


sys.addaudithook(_audit_real_gaia_home)


@pytest.fixture(autouse=True)
def _guard_real_gaia_home_writes():
    """Fail a test that writes into, or creates, the developer's real ``~/.gaia``.

    The audit hook sees this process's writes; the existence check also
    catches a ``gaia`` subprocess creating the folder on a machine without one.
    """
    _real_home_writes.clear()
    yield
    problems = list(dict.fromkeys(_real_home_writes))
    _real_home_writes.clear()
    if not _real_gaia_home_existed[0] and _exists(_REAL_GAIA_HOME):
        _real_gaia_home_existed[0] = True  # report it once, not after every test
        problems.append(
            f"created {_REAL_GAIA_HOME} (a subprocess, or a test running in "
            "parallel, may have done it)"
        )
    if problems:
        pytest.fail(
            f"This test wrote into the real GAIA home {_REAL_GAIA_HOME}:\n  "
            + "\n  ".join(problems)
            + "\nResolve the path through gaia_home() at call time, or point "
            "the test at tmp_path (the mock_home fixture, or GAIA_HOME).",
            pytrace=False,
        )


def _patch_default_gaia_home(mp, default_gaia_home) -> None:
    from gaia import config as config_mod
    from gaia import home as home_mod
    from gaia.connectors import _refresh_lock

    # gaia_home() lives in gaia.home; config re-exports it.
    mp.setattr(home_mod, "default_gaia_home", default_gaia_home)
    mp.setattr(config_mod, "default_gaia_home", default_gaia_home)
    # Bound at import; the connector lock is the one writer among those names.
    mp.setattr(_refresh_lock, "default_gaia_home", default_gaia_home)


# Session scope: module- and class-scoped fixtures build agents (and their
# databases) before any function-scoped fixture runs.
@pytest.fixture(scope="session", autouse=True)
def _session_gaia_home(tmp_path_factory):
    """Keep ``gaia_home()`` -- edit backups, the audit log, databases -- off the
    developer's real ``~/.gaia``.

    Only the ``~/.gaia`` fallback moves. GAIA_HOME and GAIA_CONFIG_DIR still win
    unless they point into the real ``~/.gaia``, which is dropped for the session.
    A run started with a temporary ``HOME`` carries no developer install, so a
    GAIA_HOME it points at there is kept, not dropped.
    A test that patches ``Path.home`` or sets HOME/USERPROFILE still gets
    ``<that home>/.gaia``: setting GAIA_HOME here would override both.
    """
    isolated = tmp_path_factory.mktemp("home") / ".gaia"

    def default_gaia_home(user_home: Path | None = None) -> Path:
        home = Path.home() if user_home is None else user_home
        return isolated if home == _RUN_HOME else home / ".gaia"

    with pytest.MonkeyPatch.context() as mp:
        _patch_default_gaia_home(mp, default_gaia_home)
        for env_var in ("GAIA_HOME", "GAIA_CONFIG_DIR"):
            raw = os.environ.get(env_var, "").strip()
            if raw:
                resolved = os.path.expandvars(os.path.expanduser(raw))
                if _in_real_gaia_home(resolved):
                    mp.delenv(env_var, raising=False)
        yield default_gaia_home


@pytest.fixture(autouse=True)
def _isolate_gaia_home(_session_gaia_home, monkeypatch):
    """Re-applied per test: a test that reloads ``gaia.config`` drops the patch."""
    _patch_default_gaia_home(monkeypatch, _session_gaia_home)


@pytest.fixture
def user_terminal(monkeypatch):
    """Run the test as the user's terminal, not an agent tool or its child.

    Trust-changing skill calls refuse under an agent's marker, and pytest
    inherits it when GAIA runs this suite. Opt in per module with
    ``pytestmark = pytest.mark.usefixtures("user_terminal")``.
    """
    from gaia.skills import human_only

    monkeypatch.delenv(human_only.AGENT_CHILD_ENV, raising=False)
    token = human_only._IN_AGENT_TOOL.set(False)
    yield
    human_only._IN_AGENT_TOOL.reset(token)


_DAEMON_SPAWN_MESSAGE = (
    "Unit test tried to spawn a real GAIA daemon (gaia.daemon.client."
    "_spawn_and_wait). Mock the daemon boundary instead — e.g. monkeypatch "
    "gaia.ui.sidecar.daemon_client.acquire_handle or "
    "gaia.daemon.client.start_or_attach. Real daemons belong in tests/integration/."
)


@pytest.fixture(scope="session", autouse=True)
def _isolate_daemon_home(tmp_path_factory):
    """Point the daemon's ``instance.json`` / ledger dir at a per-session tmp dir.

    Against the real ``~/.gaia/host``, ``_block_network`` makes the developer's
    live daemon fail its probe, so ``start_or_attach`` tree-kills it as hung.
    """
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("GAIA_DAEMON_HOME", str(tmp_path_factory.mktemp("daemon-home")))
        yield


@pytest.fixture(scope="session", autouse=True)
def _no_real_agent_turn():
    """Stop setup's test turn starting a daemon and the assistant's program.

    Session-wide because a setup run's thread can outlive its test, past any
    per-test mock. Tests of the turn itself call ``.real``.
    """
    from gaia.ui import setup_runner

    def no_agent_turn(model_id=None):
        return None

    no_agent_turn.real = setup_runner._agent_turn_problem
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(setup_runner, "_agent_turn_problem", no_agent_turn)
        yield


# Spawn attempts made outside any test's own guard: one line per attempt
# naming the test running at the time, the thread, and the test code calling.
_STRAY_SPAWN_ATTEMPTS: list = []
_TESTS_DIR = os.path.join(
    os.path.normcase(os.path.dirname(os.path.dirname(__file__))), ""
)


def _describe_stray_spawn() -> str:
    """Where a spawn the per-test guard did not cover came from."""
    import threading
    import traceback

    test = os.environ.get("PYTEST_CURRENT_TEST", "between tests")
    thread = threading.current_thread().name
    caller = "no test code on its stack"
    for frame in reversed(traceback.extract_stack()):
        path = os.path.normcase(frame.filename)
        if path.startswith(_TESTS_DIR) and os.path.basename(path) != "conftest.py":
            caller = f"called from {frame.filename}:{frame.lineno} in {frame.name}"
            break
    return f"{test} on thread {thread}, {caller}"


@pytest.fixture(scope="session", autouse=True)
def _forbid_daemon_spawn_all_session():
    """Refuse the real daemon spawn for the whole session, not just inside tests.

    The per-test guard below is only active while a test runs, so a class- or
    module-scoped fixture (set up before it) or a thread a test leaves running
    could reach the real spawn and leave a daemon behind. This keeps it
    refused, and fails the session naming where each attempt came from.
    """
    from gaia.daemon import client

    def _refuse(*_args, **_kwargs):
        _STRAY_SPAWN_ATTEMPTS.append(_describe_stray_spawn())
        raise RuntimeError(_DAEMON_SPAWN_MESSAGE)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(client, "_spawn_and_wait", _refuse)
        yield
    if _STRAY_SPAWN_ATTEMPTS:
        raise RuntimeError(
            f"{_DAEMON_SPAWN_MESSAGE} It was tried {len(_STRAY_SPAWN_ATTEMPTS)} "
            "time(s) outside the per-test guard. On MainThread during a test's "
            "setup, a class-, module- or session-scoped fixture did it; on any "
            "other thread, a thread an earlier test left running did. Attempts: "
            + "; ".join(sorted(set(_STRAY_SPAWN_ATTEMPTS)))
        )


@pytest.fixture(autouse=True)
def _forbid_daemon_spawn(monkeypatch):
    """Fail any unit test that reaches the real ``python -m gaia.daemon`` spawn.

    Callers wrap spawn errors (the email router turns them into a 503), so the
    attempt is also recorded and failed at teardown where nothing can swallow it.
    """
    from gaia.daemon import client

    attempts = []

    def _refuse(*_args, **_kwargs):
        attempts.append(True)
        raise RuntimeError(_DAEMON_SPAWN_MESSAGE)

    monkeypatch.setattr(client, "_spawn_and_wait", _refuse)
    yield
    if attempts:
        pytest.fail(_DAEMON_SPAWN_MESSAGE, pytrace=False)


@pytest.fixture(autouse=True)
def _empty_hub_skill_catalog(monkeypatch):
    """Capture consults the hub catalog; unit tests see an empty one.

    Tests of that check patch ``published_skill_names`` back in themselves.
    """
    from gaia.skills import capture

    monkeypatch.setattr(capture, "published_skill_names", lambda: frozenset())


@pytest.fixture(autouse=True)
def _no_automatic_lemonade_lease(monkeypatch):
    """Keep every LemonadeClient a test builds from leasing Lemonade.

    The lease renews on a background thread for the life of the process, so it
    would call whatever daemon-client mock a later test installs.
    """
    from gaia.llm import lemonade_service

    monkeypatch.setattr(lemonade_service, "_AUTO_LEASED", True)


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "allow_network: opt out of the _block_network socket guard"
    )
    config.addinivalue_line(
        "markers",
        "real_lemonade: keep the caller's LEMONADE_BASE_URL; with "
        "GAIA_TEST_ALLOW_REAL_LEMONADE=1 also let the test spawn or kill a "
        "real Lemonade server",
    )
    config.addinivalue_line(
        "markers",
        "failure_records: save real problem reports (see _no_failure_records)",
    )
    config.addinivalue_line(
        "markers",
        "sidecar_preload: run the relayed turn's model load (see _no_sidecar_preload)",
    )


@pytest.fixture(autouse=True)
def _block_network(request, monkeypatch):
    """Prevent unit tests from making real network connections.

    Opt out with @pytest.mark.allow_network.
    """
    if request.node.get_closest_marker("allow_network"):
        yield
        return

    def _blocked_connect(*args, **kwargs):
        raise ConnectionError(
            "Unit tests must not make real network connections "
            "(mark the test @pytest.mark.allow_network if it uses a local socket)"
        )

    def _blocked_connect_ex(*args, **kwargs):
        return 1

    # Windows has no native socketpair(); asyncio builds its event-loop self
    # pipe over a loopback TCP connect, which the guard would otherwise block.
    real_connect = socket.socket.connect
    real_socketpair = socket.socketpair

    def _unguarded_socketpair(*args, **kwargs):
        socket.socket.connect = real_connect
        try:
            return real_socketpair(*args, **kwargs)
        finally:
            socket.socket.connect = _blocked_connect

    monkeypatch.setattr(socket, "socketpair", _unguarded_socketpair)
    monkeypatch.setattr(socket.socket, "connect", _blocked_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked_connect_ex)
    yield


@pytest.fixture(autouse=True)
def _enable_memory_for_memory_tests(request, monkeypatch):
    """Auto-fixture: clear GAIA_MEMORY_DISABLED for memory test modules.

    Only applies to tests in modules whose filename starts with ``test_memory_``.
    Other tests continue to honour the env var (so non-memory agents init
    cleanly without Lemonade).
    """
    module_path = getattr(request.module, "__file__", "") or ""
    if "test_memory_" in os.path.basename(module_path):
        monkeypatch.delenv("GAIA_MEMORY_DISABLED", raising=False)


@pytest.fixture(autouse=True)
def _fresh_user_turns(monkeypatch):
    """Give each test its own process-wide user-turn count and idle clock.

    A test that fails between starting and finishing a turn would otherwise
    hold every later test's memory extraction.
    """
    memory = sys.modules.get("gaia.agents.base.memory")
    if memory is not None:
        monkeypatch.setattr(memory, "_USER_TURNS", memory._UserTurns())


@pytest.fixture(autouse=True)
def _join_memory_extraction():
    """Finish the memory extraction a test started before the next test runs.

    The worker is a daemon thread; left running it writes into whatever home
    the next test has, under that test's name.
    """
    yield
    memory = sys.modules.get("gaia.agents.base.memory")
    if memory is None:
        return
    stuck = [
        agent
        for agent in memory._extraction_agents()
        if not agent.wait_for_memory_extraction(memory.EXTRACTION_EXIT_WAIT_S)
    ]
    if stuck:
        names = ", ".join(type(agent).__name__ for agent in stuck)
        pytest.fail(
            f"memory extraction still running {memory.EXTRACTION_EXIT_WAIT_S:.0f}s "
            f"after the test ({names}). Release whatever its model call waits on, "
            "then call wait_for_memory_extraction() before the test ends.",
            pytrace=False,
        )


# ── Real Lemonade guard ────────────────────────────────────────────────────
#
# Unit tests build clients aimed at the default port with faked server
# processes. Anything that then reaches a real spawn or kill lands on the
# developer's own Lemonade, so both are refused for the whole session --
# finalizers run after a test's mocks are gone, outside any per-test guard.

_LEMONADE_SERVER_BINARIES = frozenset(
    {
        "lemonadeserver",
        "lemonade-server",
        "lemonade-server-dev",
        "lemond",
        "lemonade-router",
    }
)
_KILL_COMMANDS = frozenset({"taskkill", "kill", "pkill", "killall"})
_UNROUTABLE_LEMONADE_URL = "http://127.0.0.1:1"
_REAL_LEMONADE_OPT_IN_ENV = "GAIA_TEST_ALLOW_REAL_LEMONADE"
_REAL_LEMONADE_MARKERS = ("real_lemonade", "integration", "real_model")
_REAL_LEMONADE_MESSAGE = (
    "Unit test tried to {action}. That is the Lemonade Server on this "
    "machine, not one the test owns. Mock the launch or kill boundary "
    "(subprocess.Popen, gaia.ports.terminate_pid), or mark the test "
    "@pytest.mark.real_lemonade and run it deliberately with "
    f"{_REAL_LEMONADE_OPT_IN_ENV}=1."
)

# Attempts made under the guard: (test running at the time, action).
_REAL_LEMONADE_ATTEMPTS: list = []
_REAL_LEMONADE_ALLOWED = {"current_test": False}


def _program(token) -> str:
    name = os.path.basename(str(token)).lower()
    return name[:-4] if name.endswith(".exe") else name


def _normalized(path) -> str:
    return os.path.normcase(os.path.realpath(str(path)))


# Read once at startup: tests rebind tempfile.tempdir, so the live value can
# point anywhere by the time a fake binary is checked.
_TEST_TEMP_ROOTS = [_normalized(tempfile.gettempdir())]


def _is_test_fixture(path) -> bool:
    """True for a file under a test-owned temp dir: a fake binary a test made."""
    try:
        resolved = _normalized(path)
    except (OSError, ValueError):
        return False
    return any(resolved.startswith(root + os.sep) for root in _TEST_TEMP_ROOTS)


def _lemonade_process_name(pid) -> "str | None":
    """The name of *pid* when it is a real Lemonade server, else None.

    A Lemonade-named fake a test copied into its tmp dir is not real.
    """
    import psutil

    try:
        proc = psutil.Process(int(pid))
        name = proc.name()
        if _program(name) not in _LEMONADE_SERVER_BINARIES:
            return None
        exe = proc.exe()
    except psutil.AccessDenied:
        return name
    except (psutil.Error, ValueError, TypeError, OverflowError):
        return None
    return None if _is_test_fixture(exe) else name


def _real_lemonade_allowed() -> bool:
    """Only a marked test, run with the opt-in env var, and never between tests."""
    return _REAL_LEMONADE_ALLOWED["current_test"]


def _refuse_real_lemonade(action: str) -> None:
    _REAL_LEMONADE_ATTEMPTS.append(
        (os.environ.get("PYTEST_CURRENT_TEST", "between tests"), action)
    )
    raise RuntimeError(_REAL_LEMONADE_MESSAGE.format(action=action))


def _check_command(args) -> None:
    tokens = args.split() if isinstance(args, (str, bytes)) else list(args)
    tokens = [t.decode() if isinstance(t, bytes) else str(t) for t in tokens]
    if not tokens:
        return
    if _program(tokens[0]) in _KILL_COMMANDS:
        for token in tokens[1:]:
            if _program(token) in _LEMONADE_SERVER_BINARIES:
                _refuse_real_lemonade(f"kill Lemonade by name ({' '.join(tokens)})")
            if token.isdigit() and _lemonade_process_name(token):
                _refuse_real_lemonade(
                    f"kill PID {token} ({_lemonade_process_name(token)})"
                )
        return
    for token in tokens:
        if _program(token) in _LEMONADE_SERVER_BINARIES and not (
            os.path.isabs(token) and _is_test_fixture(token)
        ):
            _refuse_real_lemonade(f"start a real Lemonade server ({' '.join(tokens)})")


def _check_kill(pid) -> None:
    name = _lemonade_process_name(pid)
    if name:
        _refuse_real_lemonade(f"kill PID {pid} ({name})")


@pytest.fixture(scope="session", autouse=True)
def _forbid_real_lemonade_all_session(tmp_path_factory):
    """Refuse spawning or killing a real Lemonade for the whole unit session."""
    import subprocess

    import psutil

    # --basetemp can put tmp_path outside the system temp dir.
    _TEST_TEMP_ROOTS.append(_normalized(tmp_path_factory.getbasetemp()))

    real_execute_child = subprocess.Popen._execute_child
    real_kill = os.kill
    real_killpg = getattr(os, "killpg", None)
    real_psutil = {
        name: getattr(psutil.Process, name)
        for name in ("terminate", "kill", "send_signal")
    }

    def execute_child(self, args, *rest, **kwargs):
        if not _real_lemonade_allowed():
            _check_command(args)
        return real_execute_child(self, args, *rest, **kwargs)

    def kill(pid, sig):
        if not _real_lemonade_allowed():
            _check_kill(pid)
        return real_kill(pid, sig)

    def killpg(pgid, sig):
        if not _real_lemonade_allowed():
            _check_kill(pgid)
        return real_killpg(pgid, sig)

    def guard_psutil(name):
        real = real_psutil[name]

        def guarded(self, *args, **kwargs):
            if not _real_lemonade_allowed():
                _check_kill(self.pid)
            return real(self, *args, **kwargs)

        return guarded

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess.Popen, "_execute_child", execute_child)
        mp.setattr(os, "kill", kill)
        if real_killpg is not None:
            mp.setattr(os, "killpg", killpg)
        for name in real_psutil:
            mp.setattr(psutil.Process, name, guard_psutil(name))
        yield
    outside = [a for a in _REAL_LEMONADE_ATTEMPTS if a[0] == "between tests"]
    if outside:
        raise RuntimeError(
            _REAL_LEMONADE_MESSAGE.format(action="reach a real Lemonade")
            + " Code running between tests (a finalizer or a leftover thread) "
            "tried: " + "; ".join(sorted({action for _, action in outside}))
        )


@pytest.fixture(autouse=True)
def _dead_lemonade_address_is_not_a_stopped_server(monkeypatch):
    """A dead Lemonade address in a unit test stands in for a model server the
    test fakes at a higher layer, so the Agent UI must not fail a turn over it.
    A test of that check puts the real probe back itself."""
    import importlib.util

    if importlib.util.find_spec("fastapi") is None:
        yield
        return
    from gaia.ui import _chat_helpers

    monkeypatch.setattr(_chat_helpers, "_stopped_users_server", lambda: None)
    yield


_LEMONADE_ENV_VARS = ("LEMONADE_BASE_URL", "LEMONADE_HOST", "LEMONADE_PORT")
# The caller's values, for the tests that opt in to keeping them.
_CALLER_LEMONADE_ENV: dict = {}


@pytest.fixture(scope="session", autouse=True)
def _unroutable_lemonade_all_session():
    """Aim the whole session at an unroutable Lemonade, without automatic leases.

    Class- and module-scoped fixtures run before any per-test guard; an agent
    built there would otherwise follow GAIA's real Lemonade and ask the daemon
    to start it.
    """
    from gaia.llm import lemonade_service

    _CALLER_LEMONADE_ENV.update({k: os.environ.get(k) for k in _LEMONADE_ENV_VARS})
    with pytest.MonkeyPatch.context() as mp:
        if os.environ.get(_REAL_LEMONADE_OPT_IN_ENV) != "1":
            mp.setenv("LEMONADE_BASE_URL", _UNROUTABLE_LEMONADE_URL)
            mp.delenv("LEMONADE_HOST", raising=False)
            mp.delenv("LEMONADE_PORT", raising=False)
        mp.setattr(lemonade_service, "_AUTO_LEASED", True)
        yield


@pytest.fixture(autouse=True)
def _forbid_real_lemonade(request, monkeypatch):
    """Point unit tests at an unroutable Lemonade, and fail one that reaches a real one.

    A @pytest.mark.real_lemonade (or integration / real_model) test keeps the
    caller's LEMONADE_BASE_URL; it may also spawn or kill a real Lemonade only
    when GAIA_TEST_ALLOW_REAL_LEMONADE=1 is set as well.
    """
    opted_in = any(request.node.get_closest_marker(m) for m in _REAL_LEMONADE_MARKERS)
    if opted_in:
        for name, value in _CALLER_LEMONADE_ENV.items():
            # Undo only what the session fixture planted; a value set since is deliberate.
            planted = _UNROUTABLE_LEMONADE_URL if name == "LEMONADE_BASE_URL" else None
            if os.environ.get(name) != planted:
                continue
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
    elif os.environ.get(_REAL_LEMONADE_OPT_IN_ENV) != "1":
        monkeypatch.setenv("LEMONADE_BASE_URL", _UNROUTABLE_LEMONADE_URL)
        monkeypatch.delenv("LEMONADE_HOST", raising=False)
        monkeypatch.delenv("LEMONADE_PORT", raising=False)
    _REAL_LEMONADE_ALLOWED["current_test"] = (
        opted_in and os.environ.get(_REAL_LEMONADE_OPT_IN_ENV) == "1"
    )
    before = len(_REAL_LEMONADE_ATTEMPTS)
    yield
    _REAL_LEMONADE_ALLOWED["current_test"] = False
    caught = _REAL_LEMONADE_ATTEMPTS[before:]
    if caught:
        pytest.fail(_REAL_LEMONADE_MESSAGE.format(action=caught[0][1]), pytrace=False)


@pytest.fixture
def gaia_owned_lemonade(monkeypatch):
    """Unset the guard's LEMONADE_BASE_URL for a test of GAIA running its own server.

    A set LEMONADE_BASE_URL means "the user's server", which GAIA never starts.
    The spawn/kill guard and the network block stay on.
    """
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
