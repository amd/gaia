# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Root conftest — make the test run exercise THIS checkout.

``gaia`` and the hub agent packages are normally editable-installed. On a
machine with more than one clone or git worktree, that install points at
whichever one ran ``pip install -e`` last — so ``import gaia`` inside another
checkout's tests silently imports someone else's source. The tests pass or fail
against code that is not the code under review, which is worse than either
outcome on its own.

This file runs before collection and puts this repository's own source
directories at the front of ``sys.path``, so the checkout you are sitting in is
the one that gets tested. It also fails the session loudly if a core module
still resolves elsewhere, rather than letting a green run mean nothing.

It also points GAIA's config file, daemon home, TUI home, memory database, log
file, file index and scratchpad at a per-session tmp dir, so no result depends
on the developer's real ~/.gaia, and fails any test that opens a database
inside it. HOME itself points at a tmp dir too, and any write a test tries
into the real ~/.gaia is refused and fails that test.

Set ``GAIA_ALLOW_EXTERNAL_IMPORTS=1`` to opt out — testing an actually-installed
wheel is a legitimate thing to do, it just must not happen by accident.
"""

from __future__ import annotations

import atexit
import functools
import gc
import importlib.util
import os
import shutil
import sqlite3
import sys
import tempfile
import urllib.parse
from pathlib import Path, PureWindowsPath

import pytest

from tests.unit.real_home_guard import (
    TEST_HOME_ENV,
    account_home,
    is_temporary_home,
    is_within,
)

REPO_ROOT = Path(__file__).resolve().parent

# @pytest.mark.quarantine(issue=N, since=...) and its 14-day check.
pytest_plugins = ["tests.quarantine"]


def _source_roots():
    """Directories to shadow with, newest-wins order handled by the caller.

    For a hub agent the importable root is the directory CONTAINING the package
    (``hub/agents/gaia/python``), not the package itself — putting the package
    dir on sys.path makes ``import gaiapy`` miss it entirely.

    A hub agent is included ONLY when its package already resolves somewhere.
    This redirects an existing install to this checkout; it must not *create*
    one. Tests for an agent nobody installed guard themselves with
    ``importorskip``, and forcing those onto the path turns a deliberate skip
    into a wall of failures for dependencies the developer never asked for.
    """
    roots = [REPO_ROOT / "src"]
    for init in sorted(REPO_ROOT.glob("hub/agents/*/python/*/__init__.py")):
        package = init.parent.name
        if importlib.util.find_spec(package) is not None:
            roots.append(init.parent.parent)
    return roots


_SOURCE_ROOTS = _source_roots()

#: Modules whose origin proves which checkout is under test. The hub agents are
#: listed too: they are separately editable-installed, so ``gaia`` can resolve
#: here while ``gaiapy`` quietly comes from another worktree.
_ANCHOR_MODULES = ("gaia", "gaiapy")


def _prepend_source_roots() -> None:
    present = [str(root) for root in _SOURCE_ROOTS if root.is_dir()]
    for entry in reversed(present):
        if entry in sys.path:
            sys.path.remove(entry)
        sys.path.insert(0, entry)

    # Tests that shell out to `python -c "import ..."` get a fresh interpreter
    # that inherits none of the above, so the child would resolve to whatever
    # the editable install points at — or find nothing at all.
    inherited = os.environ.get("PYTHONPATH", "")
    tail = [p for p in inherited.split(os.pathsep) if p and p not in present]
    os.environ["PYTHONPATH"] = os.pathsep.join(present + tail)


def _assert_local(session_warn) -> None:
    """Refuse to report results for a different checkout's source."""
    if os.environ.get("GAIA_ALLOW_EXTERNAL_IMPORTS") == "1":
        return

    strays = []
    for name in _ANCHOR_MODULES:
        try:
            module = __import__(name)
        except ImportError:
            continue
        origin = Path(getattr(module, "__file__", "") or "").resolve()
        if origin and REPO_ROOT not in origin.parents:
            strays.append(f"{name} -> {origin}")

    if strays:
        session_warn(
            "These modules resolved OUTSIDE this checkout, so the tests would "
            "not be testing this branch:\n  "
            + "\n  ".join(strays)
            + f"\n\nThis checkout: {REPO_ROOT}\n"
            "Usually an editable install pointing at another clone or git "
            "worktree. Re-run `uv pip install -e .` from here, or set "
            "GAIA_ALLOW_EXTERNAL_IMPORTS=1 if you really mean to test the "
            "installed package."
        )


#: State a test must never read from the developer's real ~/.gaia, each pointed
#: at a per-session tmp dir unless the caller already set it. config.json's
#: ``default_model`` made results depend on the machine.
#:
#: GAIA_HOME (and the GAIA_CONFIG_DIR env var) are deliberately not set: they
#: outrank both ways tests already move GAIA's tree (setting GAIA_CONFIG_DIR,
#: patching ``Path.home``), so a session value would silently override them.
_STATE_ENV = {
    "GAIA_CONFIG_FILE": ("config", "config.json"),
    "GAIA_DAEMON_HOME": ("daemon-home",),
    "GAIA_MEMORY_DB": ("memory", "memory.db"),
    # Cloud calls record model availability here.
    "GAIA_GATEWAY_FILE": ("gateway", "gateway.json"),
    # The network policy: a developer's own "Local only" must not change results.
    "GAIA_POLICY_FILE": ("policy", "policy.json"),
    # "Always allow" answers kept for every chat.
    "GAIA_ALWAYS_ALLOW_FILE": ("always-allow", "always_allow.json"),
    # The stdio agent writes each session's chat history under it.
    "GAIA_TUI_HOME": ("tui",),
    # Opened when gaia is first imported, so it must be set before that.
    "GAIA_LOG_FILE": ("logs", "gaia.log"),
}
#: The _STATE_ENV entries that name a directory rather than a file.
_STATE_DIRS = {"GAIA_DAEMON_HOME", "GAIA_TUI_HOME"}
_STATE_ROOT = Path(tempfile.mkdtemp(prefix="gaia-test-state-"))
atexit.register(shutil.rmtree, _STATE_ROOT, ignore_errors=True)
#: Names this conftest set, so a pytest-xdist worker can tell them from the
#: caller's own: it inherits the controller's environment.
_STATE_SET_BY_CONFTEST = "_GAIA_TEST_STATE_SET_BY_CONFTEST"


def _isolate_gaia_state() -> None:
    # Module level, not a fixture: gaia.config reads GAIA_CONFIG_FILE at import,
    # which can happen before any fixture runs.
    inherited = set()
    if os.environ.get("PYTEST_XDIST_WORKER"):
        # Otherwise every worker shares the controller's config and memory DB.
        inherited = set(os.environ.get(_STATE_SET_BY_CONFTEST, "").split(","))
    ours = []
    for name, parts in _STATE_ENV.items():
        if os.environ.get(name) and name not in inherited:
            continue
        path = _STATE_ROOT.joinpath(*parts)
        (path if name in _STATE_DIRS else path.parent).mkdir(
            parents=True, exist_ok=True
        )
        os.environ[name] = str(path)
        ours.append(name)
    os.environ[_STATE_SET_BY_CONFTEST] = ",".join(ours)
    # A test must never run the real npm install and build of the web UI.
    os.environ.setdefault("GAIA_SKIP_WEBUI_BUILD", "1")


def _isolate_config_dir() -> None:
    """Point ``gaia.config.GAIA_CONFIG_DIR`` (sessions, SD images) at the tmp dir."""
    if os.environ.get("GAIA_CONFIG_DIR"):
        return
    from gaia import config

    config.GAIA_CONFIG_DIR = Path(os.environ["GAIA_CONFIG_FILE"]).parent


def _keep_ssl_unpatched() -> None:
    """Tests that call an entry point must not swap ``ssl.SSLContext`` for the
    rest of the session; tests/unit/test_tls_trust_store.py covers injection."""
    if importlib.util.find_spec("gaia.tls") is None:  # an older installed wheel
        return
    from gaia import tls

    tls._injected = True


#: Ties every daemon a test starts, directly or through a ``gaia`` subprocess,
#: to this pytest process: it exits once this process is gone, even when the
#: run is killed before any teardown runs. Mirrors gaia.daemon.lifetime.
_EXIT_WITH_PID_ENV = "GAIA_DAEMON_EXIT_WITH_PID"

#: The developer's real home, read before this file points HOME at a tmp dir
#: (_isolate_user_home) or any test patches ``Path.home``. A pytest-xdist worker
#: inherits the tmp HOME, so it reads the real one from the controller.
_REAL_HOME_ENV = "_GAIA_TEST_REAL_HOME"


def _account_home() -> Path:
    """The OS account's home, never a HOME or USERPROFILE a caller set by hand.

    Where the OS won't say (no Windows logon profile key), the run's own home:
    the guards then treat it as the real one, as they always have.
    """
    return account_home() or Path.home()


_REAL_USER_HOME = Path(os.environ.get(_REAL_HOME_ENV) or _account_home())
_REAL_GAIA_HOME = _REAL_USER_HOME / ".gaia"
#: A run started with a temporary ``HOME`` has no developer install to protect:
#: its ``<HOME>/.gaia`` is a test folder, not the person's.
_REAL_HOME_IS_TEMPORARY = is_temporary_home(_REAL_GAIA_HOME.parent)
#: Under a temporary ``HOME``, the account's own home; ``None`` if unknown.
_ACCOUNT_HOME = account_home() if _REAL_HOME_IS_TEMPORARY else None

#: Bound before any test patches ``os.path.realpath``: a test that breaks it
#: must not break the guards, which coverage also reaches via sqlite3.connect.
_REALPATH = os.path.realpath

_REAL_HOME_MESSAGE = (
    "This test would {action} the GAIA in your real home, {home}: {harm} "
    "Point it at a tmp folder instead: set GAIA_HOME (a daemon also needs "
    "GAIA_DAEMON_HOME) with monkeypatch.setenv, or use the mock_home fixture. "
    "{hint}"
)
_LEMONADE_HARM = (
    "it would start, stop or unload the Lemonade Server your own GAIA is using."
)
_LEMONADE_HINT = (
    "A test that only needs a model server tries to start one when yours is "
    "stopped: start it first with `gaia daemon start`."
)
_DB_HARM = "it would read or write your own chats, file index or scratchpad."
_DB_HINT = "A database a test opens itself belongs under tmp_path."


def _is_real_gaia_home(path: Path) -> bool:
    if _REAL_HOME_IS_TEMPORARY:
        # The run's own home is a test folder, but the person's real GAIA state
        # is still their own, and stays protected however they got there.
        if _ACCOUNT_HOME is None:
            # Cannot identify the real account home: refuse rather than allow.
            return True
        try:
            return is_within(path, _ACCOUNT_HOME / ".gaia")
        except (OSError, ValueError):
            # Cannot verify the path (e.g. realpath broken): refuse rather than
            # allow a write into the protected home.
            return True
    real = os.path.normcase(_REALPATH(_REAL_GAIA_HOME))
    candidate = os.path.normcase(_REALPATH(path))
    return candidate == real or candidate.startswith(real + os.sep)


def _child_gaia_home(env) -> Path:
    """The GAIA home a process started with *env* resolves (see gaia_home())."""
    override = env.get("GAIA_HOME", "").strip()
    if override:
        return Path(os.path.expandvars(os.path.expanduser(override)))
    user_home = env.get("USERPROFILE" if os.name == "nt" else "HOME")
    return (Path(user_home) if user_home else _REAL_GAIA_HOME.parent) / ".gaia"


def _isolate_user_home() -> None:
    """Point HOME at a per-session tmp dir, so no test or child process writes ~/.gaia.

    GAIA builds many paths from ``Path.home()`` rather than ``gaia_home()``, and a
    ``gaia`` subprocess inherits HOME, so naming each state file (_STATE_ENV)
    can't cover them all. Git's own config is copied in, so tests that commit
    behave as they would in the real home. The real SD lane keeps its home.
    """
    if os.environ.get("GAIA_REQUIRE_SD") == "1" or os.environ.get(_REAL_HOME_ENV):
        return
    # Outside the temp dir: GAIA treats paths under it as temporary, and a real
    # home never is.
    if os.name == "nt":
        cache = Path(
            os.environ.get("LOCALAPPDATA") or _REAL_USER_HOME / "AppData" / "Local"
        )
    elif sys.platform == "darwin":
        cache = _REAL_USER_HOME / "Library" / "Caches"
    else:
        cache = Path(os.environ.get("XDG_CACHE_HOME") or _REAL_USER_HOME / ".cache")
    (cache / "gaia-test-homes").mkdir(parents=True, exist_ok=True)
    # matplotlib rebuilds its ~15-30 s font cache in a fresh HOME; a persistent
    # one beside the homes (never inside one) survives the atexit rmtree.
    if not os.environ.get("MPLCONFIGDIR"):
        mpl_cache = cache / "gaia-test-matplotlib"
        mpl_cache.mkdir(parents=True, exist_ok=True)
        os.environ["MPLCONFIGDIR"] = str(mpl_cache)
    # Playwright looks for its browsers under the home's cache; keep the real ones.
    browsers = cache / "ms-playwright"
    if not os.environ.get("PLAYWRIGHT_BROWSERS_PATH") and browsers.is_dir():
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers)
    home = Path(
        _REALPATH(tempfile.mkdtemp(prefix="home-", dir=cache / "gaia-test-homes"))
    )
    atexit.register(shutil.rmtree, home, ignore_errors=True)
    for config in (Path(".gitconfig"), Path(".config", "git", "config")):
        if (_REAL_USER_HOME / config).is_file():
            (home / config).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(_REAL_USER_HOME / config, home / config)
    os.environ[_REAL_HOME_ENV] = str(_REAL_USER_HOME)
    os.environ[TEST_HOME_ENV] = str(home)
    os.environ["HOME"] = str(home)
    if os.name == "nt":
        os.environ["USERPROFILE"] = str(home)


#: Writes into the real ~/.gaia this process tried, as (test, event, path).
_REAL_HOME_WRITES: list = []
_WRITE_EVENTS = frozenset(
    {"open", "os.mkdir", "os.rename", "os.replace", "os.remove", "os.rmdir"}
    | {"os.symlink", "os.link", "os.truncate", "shutil.rmtree", "shutil.move"}
)
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


def _refuse_real_home_writes() -> None:
    """Refuse, and fail the test for, any in-process write into the real ~/.gaia.

    The tmp HOME covers code that asks for the home at run time; this catches a
    path computed before it, or spelled out, which would reach the developer's
    own chats, settings and connectors.
    """
    real = os.path.normcase(os.path.abspath(_REAL_GAIA_HOME))
    roots = {real, os.path.normcase(_REALPATH(real))}

    def inside(path) -> bool:
        if isinstance(path, int) or path is None:
            return False
        try:
            path = os.path.normcase(os.path.abspath(os.fsdecode(path)))
        except (TypeError, ValueError):
            return False
        return any(path == root or path.startswith(root + os.sep) for root in roots)

    def hook(event, args):
        if event not in _WRITE_EVENTS:
            return
        if event == "open":
            path, mode, flags = args
            writes = (
                any(c in mode for c in "wax+")
                if isinstance(mode, str)
                else bool(flags & _WRITE_FLAGS)
            )
            paths = (path,) if writes else ()
        elif event in {"os.symlink", "os.link"}:
            # (target, new link): only the link is written.
            paths = args[1:2]
        else:
            paths = (
                args[:2]
                if event in {"os.rename", "os.replace", "shutil.move"}
                else args[:1]
            )
        for target in paths:
            if inside(target):
                test = os.environ.get("PYTEST_CURRENT_TEST", "outside any test")
                _REAL_HOME_WRITES.append((test, event, os.fsdecode(target)))
                raise PermissionError(
                    f"{event} {os.fsdecode(target)}: tests must not write the real "
                    f"GAIA home {_REAL_GAIA_HOME}. Use tmp_path, or set GAIA_HOME "
                    "with monkeypatch.setenv."
                )

    sys.addaudithook(hook)


_prepend_source_roots()
_isolate_user_home()
if os.environ.get("GAIA_REQUIRE_SD") != "1":
    _refuse_real_home_writes()
_isolate_gaia_state()
os.environ[_EXIT_WITH_PID_ENV] = str(os.getpid())
# Automatic features follow installed RAM; a small CI runner would test Light.
os.environ.setdefault("GAIA_HARNESS_RAM_GB", "64")


@pytest.fixture(autouse=True)
def _no_real_gaia_home_writes():
    """Fail a test that tried to write the real ~/.gaia, even if its code caught the error."""
    before = len(_REAL_HOME_WRITES)
    yield
    tried = _REAL_HOME_WRITES[before:]
    if tried:
        listed = "; ".join(f"{event} {path}" for _test, event, path in tried[:5])
        pytest.fail(
            f"this test tried to write the real GAIA home {_REAL_GAIA_HOME} "
            f"({listed}). Use tmp_path, or set GAIA_HOME with monkeypatch.setenv.",
            pytrace=False,
        )


def pytest_sessionfinish(session, exitstatus):  # noqa: D103 — pytest hook
    if not _REAL_HOME_WRITES:
        return
    print(
        f"\nWrites into the real GAIA home {_REAL_GAIA_HOME}, refused:", file=sys.stderr
    )
    for test, event, path in _REAL_HOME_WRITES:
        print(f"  {test}: {event} {path}", file=sys.stderr)
    if session.exitstatus == 0:
        session.exitstatus = 1


def pytest_sessionstart(session):  # noqa: D103 — pytest hook
    def _fail(message: str) -> None:
        raise RuntimeError(message)

    _assert_local(_fail)
    _isolate_config_dir()
    _keep_ssl_unpatched()


def _restore_tool_registry():
    """Undo every ``@tool`` registration made while the caller was active.

    ``_TOOL_REGISTRY`` is process-global and agents snapshot all of it, so a
    tool one test registers shows up in every agent built after it.
    """
    from gaia.agents.base.tools import _TOOL_REGISTRY

    saved = dict(_TOOL_REGISTRY)
    yield
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(saved)


# Module scope also catches class- and module-scoped fixtures that build agents,
# which set up before (and outside) the per-test restore.
@pytest.fixture(scope="module", autouse=True)
def _isolate_tool_registry_per_module():
    yield from _restore_tool_registry()


@pytest.fixture(scope="module", autouse=True)
def _collect_only_this_modules_objects():
    """Keep the suite's own objects out of the garbage collections a test causes.

    A full collection scans millions of objects held for the 65,000 collected
    tests and stops every thread for seconds, which no timing test survives.
    """
    gc.collect()
    gc.freeze()


@pytest.fixture(autouse=True)
def _isolate_tool_registry_per_test():
    yield from _restore_tool_registry()


def pytest_configure(config):  # noqa: D103 — pytest hook
    config.addinivalue_line(
        "markers",
        "embedded_start: let LemonadeManager.start_embedded_if_stopped run "
        "(its own dependencies must be mocked)",
    )
    config.addinivalue_line(
        "markers",
        "npu_host_probe: let gaia.llm.npu_linux read this machine's NPU setup",
    )
    config.addinivalue_line(
        "markers",
        "speech_platform_gate: judge whether GAIA offers its voice by this "
        "machine's real platform",
    )
    config.addinivalue_line(
        "markers",
        "real_path_refresh: let gaia.program_lookup read PATH from the registry "
        "or the login shell (its sources must be mocked)",
    )
    config.addinivalue_line(
        "markers",
        "real_default_flagship: an unset flagship_agent follows this PC's "
        "platform (gaiacpp where a release builds it) instead of gaiapy",
    )
    config.addinivalue_line(
        "markers",
        "real_build_origin: let gaiacpp_fetch see that GAIA runs from this "
        "checkout, and look for a gaiacpp built in its cpp/",
    )


@pytest.fixture(scope="session", autouse=True)
def _no_spinner_clear_wait():
    """Skip the terminal spinner's 0.15 s clear wait; no test reads a terminal.

    Every agent step stops and restarts the spinner, so the real wait added
    about a second to each test that ran the agent loop.
    """
    from gaia.agents.base.console import AgentConsole

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(AgentConsole, "progress_clear_s", 0.0)
        yield


@pytest.fixture(scope="session", autouse=True)
def _fast_server_shutdown():
    """Make a stand-in HTTP server stop in milliseconds instead of half a second.

    ``serve_forever`` checks for ``shutdown()`` every 0.5 s by default, so every
    test fixture that ran a fake server paid that at teardown.
    """
    import socketserver

    real = socketserver.BaseServer.serve_forever

    def serve_forever(self, poll_interval: float = 0.01) -> None:
        real(self, poll_interval)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(socketserver.BaseServer, "serve_forever", serve_forever)
        yield


_REAL_DEFAULT_HARNESS = {}


@pytest.fixture(scope="session", autouse=True)
def _fixed_default_flagship_session():
    """Run an unset ``flagship_agent`` as gaiapy on every runner.

    The real default depends on the runner's platform (gaiacpp where a release
    builds it, else gaiapy), so without this a test's agent would change with
    the CI machine. Session-wide, so module- and session-scoped fixtures that
    start a sidecar see the pin too. Tests of the default opt out with
    ``@pytest.mark.real_default_flagship`` and pin the platform themselves.
    """
    import gaia.harnesses

    _REAL_DEFAULT_HARNESS["fn"] = gaia.harnesses.default_harness
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            gaia.harnesses, "default_harness", lambda platform_key=None: "gaiapy"
        )
        yield


@pytest.fixture(autouse=True)
def _fixed_default_flagship(request, monkeypatch):
    """Give ``real_default_flagship`` tests the real default back."""
    if not request.node.get_closest_marker("real_default_flagship"):
        return
    import gaia.harnesses

    monkeypatch.setattr(gaia.harnesses, "default_harness", _REAL_DEFAULT_HARNESS["fn"])


_REAL_BUILD_ORIGIN = {}


@pytest.fixture(scope="session", autouse=True)
def _released_build_origin_session():
    """Run every test as a released GAIA, whatever checkout it runs from.

    The tests always run from a checkout, which has no gaiacpp download and
    may hold the developer's own cpp/ build; without this, whether gaiacpp is
    downloaded, found or the default would follow the machine. Tests of a
    custom build opt out with ``@pytest.mark.real_build_origin``.
    """
    from gaia.daemon.sidecars import fetch, gaiacpp_fetch

    _REAL_BUILD_ORIGIN.update(
        runs_from_source=gaiacpp_fetch.runs_from_source,
        checkout_native_flagships=fetch.checkout_native_flagships,
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(gaiacpp_fetch, "runs_from_source", lambda: False)
        mp.setattr(fetch, "checkout_native_flagships", lambda: [])
        yield


@pytest.fixture(autouse=True)
def _released_build_origin(request, monkeypatch):
    """Give ``real_build_origin`` tests the real checkout detection back."""
    if not request.node.get_closest_marker("real_build_origin"):
        return
    from gaia.daemon.sidecars import fetch, gaiacpp_fetch

    monkeypatch.setattr(
        gaiacpp_fetch, "runs_from_source", _REAL_BUILD_ORIGIN["runs_from_source"]
    )
    monkeypatch.setattr(
        fetch,
        "checkout_native_flagships",
        _REAL_BUILD_ORIGIN["checkout_native_flagships"],
    )


_REAL_START_EMBEDDED = {}


@pytest.fixture(scope="session", autouse=True)
def _no_embedded_lemonade_start():
    """Keep ensure_ready() from starting a daemon for GAIA's own Lemonade.

    Building an agent runs ensure_ready(), and on a machine where ``gaia init``
    installed GAIA's server it would spawn a daemon that owns the real
    ~/.gaia server: the source of the daemons test runs left behind (#5293).
    Session scope also covers class- and module-scoped fixtures that build
    agents. Opt a test out with @pytest.mark.embedded_start.
    """
    from gaia.llm.lemonade_manager import LemonadeManager

    _REAL_START_EMBEDDED["method"] = LemonadeManager.__dict__[
        "start_embedded_if_stopped"
    ]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            LemonadeManager,
            "start_embedded_if_stopped",
            classmethod(lambda cls: False),
        )
        yield


#: Tests point Lemonade at port 9 (discard) to mean "no server here".
_DEAD_PORT = 9
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


@pytest.fixture(scope="session", autouse=True)
def _dead_port_refuses_at_once():
    """Refuse a connection to the dead test port at once, as Linux does.

    Windows retries a refused connect for about two seconds, so a test that
    reaches the dead port many times took most of a minute there.
    """
    if sys.platform != "win32":
        yield
        return
    from urllib3.util import connection

    real = connection.create_connection

    def create_connection(address, *args, **kwargs):
        host, port = address[0], address[1]
        if port == _DEAD_PORT and host in _LOCAL_HOSTS:
            raise ConnectionRefusedError(10061, f"nothing listens on {host}:{port}")
        return real(address, *args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(connection, "create_connection", create_connection)
        yield


@pytest.fixture(autouse=True)
def _allow_embedded_start(request, monkeypatch):
    if not request.node.get_closest_marker("embedded_start"):
        return
    from gaia.llm.lemonade_manager import LemonadeManager

    monkeypatch.setattr(
        LemonadeManager, "start_embedded_if_stopped", _REAL_START_EMBEDDED["method"]
    )


@pytest.fixture(scope="session", autouse=True)
def _isolate_embedded_lemonade_paths():
    """Keep ordinary tests off the caller's embedded Lemonade state.

    The real SD integration lane opts in with ``GAIA_REQUIRE_SD=1`` after
    ``gaia init --profile sd`` has started a server in the test process's
    normal GAIA home. Its subprocess-created state must remain visible to the
    client; all ordinary unit/integration runs still use the throwaway root.
    """
    if os.environ.get("GAIA_REQUIRE_SD") == "1":
        yield
        return

    # The remaining body is the ordinary test isolation path. The import-time
    # state path and the Path.home fallback both need the same sandbox.
    from gaia.llm import lemonade_client, lemonade_embedded

    original_gaia_home = lemonade_embedded.gaia_home
    real_user_home = Path.home().resolve()
    state_path = _STATE_ROOT / "lemonade" / "state.json"

    def isolated_gaia_home() -> Path:
        """Preserve explicit env and tests that temporarily fake Path.home."""
        if os.environ.get("GAIA_HOME", "").strip():
            return original_gaia_home()
        if Path.home().resolve() != real_user_home:
            return original_gaia_home()
        return _STATE_ROOT

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(lemonade_client, "EMBEDDED_LEMONADE_STATE", state_path)
        mp.setattr(lemonade_embedded, "gaia_home", isolated_gaia_home)
        yield


@pytest.fixture(autouse=True)
def _reset_isolated_embedded_lemonade_state():
    """Give tests without ``GAIA_HOME`` a fresh fallback state directory."""
    real_rmtree = shutil.rmtree
    if not os.environ.get("GAIA_HOME", "").strip():
        real_rmtree(_STATE_ROOT / "lemonade", ignore_errors=True)
    yield
    if not os.environ.get("GAIA_HOME", "").strip():
        real_rmtree(_STATE_ROOT / "lemonade", ignore_errors=True)


#: EmbeddedLemonade methods that act on a server; none may reach the real home.
_EMBEDDED_ACTIONS = (
    "install",
    "install_backend",
    "claim",
    "start",
    "stop",
    "unload_models",
    "uninstall",
)


_REAL_WHICH = shutil.which


@pytest.fixture(autouse=True)
def _no_npu_host_probe(request, monkeypatch):
    """Judge an NPU in a ``/system-info`` payload by the payload alone.

    On a Linux runner the real checks would read that machine's sysfs, which
    has no NPU, and turn every test NPU into one that isn't set up. Opt a test
    in with @pytest.mark.npu_host_probe.
    """
    from gaia.llm import npu_linux

    npu_linux.forget()
    if request.node.get_closest_marker("npu_host_probe"):
        return
    monkeypatch.setattr(npu_linux, "problems", lambda: [])


_REAL_CURRENT_PLATFORM = {}


@pytest.fixture(scope="session", autouse=True)
def _speech_offered_on_any_platform():
    """Run speech tests as on a platform where GAIA offers its voice.

    Otherwise every read-aloud and dictation test fails on a Mac, where the
    voice is withheld. Session scope also covers module-scoped fixtures that
    build agents. Opt a test in to the real platform with
    @pytest.mark.speech_platform_gate.
    """
    import gaia.config

    _REAL_CURRENT_PLATFORM["function"] = gaia.config._current_platform
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(gaia.config, "_current_platform", lambda: "linux")
        yield


@pytest.fixture(autouse=True)
def _real_speech_platform(request, monkeypatch):
    if not request.node.get_closest_marker("speech_platform_gate"):
        return
    import gaia.config

    monkeypatch.setattr(
        gaia.config, "_current_platform", _REAL_CURRENT_PLATFORM["function"]
    )


@pytest.fixture(autouse=True)
def _no_real_path_refresh(request, monkeypatch):
    """Keep a program a test hides from ``PATH`` hidden.

    A lookup that misses re-reads ``PATH`` from the registry, which on a
    developer's PC would put the real git or gh back and flip the test. Opt a
    test in with @pytest.mark.real_path_refresh.
    """
    if request.node.get_closest_marker("real_path_refresh"):
        return
    from gaia import program_lookup

    monkeypatch.setattr(program_lookup, "refresh_path", lambda after_install=False: [])


@pytest.fixture(autouse=True)
def _no_real_claude_login(monkeypatch):
    """Hide the developer's real ``claude`` CLI and login from credential choice.

    CI has no ``claude``, so by default no test sees one and no login. A test
    that stubs ``shutil.which`` sees its stub; one that needs a login uses the
    ``claude_login`` fixture.
    """
    from gaia.eval import claude_credential

    monkeypatch.setattr(
        claude_credential,
        "_claude_bin",
        lambda: None if shutil.which is _REAL_WHICH else shutil.which("claude"),
    )
    monkeypatch.setattr(
        claude_credential,
        "_auth_status",
        lambda _bin, _env: {"loggedIn": False, "authMethod": "none"},
    )
    monkeypatch.setattr(claude_credential, "_login_cache", {})
    monkeypatch.setattr(claude_credential, "_announced", set())


@pytest.fixture
def claude_login(monkeypatch):
    """A ``claude`` CLI on PATH, logged in to a subscription."""
    from gaia.eval import claude_credential

    def which(name, *args, **kwargs):
        if name == "claude":
            return "/usr/bin/claude"
        return _REAL_WHICH(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setattr(
        claude_credential,
        "_auth_status",
        lambda _bin, _env: {"loggedIn": True, "authMethod": "claude.ai"},
    )
    return "/usr/bin/claude"


@pytest.fixture(scope="session", autouse=True)
def _guard_real_gaia_home():
    """Fail a test that would act on the developer's real ``~/.gaia`` Lemonade.

    Covers both ways a test reaches it: an ``EmbeddedLemonade`` built on the
    real home, and a daemon spawned without ``GAIA_HOME`` -- that daemon owns,
    and on shutdown stops, the real home's server.
    """
    from gaia.daemon import client
    from gaia.daemon import paths as daemon_paths
    from gaia.llm import lemonade_service
    from gaia.llm.lemonade_embedded import EmbeddedLemonade

    def _guard_method(name, real):
        def guarded(self, *args, **kwargs):
            if _is_real_gaia_home(self.root):
                pytest.fail(
                    _REAL_HOME_MESSAGE.format(
                        action=f"EmbeddedLemonade.{name}()",
                        home=_REAL_GAIA_HOME,
                        harm=_LEMONADE_HARM,
                        hint=_LEMONADE_HINT,
                    ),
                    pytrace=False,
                )
            return real(self, *args, **kwargs)

        return guarded

    real_spawn = client._spawn_and_wait
    real_post_start = lemonade_service._post_start

    def guarded_post_start(*args, **kwargs):
        daemon_home = daemon_paths.host_dir()
        if _is_real_gaia_home(daemon_home):
            pytest.fail(
                _REAL_HOME_MESSAGE.format(
                    action="ask the daemon in",
                    home=daemon_home,
                    harm=_LEMONADE_HARM,
                    hint=_LEMONADE_HINT,
                ),
                pytrace=False,
            )
        return real_post_start(*args, **kwargs)

    from gaia.automations import files as automation_files

    real_write_json = automation_files.write_json

    def guarded_write_json(path, data):
        # A daemon's clock runs the automations pass on every poll.
        if _is_real_gaia_home(path):
            pytest.fail(
                _REAL_HOME_MESSAGE.format(
                    action=f"write {Path(path).name} in",
                    home=_REAL_GAIA_HOME,
                    harm="it would take, queue or drop your own reminders.",
                    hint="Set GAIA_CONFIG_DIR or GAIA_HOME to tmp_path.",
                ),
                pytrace=False,
            )
        return real_write_json(path, data)

    def guarded_spawn(*args, **kwargs):
        home = _child_gaia_home(os.environ)
        if _is_real_gaia_home(home):
            pytest.fail(
                _REAL_HOME_MESSAGE.format(
                    action="start a daemon for",
                    home=home,
                    harm=_LEMONADE_HARM,
                    hint=_LEMONADE_HINT,
                ),
                pytrace=False,
            )
        return real_spawn(*args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        for name in _EMBEDDED_ACTIONS:
            mp.setattr(
                EmbeddedLemonade,
                name,
                _guard_method(name, getattr(EmbeddedLemonade, name)),
            )
        mp.setattr(client, "_spawn_and_wait", guarded_spawn)
        mp.setattr(lemonade_service, "_post_start", guarded_post_start)
        # sqlite3.dbapi2 is the module SQLAlchemy and other drivers bind.
        for module in (sqlite3, sqlite3.dbapi2):
            mp.setattr(module, "connect", _guard_connect(module.connect))
        mp.setattr(automation_files, "write_json", guarded_write_json)
        yield


_DEFAULT_LEMONADE_PORT = 13305
_LOOPBACK_HOSTS = {"localhost", "::1", "0:0:0:0:0:0:0:1"}


def _is_loopback(host) -> bool:
    return isinstance(host, str) and (
        host.lower() in _LOOPBACK_HOSTS or host.startswith("127.")
    )


def _redirected_lemonade_url() -> str | None:
    """LEMONADE_BASE_URL when it points away from a local Lemonade on 13305."""
    base_url = os.environ.get("LEMONADE_BASE_URL", "").strip()
    if not base_url:
        return None
    parsed = urllib.parse.urlsplit(base_url)
    if _is_loopback(parsed.hostname) and parsed.port == _DEFAULT_LEMONADE_PORT:
        return None
    return base_url


@pytest.fixture(scope="session", autouse=True)
def _guard_default_lemonade_port():
    """Fail a test that reaches local 13305 while LEMONADE_BASE_URL says otherwise.

    Covers sockets opened in this process (requests, urllib, httpx sync); a
    subprocess or a Windows proactor event loop is not seen.
    """
    redirected = _redirected_lemonade_url()
    if redirected is None:
        yield
        return

    import socket

    def _check(address):
        if (
            isinstance(address, tuple)
            and len(address) >= 2
            and address[1] == _DEFAULT_LEMONADE_PORT
            and _is_loopback(address[0])
        ):
            pytest.fail(
                f"This test connected to {address[0]}:{_DEFAULT_LEMONADE_PORT}, "
                f"but LEMONADE_BASE_URL={redirected} points tests elsewhere: it "
                "would reach, and could load models on, the real Lemonade on "
                "this machine. Resolve the address from LEMONADE_BASE_URL "
                "(gaia.llm.lemonade_client._get_lemonade_config) instead of "
                "hard-coding the default port.",
                pytrace=False,
            )

    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def guarded_connect(self, address):
        _check(address)
        return real_connect(self, address)

    def guarded_connect_ex(self, address):
        _check(address)
        return real_connect_ex(self, address)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(socket.socket, "connect", guarded_connect)
        mp.setattr(socket.socket, "connect_ex", guarded_connect_ex)
        yield


def _changes_installed_software(args) -> bool:
    """Whether *args* installs or removes a program on this machine."""
    if isinstance(args, (str, bytes, os.PathLike)):
        words = os.fsdecode(args).split()
    else:
        words = [os.fsdecode(a) for a in args]
    # PureWindowsPath splits on both separators, on every platform.
    names = [
        PureWindowsPath(w.strip('"')).name.lower().removesuffix(".exe") for w in words
    ]
    if names and names[0] in ("sudo", "pkexec"):
        names = names[1:]
        while names and names[0].startswith("-"):
            names = names[1:]
    if not names:
        return False
    if names[0] == "msiexec":
        return True
    changes = {"install", "remove", "purge", "-i", "-r", "-p"}
    changes |= {"--install", "--remove", "--purge"}
    return (
        names[0] in ("apt", "apt-get", "dpkg", "dnf")
        and any("lemonade" in n for n in names)
        and not changes.isdisjoint(names)
    )


@pytest.fixture(scope="session", autouse=True)
def _no_real_software_changes():
    """Fail a test that would install or remove a program on this machine."""
    import subprocess

    real_init = subprocess.Popen.__init__

    @functools.wraps(real_init)
    def guarded(self, args, *rest, **kwargs):
        if _changes_installed_software(args):
            self.returncode = 1  # __del__ reads it on the never-started object
            self._child_created = False
            pytest.fail(
                f"This test would run {args!r} for real, which can install or "
                "remove software on this machine. Mock the subprocess call where "
                "the code under test looks it up.",
                pytrace=False,
            )
        return real_init(self, args, *rest, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess.Popen, "__init__", guarded)
        yield


def _sqlite_target(database, uri: bool) -> Path | None:
    """The file a ``sqlite3.connect`` call opens, or None for an in-memory DB."""
    if isinstance(database, int):
        return None
    target = os.fsdecode(database)
    if uri and target.startswith("file:"):
        parsed = urllib.parse.urlsplit(target)
        target = urllib.parse.unquote(parsed.path)
        # file:///C:/x is a Windows URI for C:/x.
        if os.name == "nt" and target.startswith("/") and target[2:3] == ":":
            target = target[1:]
    if target in ("", ":memory:"):
        return None
    return Path(target).expanduser()


def _guard_connect(real_connect):
    """Fail a test that opens a SQLite database in the real ``~/.gaia``."""

    @functools.wraps(real_connect)
    def guarded(database, *args, **kwargs):
        # uri is sqlite3.connect's eighth positional parameter.
        uri = kwargs["uri"] if "uri" in kwargs else len(args) > 6 and args[6]
        target = _sqlite_target(database, bool(uri))
        if target is not None and _is_real_gaia_home(target):
            pytest.fail(
                _REAL_HOME_MESSAGE.format(
                    action=f"open {target.name} in",
                    home=_REAL_GAIA_HOME,
                    harm=_DB_HARM,
                    hint=_DB_HINT,
                ),
                pytrace=False,
            )
        return real_connect(database, *args, **kwargs)

    return guarded


#: Where a database whose default lives in ``~/.gaia`` goes for this session.
#: Per process, so pytest-xdist workers never share one.
_TEST_GAIA_HOME = _STATE_ROOT / "gaia-home"


def _off_real_home(path: Path) -> Path:
    """*path* moved from the real ``~/.gaia`` into ``_TEST_GAIA_HOME``."""
    if not _is_real_gaia_home(path):
        return path
    relative = Path(_REALPATH(path)).relative_to(_REALPATH(_REAL_GAIA_HOME))
    return _TEST_GAIA_HOME / relative


@pytest.fixture(scope="session", autouse=True)
def _redirect_default_databases():
    """Open the file index and scratchpad stores under ``_TEST_GAIA_HOME``, not ``~/.gaia``.

    Both default to ``gaia_home()``, and GAIA_HOME stays unset (see
    _STATE_ENV). ``ChatAgentConfig`` passes that same default in explicitly, so
    the constructor's ``db_path`` is redirected as well as its default.
    """
    from gaia.config import gaia_home
    from gaia.filesystem import index
    from gaia.scratchpad import service

    def redirected_home():
        return _off_real_home(gaia_home())

    def redirect_init(real_init):
        @functools.wraps(real_init)
        def init(self, db_path=None):
            if db_path:
                db_path = str(_off_real_home(Path(db_path).expanduser()))
            return real_init(self, db_path)

        return init

    with pytest.MonkeyPatch.context() as mp:
        for module, cls in (
            (index, index.FileSystemIndexService),
            (service, service.ScratchpadService),
        ):
            mp.setattr(module, "gaia_home", redirected_home)
            mp.setattr(cls, "__init__", redirect_init(cls.__init__))
        yield


@pytest.fixture(autouse=True)
def _isolate_credential_vault(tmp_path):
    """Give each test its own ``vault.enc`` unless the test moves HOME or GAIA_VAULT_FILE.

    Isolates both the developer's real ``~/.gaia`` and the session-scoped
    ``_session_gaia_home`` directory so tests that reset an in-memory keyring
    per test never collide on a shared ``vault.enc``. Uses its own MonkeyPatch
    context so a test calling ``monkeypatch.undo()`` cannot undo isolation.
    """
    from gaia.connectors import vault as vault_mod

    real_vault_path = vault_mod.vault_path
    baseline = real_vault_path()

    def isolated_vault_path() -> Path:
        candidate = real_vault_path()
        if candidate == baseline or _is_real_gaia_home(candidate):
            return tmp_path / ".gaia" / "connectors" / "vault.enc"
        return candidate

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(vault_mod, "vault_path", isolated_vault_path)
        yield


#: How long a daemon may take to finish a shutdown a test already asked for.
_DAEMON_EXIT_GRACE_SECONDS = 15.0


def _session_daemons():
    """``(process, environ)`` for each live daemon this pytest process started."""
    import psutil

    from gaia.daemon.strays import is_daemon_cmdline
    from gaia.utils.process_tree import readable_processes

    mine = str(os.getpid())
    found = []
    for proc in readable_processes(["pid", "cmdline"]):
        if not is_daemon_cmdline(proc.info["cmdline"] or []):
            continue
        try:
            env = proc.environ()
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            continue  # another user's, or gone: not one this session started
        if env.get(_EXIT_WITH_PID_ENV) == mine:
            found.append((proc, env))
    return found


@pytest.fixture(scope="session", autouse=True)
def _no_daemon_outlives_the_session():
    """Fail the run if a daemon a test started is still alive at its end.

    Each one is named with its home and the test that started it, then
    stopped, so a leak is reported once instead of piling up on the machine.
    """
    yield
    if importlib.util.find_spec("psutil") is None:
        return  # without psutil no daemon could have started (DAEMON_DEPS)
    import time

    import psutil

    deadline = time.monotonic() + _DAEMON_EXIT_GRACE_SECONDS
    leaked = _session_daemons()
    while leaked and time.monotonic() < deadline:
        time.sleep(0.5)
        leaked = _session_daemons()
    if not leaked:
        return
    from gaia.daemon.strays import DaemonProcess, stop_daemon

    lines = []
    for proc, env in leaked:
        home = env.get("GAIA_DAEMON_HOME") or env.get("GAIA_HOME") or "~/.gaia"
        test = env.get("PYTEST_CURRENT_TEST", "(started outside a test)")
        try:
            stopped = stop_daemon(DaemonProcess(proc.pid, proc.create_time(), None))
        except psutil.NoSuchProcess:
            stopped = True
        note = "" if stopped else " -- would not stop, kill it by pid"
        lines.append(f"  pid {proc.pid}, home {home}, started by {test}{note}")
    pytest.fail(
        f"{len(leaked)} GAIA daemon(s) started during this test session were "
        "still running at its end, and have been killed:\n"
        + "\n".join(lines)
        + "\nStop the daemon in the test's teardown, in a finally "
        "(gaia.daemon.client.request_shutdown, then wait_until_gone), or mock "
        "the daemon boundary if the test does not need a real one.",
        pytrace=False,
    )
