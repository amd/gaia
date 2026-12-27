# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Deterministic suite for the daemon's streaming SSE reverse-proxy
(``gaia.daemon.relay``, issue #2150 / V2-7).

Part 1 (unit): the passive ``_SSEWatcher`` (terminal/run_id tracking across
arbitrary chunk boundaries), body run_id extraction, and the synthetic
terminal frame shape.

Part 2 (unit): ``SidecarRegistry.connection`` — the relay's single server-side
source for the sidecar bearer.

Part 3 (routes): TestClient over ``create_app`` with a stub registry — the
401/404/503 loud-error contract, no upstream involved.

Part 4 (integration): a REAL uvicorn fake sidecar + a REAL uvicorn daemon app
on ephemeral ports (never 4001 — ``find_free_port`` excludes it). The fake
sidecar's stream is gated on explicit events, never wall-clock timing, so the
load-bearing assertions are deterministic:

  (a) no buffering — the first SSE event reaches the client while the
      upstream body is provably still open,
  (b) cancel-on-disconnect — closing the client connection mid-stream makes
      the relay POST ``/v1/email/query/{run_id}/cancel`` upstream with the
      SIDECAR bearer,
  (c) sidecar crash mid-stream (EOF, no terminal event) — the client receives
      a synthetic terminal ``error`` event and a cleanly-ended response,
  (d) buffered passthrough for fixed-function routes — status, headers, and
      body preserved; the daemon token never reaches the sidecar, the sidecar
      bearer never left the daemon.
"""

# NO `from __future__ import annotations` here: the fake sidecar's FastAPI
# endpoints annotate `request: Request` with Request imported inside
# build_app(); stringified annotations could not resolve it (PEP 563).

import importlib.util
import json
import threading
import time

import pytest

pytestmark = pytest.mark.allow_network

from gaia.daemon.relay import (
    TERMINAL_TYPES,
    _run_id_from_body,
    _SSEWatcher,
    _synthetic_error_frame,
    stream_ended_unexpectedly_detail,
)
from gaia.daemon.sidecars.errors import SidecarNotRunningError, UnknownAgentError
from gaia.daemon.timeouts import DEFAULT_AGENT_READ_TIMEOUT, agent_read_timeout

_HAS_FASTAPI = importlib.util.find_spec("fastapi") is not None
_HAS_UVICORN = importlib.util.find_spec("uvicorn") is not None
_HAS_HTTPX = importlib.util.find_spec("httpx") is not None
_HAS_REQUESTS = importlib.util.find_spec("requests") is not None

needs_fastapi = pytest.mark.skipif(
    not (_HAS_FASTAPI and _HAS_HTTPX),
    reason="fastapi + httpx must be importable for relay route tests",
)
needs_live_servers = pytest.mark.skipif(
    not (_HAS_FASTAPI and _HAS_HTTPX and _HAS_UVICORN and _HAS_REQUESTS),
    reason=(
        "fastapi, httpx, uvicorn, and requests must all be importable for the "
        "real-server relay integration tests"
    ),
)

_DAEMON_TOKEN = "daemon-client-tok"
_SIDECAR_TOKEN = "sidecar-bearer-tok"


def test_agent_read_timeout_defaults_to_relay_budget(monkeypatch):
    monkeypatch.delenv("GAIA_AGENT_TOOL_TIMEOUT", raising=False)
    assert agent_read_timeout() == DEFAULT_AGENT_READ_TIMEOUT


def test_agent_read_timeout_honours_only_longer_override(monkeypatch):
    monkeypatch.setenv("GAIA_AGENT_TOOL_TIMEOUT", "900")
    assert agent_read_timeout() == 960.0

    monkeypatch.setenv("GAIA_AGENT_TOOL_TIMEOUT", "120")
    assert agent_read_timeout() == DEFAULT_AGENT_READ_TIMEOUT


def test_relay_uses_configured_read_timeout(monkeypatch):
    from gaia.daemon import relay as relay_mod

    observed = {}

    class _Response:
        status_code = 200
        headers = {"content-type": "application/json"}

        async def aread(self):
            return b"{}"

        async def aclose(self):
            pass

    class _Client:
        def __init__(self, *, timeout, verify, mounts=None):
            observed["timeout"] = timeout

        def build_request(self, *_args, **_kwargs):
            return object()

        async def send(self, *_args, **_kwargs):
            return _Response()

        async def aclose(self):
            pass

    monkeypatch.setattr(relay_mod.httpx, "AsyncClient", _Client)
    monkeypatch.setenv("GAIA_AGENT_TOOL_TIMEOUT", "900")

    client = _daemon_test_client(_StubRegistry(base_url="http://sidecar"))
    response = client.post("/v1/email/triage", json={"query": "q"}, headers=_auth())

    assert response.status_code == 200
    assert observed["timeout"].read == 960.0


def test_relay_rejects_invalid_read_timeout(monkeypatch):
    monkeypatch.setenv("GAIA_AGENT_TOOL_TIMEOUT", "not-a-number")
    client = _daemon_test_client(_StubRegistry(base_url="http://sidecar"))

    response = client.post("/v1/email/triage", json={"query": "q"}, headers=_auth())

    assert response.status_code == 500
    assert "GAIA_AGENT_TOOL_TIMEOUT" in response.json()["detail"]


@pytest.mark.parametrize("raw", ["not-a-number", "0", "-1"])
def test_agent_read_timeout_rejects_invalid_override(monkeypatch, raw):
    monkeypatch.setenv("GAIA_AGENT_TOOL_TIMEOUT", raw)
    with pytest.raises(ValueError, match="GAIA_AGENT_TOOL_TIMEOUT"):
        agent_read_timeout()


# ---------------------------------------------------------------------------
# Part 1 — _SSEWatcher / helpers (pure unit, no HTTP)
# ---------------------------------------------------------------------------


def _frame(event: dict) -> bytes:
    return b"data: " + json.dumps(event).encode() + b"\n\n"


def test_terminal_types_match_frozen_contract():
    assert TERMINAL_TYPES == frozenset({"final", "error"})


def test_watcher_sees_terminal_final():
    w = _SSEWatcher()
    w.feed(_frame({"type": "status", "message": "hi"}))
    assert not w.terminal_seen
    w.feed(_frame({"type": "final", "answer": "done"}))
    assert w.terminal_seen


def test_watcher_sees_terminal_error():
    w = _SSEWatcher()
    w.feed(_frame({"type": "error", "detail": "boom"}))
    assert w.terminal_seen


def test_watcher_handles_arbitrary_chunk_boundaries():
    """A frame split mid-line across feeds must still be recognized."""
    w = _SSEWatcher()
    raw = _frame({"type": "status", "message": "x"}) + _frame(
        {"type": "final", "answer": "y"}
    )
    for i in range(0, len(raw), 3):
        w.feed(raw[i : i + 3])
    assert w.terminal_seen
    assert not w.mid_frame


def test_watcher_captures_run_id_from_events():
    w = _SSEWatcher()
    w.feed(_frame({"type": "needs_confirmation", "run_id": "run-77"}))
    assert w.run_id == "run-77"


def test_watcher_seeded_run_id_survives_events_without_one():
    w = _SSEWatcher(run_id="seed-run")
    w.feed(_frame({"type": "status", "message": "no run id here"}))
    assert w.run_id == "seed-run"


def test_watcher_mid_frame_true_for_partial_frame():
    w = _SSEWatcher()
    w.feed(b'data: {"type": "tok')
    assert w.mid_frame


def test_watcher_malformed_data_payload_does_not_raise():
    w = _SSEWatcher()
    w.feed(b"data: {not json}\n\n")
    assert not w.terminal_seen


def test_watcher_ignores_non_data_lines_and_crlf():
    w = _SSEWatcher()
    w.feed(
        b": keep-alive\r\n\r\ndata: "
        + json.dumps({"type": "final"}).encode()
        + b"\r\n\r\n"
    )
    # \r\n\r\n framing: the \n\n split leaves \r remnants that must be stripped.
    assert w.terminal_seen


def test_watcher_buffer_overflow_capped_without_crash(monkeypatch):
    from gaia.daemon import relay as relay_mod

    monkeypatch.setattr(relay_mod, "_WATCHER_BUFFER_CAP", 1024)
    w = _SSEWatcher()
    w.feed(b"x" * 4096)  # exceeds the (patched) cap, no frame separator
    assert w.mid_frame
    assert w.degraded  # sticky: terminal classification is unknown from here
    assert not w.terminal_seen
    # A later well-formed terminal is still recognized...
    w.feed(b"\n\n" + _frame({"type": "final", "answer": "y"}))
    assert w.terminal_seen
    # ...but degradation never resets (bytes were dropped earlier).
    assert w.degraded


def test_watcher_not_degraded_below_cap():
    w = _SSEWatcher()
    w.feed(_frame({"type": "status", "message": "x"}))
    assert not w.degraded


def test_run_id_from_body_extracts_string_run_id():
    assert _run_id_from_body(b'{"query": "q", "run_id": "r-1"}') == "r-1"


@pytest.mark.parametrize(
    "body", [b"", b"not json", b'{"run_id": 7}', b'{"query": "no id"}', b'["r-1"]']
)
def test_run_id_from_body_returns_none_when_absent(body):
    assert _run_id_from_body(body) is None


def test_synthetic_error_frame_shape():
    raw = _synthetic_error_frame("it broke", terminate_partial=False)
    assert raw.startswith(b"data: ") and raw.endswith(b"\n\n")
    event = json.loads(raw[len(b"data: ") : -2])
    assert event == {"type": "error", "detail": "it broke", "source": "daemon_relay"}


def test_synthetic_error_frame_terminates_partial_frame_first():
    raw = _synthetic_error_frame("it broke", terminate_partial=True)
    assert raw.startswith(b"\n\ndata: ")


def test_stream_ended_detail_is_plain_words():
    detail = stream_ended_unexpectedly_detail("email")
    assert "email" in detail
    assert "Send your message again" in detail  # the remedy a user can take
    assert "logs" in detail  # names where to look
    assert "/daemon/" not in detail and "POST" not in detail


def test_stream_ended_detail_names_the_flagship_plainly():
    detail = stream_ended_unexpectedly_detail("gaia")
    assert detail.startswith("GAIA's agent stopped unexpectedly")


# ---------------------------------------------------------------------------
# Part 2 — SidecarRegistry.connection
# ---------------------------------------------------------------------------


class _FakeManager:
    def __init__(self, spec, mode=None, **kwargs):
        self.spec = spec
        self._running = False
        self.port = None
        self.base_url = None
        self.api_version = "1.0"
        self.agent_version = "0.1.0"
        self.resolved_mode = None
        self.auth_token = f"tok-{spec.agent_id}"
        self.pid = None
        self.started_at = None

    uses_ignored_lemonade = False

    @property
    def exited_unexpectedly(self):
        return self.pid is not None and not self._running

    def crash(self):
        self._running = False

    @property
    def is_running(self):
        return self._running

    def check_responsive(self, timeout=None):
        """Stands in for the real readiness re-probe: a started fake serves."""
        if not self._running:
            raise SidecarNotRunningError(f"{self.spec.agent_id} sidecar not running")

    def start(self):
        self.resolved_mode = "user"
        self.pid = 4321
        self.port = 54321
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.started_at = time.time()
        self._running = True
        return self.base_url

    def shutdown(self):
        self._running = False
        self.pid = None


def _toy_registry():
    from gaia.daemon.sidecars.registry import SidecarRegistry
    from gaia.daemon.sidecars.spec import AgentSidecarSpec

    spec = AgentSidecarSpec(
        agent_id="toy",
        service_id="gaia-agent-toy",
        display_name="Toy Agent",
        expected_api_major="1",
        token_env_var="GAIA_TOY_SIDECAR_TOKEN",
        mode_env_var="GAIA_TOY_AGENT_MODE",
        cache_dir_name="toy",
    )
    reg = SidecarRegistry({"toy": spec})
    reg._manager_factory = _FakeManager
    return reg


def test_connection_unknown_agent_raises_listing_registered_ids():
    reg = _toy_registry()
    with pytest.raises(UnknownAgentError) as exc_info:
        reg.connection("bogus")
    assert "toy" in str(exc_info.value)


def test_connection_not_running_raises_with_ensure_remedy():
    reg = _toy_registry()
    with pytest.raises(SidecarNotRunningError) as exc_info:
        reg.connection("toy")
    msg = str(exc_info.value)
    assert "toy" in msg
    assert "ensure" in msg  # names the remedy


def test_connection_running_returns_base_url_and_bearer():
    reg = _toy_registry()
    ensured = reg.ensure("toy")
    base_url, bearer = reg.connection("toy")
    assert base_url == ensured["base_url"]
    assert bearer == ensured["token"]


def test_connection_stopped_after_running_raises_again(monkeypatch):
    # The fake manager reports a hardcoded pid but owns no real OS process, so
    # its shutdown() can't make that pid disappear. registry.stop() verifies the
    # pid is gone via psutil.pid_exists against the real process table, which
    # flakes when the fake pid collides with a live process on the runner. Model
    # the fake sidecar as fully terminated so the check reflects the double's
    # intent, not the host's process table.
    monkeypatch.setattr("gaia.daemon.sidecars.registry.pid_alive", lambda pid: False)
    reg = _toy_registry()
    reg.ensure("toy")
    reg.stop("toy")
    with pytest.raises(SidecarNotRunningError):
        reg.connection("toy")


def test_restart_if_crashed_leaves_a_never_started_sidecar_alone():
    reg = _toy_registry()
    assert reg.restart_if_crashed("toy") is False
    with pytest.raises(SidecarNotRunningError):
        reg.connection("toy")


def test_restart_if_crashed_leaves_a_stopped_sidecar_alone(monkeypatch):
    monkeypatch.setattr("gaia.daemon.sidecars.registry.pid_alive", lambda pid: False)
    reg = _toy_registry()
    reg.ensure("toy")
    reg.stop("toy")
    assert reg.restart_if_crashed("toy") is False
    with pytest.raises(SidecarNotRunningError):
        reg.connection("toy")


def test_stopping_a_crashed_sidecar_keeps_it_stopped(monkeypatch):
    monkeypatch.setattr("gaia.daemon.sidecars.registry.pid_alive", lambda pid: False)
    reg = _toy_registry()
    reg.ensure("toy")
    manager, _ = reg._managers["toy"]
    manager.crash()
    reg.stop("toy")
    assert reg.restart_if_crashed("toy") is False


def test_an_idle_stop_on_app_quit_is_never_restarted_as_a_crash(monkeypatch):
    monkeypatch.setattr("gaia.daemon.sidecars.registry.pid_alive", lambda pid: False)
    reg = _toy_registry()
    reg.ensure("toy")
    assert reg.stop_idle() == ["toy"]
    assert reg.restart_if_crashed("toy") is False
    with pytest.raises(SidecarNotRunningError):
        reg.connection("toy")


def test_restart_if_crashed_starts_a_crashed_sidecar_again():
    reg = _toy_registry()
    reg.ensure("toy")
    manager, _ = reg._managers["toy"]
    manager.crash()
    assert reg.restart_if_crashed("toy") is True
    base_url, _ = reg.connection("toy")
    assert base_url == manager.base_url


def test_manager_exited_unexpectedly_only_for_a_process_that_died(monkeypatch):
    from gaia.daemon.sidecars.manager import AgentSidecarManager

    class _Proc:
        pid = 99999
        returncode = None

        def poll(self):
            return self.returncode

    manager = AgentSidecarManager.__new__(AgentSidecarManager)
    monkeypatch.setattr(manager, "_tree_survives", lambda pid: False, raising=False)
    manager._proc = None  # never started, or shut down
    assert manager.exited_unexpectedly is False
    manager._proc = _Proc()  # running
    assert manager.exited_unexpectedly is False
    manager._proc.returncode = 0xC0000005  # gone without shutdown()
    assert manager.exited_unexpectedly is True


# ---------------------------------------------------------------------------
# Part 3 — route-level loud errors (TestClient, stub registry, no upstream)
# ---------------------------------------------------------------------------


class _StubRegistry:
    """connection()-only registry stub for route tests."""

    def __init__(
        self,
        base_url=None,
        bearer=_SIDECAR_TOKEN,
        known=("email",),
        restarted_url=None,
        restart_error=None,
    ):
        self._base_url = base_url
        self._bearer = bearer
        self._known = set(known)
        # Where a crashed sidecar comes back; None means it had not crashed.
        self._restarted_url = restarted_url
        self._restart_error = restart_error
        self.restarts = 0

    def restart_if_crashed(self, agent_id):
        self.restarts += 1
        if self._restart_error is not None:
            raise self._restart_error
        if self._restarted_url is None:
            return False
        self._base_url = self._restarted_url
        return True

    def open_turn(self, agent_id, opened):
        if agent_id not in self._known:
            self.connection(agent_id)  # raises UnknownAgentError
        opened()

    def connection(self, agent_id):
        if agent_id not in self._known:
            raise UnknownAgentError(
                f"unknown agent '{agent_id}'; registered agents: "
                + ", ".join(sorted(self._known))
            )
        if self._base_url is None:
            raise SidecarNotRunningError(
                f"agent '{agent_id}' has no running sidecar to relay to. "
                f"Start it first (`gaia daemon start-agent {agent_id}` or "
                f"POST /daemon/v1/agents/{agent_id}/ensure), then retry."
            )
        return self._base_url, self._bearer

    # create_app's agents router probes these; keep them inert.
    def list_agents(self):
        return []

    def ensure(self, agent_id, mode=None):  # pragma: no cover - unused
        raise AssertionError("relay tests must not call ensure()")

    def stop(self, agent_id):  # pragma: no cover - unused
        raise AssertionError("relay tests must not call stop()")


def _daemon_test_client(registry):
    from fastapi.testclient import TestClient

    from gaia.daemon.app import create_app

    app = create_app(
        token=_DAEMON_TOKEN,
        port=55555,
        pid=1,
        started_at=time.time(),
        registry=registry,
    )
    return TestClient(app, raise_server_exceptions=False)


def _auth(token=_DAEMON_TOKEN):
    return {"Authorization": f"Bearer {token}"}


@needs_fastapi
def test_the_status_reads_the_turn_counter_the_daemon_shares():
    """The counter the unload policy reads is the one the relay counts on."""
    from fastapi.testclient import TestClient

    from gaia.daemon.app import create_app
    from gaia.daemon.relay import RelayTurns

    turns = RelayTurns()
    app = create_app(
        token=_DAEMON_TOKEN,
        port=55555,
        pid=1,
        started_at=time.time(),
        registry=_StubRegistry(),
        relay_turns=turns,
    )
    turns.opened()
    status = TestClient(app).get("/daemon/v1/status", headers=_auth()).json()
    assert status["relayed_turns"] == 1


class _CountingRegistry(_StubRegistry):
    """Records how many turns were open when the relay looked the agent up."""

    def __init__(self, turns, **kwargs):
        super().__init__(**kwargs)
        self._turns = turns
        self.open_at_lookup = []

    def connection(self, agent_id):
        self.open_at_lookup.append(self._turns.count)
        return super().connection(agent_id)


def _counting_client(registry, turns):
    from fastapi.testclient import TestClient

    from gaia.daemon.app import create_app

    app = create_app(
        token=_DAEMON_TOKEN,
        port=55555,
        pid=1,
        started_at=time.time(),
        registry=registry,
        relay_turns=turns,
    )
    return TestClient(app, raise_server_exceptions=False)


@needs_fastapi
def test_a_turn_counts_from_the_moment_the_relay_accepts_it():
    """#8544: an idle stop must see a turn before its stream starts."""
    from gaia.daemon.relay import RelayTurns

    turns = RelayTurns()
    registry = _CountingRegistry(turns)  # not running: the relay answers 503
    r = _counting_client(registry, turns).post(
        "/v1/email/query", json={"query": "hi"}, headers=_auth()
    )
    assert r.status_code == 503
    assert registry.open_at_lookup == [1]
    assert turns.count == 0, "a refused request left a turn counted"


@needs_fastapi
def test_a_request_for_an_unknown_agent_counts_no_turn():
    from gaia.daemon.relay import RelayTurns

    turns = RelayTurns()
    r = _counting_client(_CountingRegistry(turns), turns).post(
        "/v1/bogus/query", json={"query": "hi"}, headers=_auth()
    )
    assert r.status_code == 404
    assert turns.count == 0


@needs_fastapi
def test_a_busy_agent_answers_503_and_counts_no_turn():
    from gaia.daemon.relay import RelayTurns

    class _Busy(_CountingRegistry):
        def open_turn(self, agent_id, opened):
            raise SidecarNotRunningError(
                f"agent '{agent_id}' is being started, stopped or installed "
                "right now. Send the request again in a moment."
            )

    turns = RelayTurns()
    r = _counting_client(_Busy(turns, base_url="http://sidecar"), turns).post(
        "/v1/email/query", json={"query": "hi"}, headers=_auth()
    )
    assert r.status_code == 503
    assert "again in a moment" in r.json()["detail"]
    assert turns.count == 0


def test_a_turn_hold_ends_once_however_often_it_is_ended():
    from gaia.daemon.relay import RelayTurns

    turns = RelayTurns()
    end = turns.hold()
    other = turns.hold()
    end()
    end()
    assert turns.count == 1
    other()
    assert turns.count == 0


@needs_fastapi
def test_relay_requires_daemon_client_token():
    client = _daemon_test_client(_StubRegistry())
    r = client.post("/v1/email/query", json={"query": "hi"})  # no auth header
    assert r.status_code == 401
    assert "Authorization" in r.json()["detail"]


@needs_fastapi
def test_relay_rejects_wrong_daemon_client_token():
    client = _daemon_test_client(_StubRegistry())
    r = client.post(
        "/v1/email/query", json={"query": "hi"}, headers=_auth("wrong-token")
    )
    assert r.status_code == 401


@needs_fastapi
def test_relay_unknown_agent_maps_to_404_listing_registered_ids():
    client = _daemon_test_client(_StubRegistry())
    r = client.post("/v1/bogus/query", json={"query": "hi"}, headers=_auth())
    assert r.status_code == 404
    assert "email" in r.json()["detail"]


@needs_fastapi
def test_relay_not_running_sidecar_maps_to_503_with_ensure_remedy():
    client = _daemon_test_client(_StubRegistry(base_url=None))
    r = client.post("/v1/email/query", json={"query": "hi"}, headers=_auth())
    assert r.status_code == 503
    detail = r.json()["detail"]
    assert "email" in detail
    assert "ensure" in detail


@needs_fastapi
def test_relay_dead_upstream_maps_to_502_with_the_tui_contract_words():
    # Registered + "running" per the registry, but nothing listens on the port
    # (the sidecar died after registration): connect refused → loud 502.
    from gaia.daemon.sidecars.manager import find_free_port

    dead_port = find_free_port()
    client = _daemon_test_client(
        _StubRegistry(base_url=f"http://127.0.0.1:{dead_port}")
    )
    r = client.post("/v1/email/query", json={"query": "hi"}, headers=_auth())
    assert r.status_code == 502
    detail = r.json()["detail"]
    assert "email" in detail
    # The TUI tells a dead agent from a slow one by these words.
    assert "sidecar for agent" in detail and "did not answer" in detail


@needs_fastapi
def test_relay_dead_upstream_detail_names_no_http_route():
    from gaia.daemon.sidecars.manager import find_free_port

    registry = _StubRegistry(base_url=f"http://127.0.0.1:{find_free_port()}")
    r = _daemon_test_client(registry).post(
        "/v1/email/query", json={"query": "hi"}, headers=_auth()
    )
    assert r.status_code == 502
    detail = r.json()["detail"]
    assert "Send your message again" in detail
    assert "/daemon/" not in detail and "POST" not in detail
    # The registry said it had not crashed, so nothing was started again.
    assert registry.restarts == 1


@needs_fastapi
def test_relay_restart_failure_is_loud():
    from gaia.daemon.sidecars.errors import SidecarSpawnError

    registry = _StubRegistry(
        base_url=None, restart_error=SidecarSpawnError("port 1 in use")
    )
    r = _daemon_test_client(registry).post(
        "/v1/email/query", json={"query": "hi"}, headers=_auth()
    )
    assert r.status_code == 502
    detail = r.json()["detail"]
    assert "could not start again" in detail and "port 1 in use" in detail
    # The TUI tells a dead agent from a refusing mailbox by these words.
    assert "sidecar for agent 'email'" in detail


@pytest.fixture()
def live_sidecar_url():
    if not (_HAS_FASTAPI and _HAS_HTTPX and _HAS_UVICORN):
        pytest.skip("fastapi/httpx/uvicorn not importable")
    sidecar = _FakeSidecar()
    server, thread, url = _serve(sidecar.build_app())
    yield sidecar, url
    sidecar.release.set()
    server.should_exit = True
    thread.join(timeout=10)


@needs_fastapi
def test_relay_restarts_a_crashed_sidecar_and_sends_once_more(live_sidecar_url):
    sidecar, url = live_sidecar_url
    registry = _StubRegistry(base_url=None, restarted_url=url)
    r = _daemon_test_client(registry).post(
        "/v1/email/triage", json={"q": 1}, headers=_auth()
    )
    assert r.status_code == 200
    assert r.json() == {"result": {"echo": {"q": 1}}}
    assert registry.restarts == 1
    assert [seen[0] for seen in sidecar.seen] == ["/v1/email/triage"]


@needs_fastapi
def test_relay_resends_once_when_the_sidecar_died_before_answering(
    live_sidecar_url,
):
    from gaia.daemon.sidecars.manager import find_free_port

    sidecar, url = live_sidecar_url
    registry = _StubRegistry(
        base_url=f"http://127.0.0.1:{find_free_port()}", restarted_url=url
    )
    r = _daemon_test_client(registry).post(
        "/v1/email/triage", json={"q": 2}, headers=_auth()
    )
    assert r.status_code == 200
    assert registry.restarts == 1
    assert [seen[0] for seen in sidecar.seen] == ["/v1/email/triage"]


@needs_fastapi
def test_relay_restarts_at_most_once():
    from gaia.daemon.sidecars.manager import find_free_port

    dead = f"http://127.0.0.1:{find_free_port()}"
    registry = _StubRegistry(base_url=dead, restarted_url=dead)
    r = _daemon_test_client(registry).post("/v1/email/triage", json={}, headers=_auth())
    assert r.status_code == 502
    assert registry.restarts == 1


@pytest.fixture()
def drops_after_reading_url():
    """A sidecar that reads each request in full, then dies without answering."""
    import socket

    received = []
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    listener.settimeout(0.2)
    stop = threading.Event()

    def _serve_and_drop():
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except (socket.timeout, OSError):
                continue
            with conn:
                conn.settimeout(5)
                data = b""
                try:
                    while b"\r\n\r\n" not in data:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        data += chunk
                    head, _, body = data.partition(b"\r\n\r\n")
                    length = 0
                    for line in head.split(b"\r\n")[1:]:
                        name, _, value = line.partition(b":")
                        if name.strip().lower() == b"content-length":
                            length = int(value.strip())
                    while len(body) < length:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        body += chunk
                except OSError:
                    continue
                received.append(head.split(b"\r\n", 1)[0].decode())

    thread = threading.Thread(target=_serve_and_drop, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{listener.getsockname()[1]}", received
    stop.set()
    thread.join(timeout=5)
    listener.close()


@needs_fastapi
@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "GET"])
def test_relay_never_resends_a_request_the_sidecar_received(
    drops_after_reading_url, live_sidecar_url, method
):
    # It may have run a tool (sent mail, wrote a file) before it died, so a
    # resend could do that twice: the user is told to send it again instead.
    dropping_url, received = drops_after_reading_url
    sidecar, url = live_sidecar_url
    registry = _StubRegistry(base_url=dropping_url, restarted_url=url)
    r = _daemon_test_client(registry).request(
        method, "/v1/email/confirm", json={"send": 1}, headers=_auth()
    )
    assert r.status_code == 502
    assert len(received) == 1 and received[0].startswith(f"{method} /v1/email/")
    assert sidecar.seen == []
    assert registry.restarts == 0
    detail = r.json()["detail"]
    assert "sidecar for agent 'email'" in detail and "did not answer" in detail
    assert "Send your message again" in detail


# ---------------------------------------------------------------------------
# Part 4 — real-server integration: fake sidecar + daemon relay over TCP
# ---------------------------------------------------------------------------


# A turn parked mid-run: on a slow tool, or on the user's approval.
_PARKED = {
    "tool": {"type": "tool_call", "tool": "run_shell_command", "args": {}},
    "confirm": {
        "type": "needs_confirmation",
        "action": "write_file",
        "summary": "Allow writing file?",
        "confirm_id": "c-1",
    },
}


class _FakeSidecar:
    """Scripted stand-in for a sidecar agent server.

    ``/v1/email/query`` streams SSE gated on explicit events (never sleeps for
    effect): one ``status`` event, then — mode ``hold`` — waits for
    ``release`` before the terminal ``final``; mode ``crash`` — returns with
    NO terminal event (EOF mid-contract). ``stream_body_done`` is set only
    when the stream generator has fully exited, which is what makes the
    no-buffering assertion deterministic.
    """

    def __init__(self):
        self.release = threading.Event()
        self.stream_body_done = threading.Event()
        self.mode = "hold"
        self.cancels = []  # (run_id, authorization header)
        self.seen = []  # (path, authorization header, extra header)

    def build_app(self):
        import asyncio

        from fastapi import FastAPI, Request
        from fastapi.responses import JSONResponse, StreamingResponse

        app = FastAPI()
        sidecar = self

        @app.post("/v1/email/query")
        async def query(request: Request):
            body = await request.json()
            sidecar.seen.append(
                (
                    "/v1/email/query",
                    request.headers.get("authorization"),
                    request.headers.get("x-client-extra"),
                )
            )
            run_id = body.get("run_id", "")

            async def _events():
                try:
                    if sidecar.mode == "giant_final":
                        # ONE valid terminal frame far larger than the (test-
                        # patched) watcher cap, split so the first piece
                        # overflows the watcher BEFORE the frame can complete
                        # (the tail is release-gated → deterministic).
                        full = _frame({"type": "final", "answer": "x" * 4096})
                        yield full[:3000]
                        while not sidecar.release.is_set():
                            await asyncio.sleep(0.02)
                        yield full[3000:]
                        return
                    yield _frame(
                        {"type": "status", "message": "starting", "run_id": run_id}
                    )
                    if sidecar.mode == "crash":
                        return  # EOF without a terminal event
                    if sidecar.mode in _PARKED:
                        yield _frame(dict(_PARKED[sidecar.mode], run_id=run_id))
                    while not sidecar.release.is_set():
                        await asyncio.sleep(0.02)
                    yield _frame({"type": "final", "answer": "done"})
                finally:
                    sidecar.stream_body_done.set()

            return StreamingResponse(_events(), media_type="text/event-stream")

        @app.post("/v1/email/query/{run_id}/cancel")
        async def cancel(run_id: str, request: Request):
            sidecar.cancels.append((run_id, request.headers.get("authorization")))
            sidecar.release.set()  # a held stream ends on cancel
            return {"status": "cancelled", "run_id": run_id}

        @app.post("/v1/email/agent/autonomy/run")
        async def autonomy_run(request: Request):
            # #2617: mirrors the sidecar's own fixed-function error contract
            # once ``agent_routes.py`` maps an unhandled ``ConnectorsError``
            # to ``HTTPException(status_code=500, detail=str(exc))`` instead
            # of letting it become a textless 500 — a real JSON body on a
            # non-2xx status, not the default FastAPI 404 envelope the other
            # non-2xx passthrough test already covers.
            sidecar.seen.append(
                (
                    "/v1/email/agent/autonomy/run",
                    request.headers.get("authorization"),
                    request.headers.get("x-client-extra"),
                )
            )
            return JSONResponse(
                {
                    "detail": (
                        "All connected mailboxes failed during triage: "
                        "microsoft: CONNECTOR_ERROR: no forwarded "
                        "'microsoft' credential is available to the email "
                        "sidecar. ... gaia connectors connect microsoft "
                        "--scopes <scopes> --grant-agent installed:email ..."
                    )
                },
                status_code=500,
            )

        @app.post("/v1/email/triage")
        async def triage(request: Request):
            body = await request.json()
            sidecar.seen.append(
                (
                    "/v1/email/triage",
                    request.headers.get("authorization"),
                    request.headers.get("x-client-extra"),
                )
            )
            return JSONResponse(
                {"result": {"echo": body}},
                headers={"X-Sidecar-Custom": "yes"},
            )

        return app


def _serve(app):
    """Run *app* under uvicorn on an ephemeral port (never 4001) in a
    background thread. Returns (server, thread, base_url)."""
    import uvicorn

    from gaia.daemon.sidecars.manager import find_free_port

    port = find_free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=5)
        raise RuntimeError("test uvicorn server never started")
    return server, thread, f"http://127.0.0.1:{port}"


@pytest.fixture()
def live_relay():
    """A live fake sidecar + a live daemon app relaying to it."""
    if not (_HAS_FASTAPI and _HAS_HTTPX and _HAS_UVICORN and _HAS_REQUESTS):
        pytest.skip("fastapi/httpx/uvicorn/requests not importable")

    from gaia.daemon.app import create_app

    sidecar = _FakeSidecar()
    sc_server, sc_thread, sc_url = _serve(sidecar.build_app())
    daemon_app = create_app(
        token=_DAEMON_TOKEN,
        port=55555,
        pid=1,
        started_at=time.time(),
        registry=_StubRegistry(base_url=sc_url),
    )
    d_server, d_thread, d_url = _serve(daemon_app)

    yield sidecar, d_url

    sidecar.release.set()  # unblock any still-held stream
    d_server.should_exit = True
    sc_server.should_exit = True
    d_thread.join(timeout=10)
    sc_thread.join(timeout=10)


def _iter_data_events(resp):
    """Yield parsed ``data:`` payloads from a requests streaming response."""
    for raw_line in resp.iter_lines():
        if not raw_line:
            continue
        line = raw_line.decode() if isinstance(raw_line, bytes) else raw_line
        if not line.startswith("data:"):
            continue
        yield json.loads(line[len("data:") :].strip())


def _wait_for(predicate, timeout=5.0, message="condition never became true"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(message)


@needs_live_servers
def test_sse_relayed_unbuffered_first_event_before_upstream_completes(live_relay):
    import requests

    sidecar, daemon_url = live_relay
    with requests.post(
        f"{daemon_url}/v1/email/query",
        json={"query": "q", "run_id": "run-nobuf", "context": []},
        headers=_auth(),
        stream=True,
        timeout=(5, 15),
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        events = _iter_data_events(resp)
        first = next(events)
        assert first["type"] == "status"
        # THE no-buffering assertion: the first event has reached the client
        # while the upstream stream body is provably still open (the fake
        # only completes after `release`, which has not been set).
        assert not sidecar.stream_body_done.is_set()

        sidecar.release.set()
        rest = list(events)
    assert [e["type"] for e in rest] == ["final"]
    _wait_for(sidecar.stream_body_done.is_set)
    # Terminal event arrived → no cancel must have been propagated upstream.
    assert sidecar.cancels == []


@needs_live_servers
def test_client_disconnect_propagates_cancel_upstream(live_relay):
    import requests

    sidecar, daemon_url = live_relay
    resp = requests.post(
        f"{daemon_url}/v1/email/query",
        json={"query": "q", "run_id": "run-cancel", "context": []},
        headers=_auth(),
        stream=True,
        timeout=(5, 15),
    )
    events = _iter_data_events(resp)
    assert next(events)["type"] == "status"
    resp.close()  # client walks away mid-stream

    _wait_for(
        lambda: sidecar.cancels,
        message="relay never POSTed the upstream cancel after client disconnect",
    )
    run_id, auth = sidecar.cancels[0]
    assert run_id == "run-cancel"
    # The cancel carries the SIDECAR bearer (injected server-side), never the
    # daemon client token.
    assert auth == f"Bearer {_SIDECAR_TOKEN}"


@needs_live_servers
def test_sidecar_crash_mid_stream_yields_synthetic_terminal_error(live_relay):
    import requests

    sidecar, daemon_url = live_relay
    sidecar.mode = "crash"
    with requests.post(
        f"{daemon_url}/v1/email/query",
        json={"query": "q", "run_id": "run-crash", "context": []},
        headers=_auth(),
        stream=True,
        timeout=(5, 15),
    ) as resp:
        assert resp.status_code == 200
        events = list(_iter_data_events(resp))  # stream must end CLEANLY

    assert [e["type"] for e in events] == ["status", "error"]
    synthetic = events[-1]
    assert synthetic["source"] == "daemon_relay"
    assert synthetic["detail"] == stream_ended_unexpectedly_detail("email")
    # A response had begun, so the relay sends nothing again.
    assert len(sidecar.seen) == 1
    # The abandoned run is cancelled upstream too (single-tenant LLM slot).
    _wait_for(
        lambda: sidecar.cancels,
        message="relay never cancelled the crashed run upstream",
    )
    assert sidecar.cancels[0][0] == "run-crash"


@needs_live_servers
def test_oversized_terminal_frame_relayed_verbatim_without_synthetic_error(
    live_relay, monkeypatch
):
    """W1 guard: a single valid terminal frame larger than the watcher cap
    degrades terminal DETECTION only — the bytes still relay verbatim and no
    spurious synthetic error may double-terminate the completed run."""
    import requests

    from gaia.daemon import relay as relay_mod

    monkeypatch.setattr(relay_mod, "_WATCHER_BUFFER_CAP", 1024)
    sidecar, daemon_url = live_relay
    sidecar.mode = "giant_final"
    with requests.post(
        f"{daemon_url}/v1/email/query",
        json={"query": "q", "run_id": "run-giant", "context": []},
        headers=_auth(),
        stream=True,
        timeout=(5, 15),
    ) as resp:
        assert resp.status_code == 200
        chunks = []
        for chunk in resp.iter_content(chunk_size=None):
            chunks.append(chunk)
            if not sidecar.release.is_set() and sum(map(len, chunks)) >= 2048:
                # The oversized head (past the patched cap) has arrived —
                # now let the sidecar finish the frame.
                sidecar.release.set()
        raw = b"".join(chunks)

    frames = [f for f in raw.split(b"\n\n") if f]
    assert len(frames) == 1  # the giant final only — nothing appended
    event = json.loads(frames[0][len(b"data: ") :])
    assert event["type"] == "final"
    assert event["answer"] == "x" * 4096
    assert b"daemon_relay" not in raw  # no synthetic error frame


@needs_live_servers
def test_fixed_function_route_buffered_passthrough(live_relay):
    import requests

    sidecar, daemon_url = live_relay
    r = requests.post(
        f"{daemon_url}/v1/email/triage",
        json={"subject": "hello"},
        headers={**_auth(), "X-Client-Extra": "abc"},
        timeout=10,
    )
    assert r.status_code == 200
    assert r.json() == {"result": {"echo": {"subject": "hello"}}}
    assert r.headers["X-Sidecar-Custom"] == "yes"  # upstream headers preserved

    path, auth, extra = sidecar.seen[-1]
    assert path == "/v1/email/triage"
    # Bearer swap: the sidecar sees ITS token; the daemon client token never
    # crosses the relay boundary.
    assert auth == f"Bearer {_SIDECAR_TOKEN}"
    assert f"Bearer {_DAEMON_TOKEN}" not in (auth or "")
    assert extra == "abc"  # non-auth client headers pass through


@needs_live_servers
def test_upstream_non_2xx_passes_through_with_body(live_relay):
    import requests

    _, daemon_url = live_relay
    r = requests.get(
        f"{daemon_url}/v1/email/no-such-route", headers=_auth(), timeout=10
    )
    # The SIDECAR's own 404 envelope, not the daemon's unknown-agent 404.
    assert r.status_code == 404
    assert r.json() == {"detail": "Not Found"}


@needs_live_servers
def test_upstream_500_with_json_detail_body_passes_through_verbatim(live_relay):
    """#2617 regression guard: relay.py is untouched by the route-boundary
    fix, so a REAL JSON error body on a non-2xx status (not just the default
    FastAPI 404 envelope covered above) must already relay byte-for-byte —
    this proves the daemon relay is not where the missing-detail bug lives."""
    import requests

    _, daemon_url = live_relay
    r = requests.post(
        f"{daemon_url}/v1/email/agent/autonomy/run",
        json={"session_id": "s1"},
        headers=_auth(),
        timeout=10,
    )
    assert r.status_code == 500
    assert r.json() == {
        "detail": (
            "All connected mailboxes failed during triage: "
            "microsoft: CONNECTOR_ERROR: no forwarded "
            "'microsoft' credential is available to the email "
            "sidecar. ... gaia connectors connect microsoft "
            "--scopes <scopes> --grant-agent installed:email ..."
        )
    }


@needs_live_servers
def test_control_plane_status_route_unchanged(live_relay):
    import requests

    _, daemon_url = live_relay
    r = requests.get(f"{daemon_url}/daemon/v1/status", headers=_auth(), timeout=10)
    assert r.status_code == 200
    assert r.json()["service"]


def _relayed_turns(daemon_url):
    import requests

    r = requests.get(f"{daemon_url}/daemon/v1/status", headers=_auth(), timeout=5)
    return r.json()["relayed_turns"]


@needs_live_servers
@pytest.mark.parametrize("parked_on", ["tool", "confirm"])
def test_a_parked_turn_counts_as_relayed_until_it_ends(
    live_relay, parked_on, monkeypatch, tmp_path
):
    """An update's restart must see a turn waiting on a tool or an approval."""
    import requests

    from gaia.daemon import client
    from gaia.daemon.instance import DaemonInstance

    sidecar, daemon_url = live_relay
    sidecar.mode = parked_on
    monkeypatch.setattr(client.paths, "host_dir", lambda: tmp_path)
    port = int(daemon_url.rsplit(":", 1)[1])
    inst = DaemonInstance(pid=1, port=port, token=_DAEMON_TOKEN)
    assert _relayed_turns(daemon_url) == 0

    with requests.post(
        f"{daemon_url}/v1/email/query",
        json={"query": "q", "run_id": f"run-{parked_on}", "context": []},
        headers=_auth(),
        stream=True,
        timeout=(5, 15),
    ) as resp:
        events = _iter_data_events(resp)
        assert next(events)["type"] == "status"
        assert next(events)["type"] == _PARKED[parked_on]["type"]
        assert _relayed_turns(daemon_url) == 1
        assert "1 agent turn(s) are still running" in client.outdated_daemon_busy(inst)
        sidecar.release.set()
        assert [e["type"] for e in events] == ["final"]

    _wait_for(lambda: _relayed_turns(daemon_url) == 0)


@needs_live_servers
def test_a_turn_the_client_walked_away_from_stops_counting(live_relay):
    import requests

    sidecar, daemon_url = live_relay
    sidecar.mode = "confirm"
    resp = requests.post(
        f"{daemon_url}/v1/email/query",
        json={"query": "q", "run_id": "run-gone", "context": []},
        headers=_auth(),
        stream=True,
        timeout=(5, 15),
    )
    events = _iter_data_events(resp)
    next(events)
    next(events)
    assert _relayed_turns(daemon_url) == 1
    resp.close()

    _wait_for(lambda: _relayed_turns(daemon_url) == 0)


# ── The window a terminal-app turn reaches gaiacpp with (#9987) ─────────────


class _WindowUpstream:
    """A fake sidecar: what /version lists, and the /query body it received."""

    def __init__(self, capabilities=None, version_error=None, version_body=None):
        self.version_body = (
            version_body
            if version_body is not None
            else {"capabilities": capabilities if capabilities is not None else {}}
        )
        self.version_error = version_error
        self.version_asked = 0
        self.sent = []

    def install(self, monkeypatch):
        from gaia.daemon import relay as relay_mod

        upstream = self

        class _Json:
            status_code = 200
            headers = {"content-type": "application/json"}

            def __init__(self, body):
                self._body = body

            def json(self):
                return self._body

            async def aread(self):
                return b"{}"

            async def aclose(self):
                pass

        class _Client:
            def __init__(self, *, timeout, verify, mounts=None):
                pass

            async def get(self, url, headers=None, proxies=None):
                upstream.version_asked += 1
                assert url.endswith("/v1/gaia/version")
                assert headers == {"Authorization": f"Bearer {_SIDECAR_TOKEN}"}
                if upstream.version_error is not None:
                    raise upstream.version_error
                return _Json(upstream.version_body)

            def build_request(self, method, url, content=None, **_kwargs):
                upstream.sent.append(content)
                return object()

            async def send(self, *_args, **_kwargs):
                return _Json({})

            async def aclose(self):
                pass

        monkeypatch.setattr(relay_mod.httpx, "AsyncClient", _Client)
        return self


def _send_turn(
    monkeypatch,
    upstream,
    body,
    path="query",
    window=131072,
    reader=("Gemma-4-E4B-it-GGUF", None),
    readers_asked=None,
):
    from gaia.llm import lemonade_client

    asked = []

    def sized(model, *a, **k):
        asked.append(model)
        if isinstance(window, Exception):
            raise window
        return window

    def pick(model, _client):
        if readers_asked is not None:
            readers_asked.append(model)
        if isinstance(reader, Exception):
            raise reader
        return reader

    monkeypatch.setattr(lemonade_client, "resolve_ctx_size", sized)
    monkeypatch.setattr(lemonade_client, "vision_reader", pick)
    monkeypatch.setattr(lemonade_client, "LemonadeClient", lambda **_k: object())
    upstream.install(monkeypatch)
    client = _daemon_test_client(
        _StubRegistry(base_url="http://sidecar", known=("gaia",))
    )
    kwargs = {"json": body} if not isinstance(body, bytes) else {"content": body}
    response = client.post(f"/v1/gaia/{path}", headers=_auth(), **kwargs)
    return response, asked


def _sent_json(upstream):
    assert len(upstream.sent) == 1
    return json.loads(upstream.sent[0])


@needs_fastapi
def test_a_turn_to_an_agent_that_takes_a_window_gets_the_sized_one(monkeypatch):
    upstream = _WindowUpstream(capabilities={"ctx_size": True})
    body = {"query": "hi", "run_id": "r1", "model": "Qwen4-35B-A3B-GGUF"}
    response, asked = _send_turn(monkeypatch, upstream, body)
    assert response.status_code == 200
    assert asked == ["Qwen4-35B-A3B-GGUF"]
    assert _sent_json(upstream) == {**body, "ctx_size": 131072}


@needs_fastapi
@pytest.mark.parametrize(
    "capabilities", [{}, {"ctx_size": False}, {"ctx_size": "yes"}, {"ctx_size": 1}]
)
def test_an_agent_that_does_not_list_the_window_gets_the_body_unchanged(
    monkeypatch, capabilities
):
    """gaiapy's request model 422s on a field it doesn't know."""
    upstream = _WindowUpstream(capabilities=capabilities)
    body = {"query": "hi", "model": "Gemma-4-E4B-it-GGUF"}
    response, asked = _send_turn(monkeypatch, upstream, body)
    assert response.status_code == 200
    assert asked == []
    assert _sent_json(upstream) == body


@needs_fastapi
@pytest.mark.parametrize(
    "body",
    [
        {"query": "hi", "model": "Gemma-4-E4B-it-GGUF", "ctx_size": 32768},
        {"query": "hi", "model": "Gemma-4-E4B-it-GGUF", "ctx_size": None},
        {"query": "hi"},
        {"query": "hi", "model": ""},
        {"query": "hi", "model": 7},
        {"query": "hi", "model": "fireworks.deepseek-v4p1-flash"},
        {"query": "hi", "model": "amd.DeepSeek-V4.1-Flash"},
        {"query": "hi", "model": "hybrid"},
        ["not", "an", "object"],
    ],
)
def test_bodies_with_no_local_model_or_a_window_already_are_left_alone(
    monkeypatch, body
):
    upstream = _WindowUpstream(capabilities={"ctx_size": True})
    response, asked = _send_turn(monkeypatch, upstream, body)
    assert response.status_code == 200
    assert asked == []
    assert _sent_json(upstream) == body
    names_a_model = isinstance(body, dict) and isinstance(body.get("model"), str)
    if not (names_a_model and body["model"]):
        assert upstream.version_asked == 0


@needs_fastapi
def test_a_body_that_is_not_json_is_relayed_as_sent(monkeypatch):
    upstream = _WindowUpstream(capabilities={"ctx_size": True})
    response, asked = _send_turn(monkeypatch, upstream, b"\xff{not json")
    assert response.status_code == 200
    assert asked == [] and upstream.sent == [b"\xff{not json"]


@needs_fastapi
def test_only_a_query_gets_a_window(monkeypatch):
    upstream = _WindowUpstream(capabilities={"ctx_size": True})
    body = {"model": "Gemma-4-E4B-it-GGUF"}
    response, asked = _send_turn(monkeypatch, upstream, body, path="query/r1/cancel")
    assert response.status_code == 200
    assert asked == [] and _sent_json(upstream) == body


@needs_fastapi
@pytest.mark.parametrize("version_body", [["a", "list"], "text", {"capabilities": 3}])
def test_a_malformed_version_reply_adds_no_window(monkeypatch, version_body):
    upstream = _WindowUpstream(version_body=version_body)
    body = {"query": "hi", "model": "Gemma-4-E4B-it-GGUF"}
    response, asked = _send_turn(monkeypatch, upstream, body)
    assert response.status_code == 200
    assert asked == [] and _sent_json(upstream) == body


@needs_fastapi
def test_a_version_that_does_not_answer_leaves_the_turn_to_report_it(monkeypatch):
    import httpx

    upstream = _WindowUpstream(version_error=httpx.ConnectError("refused"))
    body = {"query": "hi", "model": "Gemma-4-E4B-it-GGUF"}
    response, asked = _send_turn(monkeypatch, upstream, body)
    assert response.status_code == 200
    assert asked == [] and _sent_json(upstream) == body


@needs_fastapi
def test_a_window_that_cannot_be_worked_out_stops_the_turn_loudly(monkeypatch):
    from gaia.llm.lemonade_client import LemonadeClientError

    upstream = _WindowUpstream(capabilities={"ctx_size": True})
    body = {"query": "hi", "model": "Gemma-4-E4B-it-GGUF"}
    response, _ = _send_turn(
        monkeypatch, upstream, body, window=LemonadeClientError("can't read memory")
    )
    assert response.status_code == 502
    detail = response.json()["detail"]
    assert "Gemma-4-E4B-it-GGUF" in detail and "can't read memory" in detail
    assert upstream.sent == []


# ── The model that reads a terminal-app turn's pictures (#9960) ─────────────

_CLOUD = "fireworks.deepseek-v4p1-flash"


@needs_fastapi
def test_a_cloud_turn_to_gaiacpp_gets_the_local_reading_model(monkeypatch):
    upstream = _WindowUpstream(capabilities={"vision_model": True})
    body = {"query": "what is in shot.png?", "model": _CLOUD}
    readers = []
    response, asked = _send_turn(monkeypatch, upstream, body, readers_asked=readers)
    assert response.status_code == 200
    assert readers == [_CLOUD] and asked == []
    assert _sent_json(upstream) == {**body, "vision_model": "Gemma-4-E4B-it-GGUF"}


@needs_fastapi
def test_with_no_reader_downloaded_gaiacpp_is_told_why(monkeypatch):
    upstream = _WindowUpstream(capabilities={"vision_model": True})
    body = {"query": "hi", "model": _CLOUD}
    why = "GAIA can't read this image yet: download Gemma."
    response, _ = _send_turn(monkeypatch, upstream, body, reader=(None, why))
    assert response.status_code == 200
    sent = _sent_json(upstream)
    assert sent == {**body, "vision_unavailable": why}
    assert "vision_model" not in sent, "the picture must not go to the chat model"


@needs_fastapi
def test_a_local_turn_gets_window_and_reader_from_one_version_call(monkeypatch):
    upstream = _WindowUpstream(capabilities={"ctx_size": True, "vision_model": True})
    body = {"query": "hi", "model": "Qwen4-35B-A3B-GGUF"}
    response, _ = _send_turn(
        monkeypatch, upstream, body, reader=("Qwen4-35B-A3B-GGUF", None)
    )
    assert response.status_code == 200
    assert upstream.version_asked == 1
    assert _sent_json(upstream) == {
        **body,
        "ctx_size": 131072,
        "vision_model": "Qwen4-35B-A3B-GGUF",
    }


@needs_fastapi
@pytest.mark.parametrize(
    "extra",
    [
        {"vision_model": "Qwen3-VL-4B-Instruct-GGUF"},
        {"vision_unavailable": "Image reading is off."},
        {"vision_model": None},
    ],
)
def test_a_reader_the_client_chose_is_never_replaced(monkeypatch, extra):
    """The Agent UI sends its own pick; the daemon must not overwrite it."""
    upstream = _WindowUpstream(capabilities={"vision_model": True})
    body = {"query": "hi", "model": _CLOUD, **extra}
    readers = []
    response, _ = _send_turn(monkeypatch, upstream, body, readers_asked=readers)
    assert response.status_code == 200
    assert readers == [] and upstream.version_asked == 0
    assert _sent_json(upstream) == body


@needs_fastapi
@pytest.mark.parametrize(
    "capabilities",
    [{}, {"vision_model": False}, {"vision_model": "yes"}, {"vision_model": 1}],
)
def test_an_agent_that_does_not_list_the_reader_gets_none(monkeypatch, capabilities):
    """gaiapy picks its own reader and 422s on the field."""
    upstream = _WindowUpstream(capabilities=capabilities)
    body = {"query": "hi", "model": _CLOUD}
    readers = []
    response, _ = _send_turn(monkeypatch, upstream, body, readers_asked=readers)
    assert response.status_code == 200
    assert readers == []
    assert _sent_json(upstream) == body


@needs_fastapi
@pytest.mark.parametrize("body", [{"query": "hi"}, {"query": "hi", "model": " "}])
def test_a_turn_that_names_no_model_gets_no_reader(monkeypatch, body):
    upstream = _WindowUpstream(capabilities={"vision_model": True})
    readers = []
    response, _ = _send_turn(monkeypatch, upstream, body, readers_asked=readers)
    assert response.status_code == 200
    assert readers == [] and _sent_json(upstream) == body


@needs_fastapi
def test_a_reader_that_cannot_be_worked_out_stops_the_turn_loudly(monkeypatch):
    from gaia.llm.lemonade_client import LemonadeClientError

    upstream = _WindowUpstream(capabilities={"vision_model": True})
    body = {"query": "hi", "model": _CLOUD}
    response, _ = _send_turn(
        monkeypatch, upstream, body, reader=LemonadeClientError("config unreadable")
    )
    assert response.status_code == 502
    detail = response.json()["detail"]
    assert "reads pictures" in detail and "config unreadable" in detail
    assert upstream.sent == []
