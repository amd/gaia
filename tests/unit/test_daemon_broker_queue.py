# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A queued model-slot request is waiting, not dead — and is shown as waiting.

Covers the broker's queue semantics end to end against a real daemon app on an
ephemeral port:

- a wait lasts as long as the holder ahead is alive, with live queue updates,
  and ends early only on an explicit limit (no fixed 300 s 504);
- a requester that goes away leaves the queue instead of being granted a lease
  nobody uses;
- a holder that renews keeps its lease past the old fixed TTL;
- the user's turn leases at interactive priority, and the queued state reaches
  the turn's own event stream while it waits;
- a wait on this process's own per-model lock is reported and cancellable too.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from contextlib import contextmanager
from typing import List

import pytest
import requests

from gaia.daemon import broker_client, broker_routes
from gaia.daemon.app import create_app
from gaia.daemon.broker import (
    LeaseNotHeldError,
    LeaseTimeoutError,
    ModelSlotBroker,
)
from gaia.daemon.constants import (
    BROKER_TOKEN_ENV_VAR,
    BROKER_URL_ENV_VAR,
    LEASE_WAIT_LIMIT_ENV_VAR,
)

_TOKEN = "broker-queue-token"


class _Daemon:
    def __init__(self, broker: ModelSlotBroker, port: int):
        self.broker = broker
        self.url = f"http://127.0.0.1:{port}"

    def raw_lease(self, model, **body):
        return requests.post(
            f"{self.url}/host/v1/models/lease",
            json={"model": model, **body},
            headers={"Authorization": f"Bearer {_TOKEN}"},
            timeout=60,
        )

    def raw_release(self, lease_id):
        return requests.post(
            f"{self.url}/host/v1/models/lease/{lease_id}/release",
            headers={"Authorization": f"Bearer {_TOKEN}"},
            timeout=10,
        )

    def waiting(self) -> int:
        return len(self.broker.snapshot()["waiting"])

    def wait_until(self, check, what, timeout=5.0):
        deadline = time.time() + timeout
        while not check():
            assert time.time() < deadline, f"timed out waiting for {what}"
            time.sleep(0.02)


def _start_daemon(broker: ModelSlotBroker):
    uvicorn = pytest.importorskip("uvicorn")
    # Hand uvicorn a socket that is already bound: freeing a port and binding it
    # again later lets a parallel worker's daemon take it in between.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    app = create_app(
        token=_TOKEN,
        port=port,
        pid=os.getpid(),
        started_at=time.time(),
        broker=broker,
    )
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "test daemon did not come up"
    return server, thread, sock, _Daemon(broker, port)


@pytest.fixture
def daemon_factory(monkeypatch):
    """Start a real daemon app; point this process's broker client at it."""
    started = []

    def _make(broker=None):
        server, thread, sock, daemon = _start_daemon(broker or ModelSlotBroker())
        started.append((server, thread, sock))
        monkeypatch.setenv(BROKER_URL_ENV_VAR, daemon.url)
        monkeypatch.setenv(BROKER_TOKEN_ENV_VAR, _TOKEN)
        return daemon

    monkeypatch.delenv(LEASE_WAIT_LIMIT_ENV_VAR, raising=False)
    monkeypatch.setattr(broker_client, "_attached", None)
    monkeypatch.setattr(broker_client, "_broker_unsupported", False)
    broker_client._held.set(None)
    yield _make
    for server, thread, sock in started:
        server.should_exit = True
        thread.join(timeout=30)
        sock.close()
    broker_client._held.set(None)


def _hold_in_thread(model, seconds, *, release_on=None, **lease_kwargs):
    """Hold a lease for *seconds*, or until the test signals an earlier release."""
    granted = threading.Event()
    released = {}

    def _run():
        with broker_client.model_lease(model, **lease_kwargs):
            granted.set()
            if release_on is None:
                time.sleep(seconds)
            else:
                release_on.wait(seconds)
            # Before the release: a waiter may be granted the instant it lands.
            released["at"] = time.monotonic()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    assert granted.wait(10), "holder never got its lease"
    return thread, released


# ── A1: a busy queue is not a broken daemon ─────────────────────────────────


@pytest.mark.allow_network
def test_a_queued_lease_waits_past_the_old_ceiling_while_the_holder_lives(
    daemon_factory, monkeypatch
):
    """Before: the wait hit a fixed ceiling and failed with 504 + "check the
    daemon logs" while the holder was still working. Shrinking that ceiling to
    1 s makes the 300 s symptom reproducible in a unit test."""
    monkeypatch.setattr(broker_routes, "DEFAULT_LEASE_WAIT_TIMEOUT_S", 1.0)
    daemon_factory()
    holder, released = _hold_in_thread("holder-model", 3.0)
    updates: List[dict] = []

    lease = broker_client.acquire_lease("waiter-model", on_update=updates.append)

    assert lease["model"] == "waiter-model"
    assert time.monotonic() >= released["at"], "granted while the holder held it"
    assert updates, "the waiter heard nothing while queued"
    assert updates[0]["position"] == 1
    assert updates[0]["holder_model"] == "holder-model"
    assert updates[-1]["waited_s"] > updates[0]["waited_s"]
    broker_client.release_lease(lease["lease_id"])
    holder.join(10)


@pytest.mark.allow_network
def test_model_lease_waits_out_a_busy_holder_instead_of_failing(
    daemon_factory, monkeypatch
):
    """The A1 symptom through the API every caller uses: on main this raised
    BrokerUnavailableError (HTTP 504, "Check `gaia daemon logs`")."""
    monkeypatch.setattr(broker_routes, "DEFAULT_LEASE_WAIT_TIMEOUT_S", 1.0)
    daemon_factory()
    holder, released = _hold_in_thread("holder-model", 3.0)

    with broker_client.model_lease("waiter-model") as lease:
        assert lease is not None
        assert time.monotonic() >= released["at"]
    holder.join(10)


@pytest.mark.allow_network
def test_an_explicit_wait_limit_fails_with_where_the_request_stood(
    daemon_factory, monkeypatch
):
    daemon_factory()
    holder, _ = _hold_in_thread("holder-model", 3.0)
    monkeypatch.setenv(LEASE_WAIT_LIMIT_ENV_VAR, "1")

    with pytest.raises(broker_client.BrokerUnavailableError) as err:
        broker_client.acquire_lease("waiter-model")

    msg = str(err.value)
    assert err.value.status_code == 504
    assert "#1 of 1 waiting" in msg and "holder-model" in msg
    assert "busy, not broken" in msg
    assert LEASE_WAIT_LIMIT_ENV_VAR in msg
    assert "gaia daemon logs" not in msg
    holder.join(10)


@pytest.mark.allow_network
def test_a_daemon_that_goes_silent_mid_queue_is_reported_as_down(monkeypatch):
    """Queued updates arrive every few seconds; silence means the daemon died."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def _serve_headers_then_hang():
        conn, _ = listener.accept()
        conn.recv(65536)
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
        )
        time.sleep(5)
        conn.close()

    threading.Thread(target=_serve_headers_then_hang, daemon=True).start()
    monkeypatch.setenv(BROKER_URL_ENV_VAR, f"http://127.0.0.1:{port}")
    monkeypatch.setenv(BROKER_TOKEN_ENV_VAR, _TOKEN)
    monkeypatch.setattr(broker_client, "STREAM_IDLE_TIMEOUT_S", 1.0)

    started = time.monotonic()
    with pytest.raises(broker_client.BrokerUnavailableError) as err:
        broker_client.acquire_lease("m")

    assert time.monotonic() - started < 4
    assert "stopped answering" in str(err.value)
    listener.close()


@pytest.mark.allow_network
@pytest.mark.parametrize(
    "lines",
    [
        [b"{not json"],
        [b"[1, 2]"],
        [b'"granted"'],
        [b'{"event": "queued", "position": 1, "queue_length": 1}', b"\xff\xfe"],
    ],
    ids=["garbled", "array", "bare-string", "garbage-after-queued"],
)
def test_an_unreadable_queue_update_is_a_broker_error(monkeypatch, lines):
    """A corrupt stream line names the daemon, not a raw parse error."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def _serve(conn_lines=lines):
        conn, _ = listener.accept()
        conn.recv(65536)
        body = b"".join(line + b"\n" for line in conn_lines)
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        )
        time.sleep(2)
        conn.close()

    threading.Thread(target=_serve, daemon=True).start()
    monkeypatch.setenv(BROKER_URL_ENV_VAR, f"http://127.0.0.1:{port}")
    monkeypatch.setenv(BROKER_TOKEN_ENV_VAR, _TOKEN)
    monkeypatch.setattr(broker_client, "STREAM_IDLE_TIMEOUT_S", 1.0)
    updates = []

    with pytest.raises(broker_client.BrokerUnavailableError) as err:
        broker_client.acquire_lease("m", on_update=updates.append)

    assert "gaia daemon logs" in str(err.value)
    assert not err.value.unreachable  # a bad line is not a reason to re-attach
    assert len(updates) == len(lines) - 1
    listener.close()


# ── A2: a requester that goes away leaves the queue ─────────────────────────


@pytest.mark.allow_network
def test_a_waiter_that_disconnects_is_never_granted_the_slot(daemon_factory):
    """Before: the dead waiter got the lease on release and held the slot for
    nobody, so the next request hung until it timed out."""
    daemon = daemon_factory()
    first = daemon.raw_lease("holder-model")
    assert first.status_code == 200

    sock = socket.create_connection(("127.0.0.1", int(daemon.url.rsplit(":", 1)[1])))
    body = json.dumps({"model": "abandoned-model"}).encode()
    sock.sendall(
        b"POST /host/v1/models/lease HTTP/1.1\r\nHost: x\r\n"
        b"Authorization: Bearer " + _TOKEN.encode() + b"\r\n"
        b"Content-Type: application/json\r\n"
        b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
    )
    daemon.wait_until(lambda: daemon.waiting() == 1, "the waiter to queue")
    sock.close()  # Ctrl+C, Esc, process exit
    daemon.wait_until(lambda: daemon.waiting() == 0, "the dead waiter to leave")

    daemon.raw_release(first.json()["lease_id"])
    third = daemon.raw_lease("next-model", timeout=3)

    assert third.status_code == 200, third.text
    assert third.json()["model"] == "next-model"


@pytest.mark.allow_network
def test_cancelling_a_streaming_wait_leaves_the_queue(daemon_factory):
    daemon = daemon_factory()
    holder, _ = _hold_in_thread("holder-model", 4.0)
    cancel = threading.Event()
    outcome = {}

    def _wait():
        with broker_client.lease_cancel_scope(cancel):
            try:
                broker_client.acquire_lease("waiter-model")
            except broker_client.LeaseWaitCancelled as e:
                outcome["cancelled"] = e

    waiter = threading.Thread(target=_wait, daemon=True)
    waiter.start()
    daemon.wait_until(lambda: daemon.waiting() == 1, "the waiter to queue")
    cancel.set()
    waiter.join(5)

    assert "cancelled" in outcome, "the cancel did not end the wait"
    daemon.wait_until(lambda: daemon.waiting() == 0, "the waiter to leave")
    holder.join(10)


# ── A3: a renewing holder keeps its lease ───────────────────────────────────


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_a_renewed_lease_outlives_the_fixed_ttl():
    """Before: a 900 s TTL reclaimed a lease mid-generation for a call allowed
    3600 s, and the holder's release then failed with 409."""
    clock = _Clock()
    broker = ModelSlotBroker(lease_ttl_s=900, heartbeat_ttl_s=60, time_fn=clock)
    lease = broker.acquire("m", renewable=True, max_hold_s=3600)

    for _ in range(80):  # 2400 s of a long generation, renewing every 30 s
        clock.t += 30
        broker.renew(lease.lease_id)

    with pytest.raises(LeaseTimeoutError):
        broker.acquire("other", timeout=0)
    broker.release(lease.lease_id)


def test_a_lease_whose_holder_stops_renewing_is_reclaimed():
    clock = _Clock()
    broker = ModelSlotBroker(heartbeat_ttl_s=60, time_fn=clock)
    lease = broker.acquire("m", renewable=True)
    clock.t += 61

    assert broker.acquire("other", timeout=0).model == "other"
    with pytest.raises(LeaseNotHeldError):
        broker.renew(lease.lease_id)


def test_a_renewing_holder_is_still_capped():
    clock = _Clock()
    broker = ModelSlotBroker(heartbeat_ttl_s=60, max_hold_s=600, time_fn=clock)
    lease = broker.acquire("m", renewable=True)
    for _ in range(20):
        clock.t += 30
        if clock.t - 1000 < 600:
            broker.renew(lease.lease_id)

    assert broker.acquire("other", timeout=0).model == "other"


def test_a_lease_from_a_client_that_does_not_renew_keeps_the_fixed_ttl():
    clock = _Clock()
    broker = ModelSlotBroker(lease_ttl_s=900, heartbeat_ttl_s=60, time_fn=clock)
    broker.acquire("m")
    clock.t += 899

    with pytest.raises(LeaseTimeoutError):
        broker.acquire("other", timeout=0)


@pytest.mark.allow_network
def test_model_lease_renews_while_held(daemon_factory, monkeypatch):
    """A holder that runs past the heartbeat TTL keeps the slot end to end."""
    # The broker advances only 1.2 s, too little for a second queue update.
    # Keep the real socket alive across all four bounded waits below.
    monkeypatch.setattr(broker_client, "STREAM_IDLE_TIMEOUT_S", 180.0)
    clock = _Clock()
    broker = ModelSlotBroker(lease_ttl_s=1.0, heartbeat_ttl_s=0.4, time_fn=clock)
    daemon = daemon_factory(broker)
    granted = []

    def _wait_in_queue():
        granted.append(broker_client.acquire_lease("waiter-model"))

    waiter = threading.Thread(target=_wait_in_queue, daemon=True)
    with broker_client.model_lease("holder-model", max_hold_s=30) as lease:
        assert lease["renew_interval_s"] <= broker.heartbeat_ttl_s / 2
        waiter.start()
        daemon.wait_until(
            lambda: daemon.waiting() == 1, "the waiter to queue", timeout=30
        )
        for _ in range(4):  # 1.2 s on the broker's clock: past both TTLs
            # Only the test moves the clock, so a slow runner can't expire the lease.
            clock.t += 0.3
            daemon.wait_until(
                lambda: broker.snapshot()["active"]["expires_in_s"]
                == pytest.approx(0.4),
                "the holder to renew its lease",
                timeout=30,  # only bounds a hang; the lease can't lapse meanwhile
            )
        active = broker.snapshot()["active"]
        assert active["lease_id"] == lease["lease_id"], "reclaimed mid-hold"
        assert not granted, "the slot was handed over mid-hold"

    waiter.join(30)
    assert granted, "the waiter never got the released slot"
    broker_client.release_lease(granted[0]["lease_id"])


# ── A4: priority and the user's stream ──────────────────────────────────────


@pytest.mark.allow_network
def test_the_queued_state_reaches_the_turns_listener_while_it_waits(
    daemon_factory,
):
    """Before: the wait notice fired after the grant, and only to stdout."""
    daemon_factory()
    granted = threading.Event()
    heard_queued = threading.Event()
    events: List[dict] = []

    def _hold():
        with broker_client.model_lease("holder-model"):
            granted.set()
            # Release only once the waiter has heard it is queued, so the
            # order is fixed by the events, not by a clock.
            assert heard_queued.wait(30), "the waiter never heard it was queued"
            events.append({"event": "holder-released"})

    holder = threading.Thread(target=_hold, daemon=True)
    holder.start()
    assert granted.wait(10), "holder never got its lease"

    def _listen(event):
        events.append(dict(event))
        if event["event"] == "queued":
            heard_queued.set()

    with broker_client.lease_wait_listener(_listen):
        with broker_client.model_lease("waiter-model"):
            pass
    holder.join(10)

    kinds = [e["event"] for e in events]
    assert kinds[0] == "queued", kinds
    assert kinds.index("queued") < kinds.index("holder-released"), kinds
    assert events[0]["scope"] == "daemon" and events[0]["position"] == 1
    assert kinds[-1] == "granted" and events[-1]["waited_s"] > 0, kinds


@pytest.mark.allow_network
def test_an_interactive_turn_leases_at_interactive_priority(daemon_factory):
    daemon = daemon_factory()
    holder, _ = _hold_in_thread("holder-model", 2.0)
    seen = {}

    def _side_work():
        # A plain thread starts with a fresh context: background, like the
        # memory extraction a turn kicks off.
        seen["side"] = broker_client.current_priority()

    def _turn():
        with broker_client.interactive_turn():
            seen["turn"] = broker_client.current_priority()
            side = threading.Thread(target=_side_work)
            side.start()
            side.join()
            with broker_client.model_lease("turn-model"):
                pass

    turn = threading.Thread(target=_turn, daemon=True)
    turn.start()
    daemon.wait_until(lambda: daemon.waiting() == 1, "the turn to queue")
    assert daemon.broker.snapshot()["waiting"][0]["priority"] == "interactive"
    turn.join(10)
    holder.join(10)
    assert seen == {"turn": "interactive", "side": "background"}


# ── The in-process per-model lock ───────────────────────────────────────────


def _local_client():
    from gaia.llm.lemonade_client import LemonadeClient

    client = object.__new__(LemonadeClient)
    client.model_lease_priority = None
    client._model_metadata = {}
    client.log = logging.getLogger("test.lemonade")
    return client


def test_a_wait_on_this_processs_model_lock_is_reported_and_cancellable(
    monkeypatch,
):
    """Before: a second request blocked on an RLock with no status and no way
    out until the first finished."""
    monkeypatch.delenv(BROKER_URL_ENV_VAR, raising=False)
    monkeypatch.setattr(broker_client, "_attached", None)
    client = _local_client()
    holding, done = threading.Event(), threading.Event()

    def _hold():
        with client._model_slot_lease("local-model"):
            holding.set()
            done.wait(10)

    threading.Thread(target=_hold, daemon=True).start()
    assert holding.wait(5)
    events: List[dict] = []
    cancel = threading.Event()
    outcome = {}

    def _second():
        with broker_client.lease_wait_listener(events.append):
            with broker_client.lease_cancel_scope(cancel):
                try:
                    with client._model_slot_lease("local-model"):
                        outcome["entered"] = True
                except broker_client.LeaseWaitCancelled as e:
                    outcome["cancelled"] = e

    second = threading.Thread(target=_second, daemon=True)
    second.start()
    deadline = time.time() + 5
    while not events and time.time() < deadline:
        time.sleep(0.02)
    cancel.set()
    second.join(5)
    done.set()

    assert events and events[0]["event"] == "queued"
    assert events[0]["scope"] == "process"
    assert "cancelled" in outcome and "entered" not in outcome


# ── Review follow-ups: races, ownership, privacy ────────────────────────────


@pytest.mark.allow_network
def test_a_cancel_that_arrives_with_the_grant_gives_the_slot_back(daemon_factory):
    """The grant line can be the first one read after a cancel; keeping that
    lease would idle the slot for every process until the heartbeat TTL."""
    daemon = daemon_factory()
    cancel = threading.Event()
    cancel.set()

    with broker_client.lease_cancel_scope(cancel):
        with pytest.raises(broker_client.LeaseWaitCancelled):
            broker_client.acquire_lease("m")

    daemon.wait_until(
        lambda: daemon.broker.snapshot()["active"] is None, "the lease to go back"
    )


def test_only_the_holder_can_renew_or_release_and_no_lease_id_leaks():
    broker = ModelSlotBroker()
    lease = broker.acquire("m", holder="email", renewable=True)

    for call in (broker.renew, broker.release):
        with pytest.raises(LeaseNotHeldError):
            call(lease.lease_id, holder="other-agent")
        # A guessed id must not be answered with the real one.
        with pytest.raises(LeaseNotHeldError) as err:
            call("wrong-id", holder="email")
        assert lease.lease_id not in str(err.value)
    broker.release(lease.lease_id, holder="email")


@pytest.mark.allow_network
def test_the_queue_route_shows_who_waits_without_lease_ids(daemon_factory):
    daemon = daemon_factory()
    held = daemon.raw_lease("holder-model").json()

    r = requests.get(
        f"{daemon.url}/host/v1/models/queue",
        headers={"Authorization": f"Bearer {_TOKEN}"},
        timeout=10,
    )

    assert r.status_code == 200
    assert r.json()["active"]["model"] == "holder-model"
    assert held["lease_id"] not in r.text
    daemon.raw_release(held["lease_id"])


def test_a_raising_queue_callback_never_leaves_a_dead_waiter_behind():
    broker = ModelSlotBroker()
    held = broker.acquire("holder")

    def _boom(_status):
        raise RuntimeError("listener failed")

    with pytest.raises(RuntimeError):
        broker.acquire("waiter", on_update=_boom)

    assert broker.snapshot()["waiting"] == []
    broker.release(held.lease_id)
    assert broker.acquire("next", timeout=0).model == "next"


def test_a_heartbeat_that_cannot_renew_says_the_lease_will_lapse(monkeypatch, caplog):
    calls = []

    def _no_credential(lease_id, **_kw):
        calls.append(lease_id)
        raise broker_client.BrokerUnavailableError("credential file is gone")

    monkeypatch.setattr(broker_client, "renew_lease", _no_credential)
    beat = broker_client._Heartbeat(
        {"lease_id": "L1", "model": "m", "renew_interval_s": 0.05}
    )
    deadline = time.time() + 5
    while "cannot renew" not in caplog.text and time.time() < deadline:
        time.sleep(0.02)
    beat.stop()

    assert calls == ["L1"], "the heartbeat kept going after it lost its credential"
    assert "lapses after the broker's heartbeat TTL" in caplog.text


# ── Second review: background work, heartbeat races, hung holders ──────────


def test_background_indexing_outlives_its_turn_without_inheriting_its_stop():
    """An index job runs on after the turn that started it. The turn's end sets
    its cancel, so a job that inherited it failed every later model lease."""
    from gaia.agents.tools import rag_tools

    gate, seen = threading.Event(), {}

    class _SlowRag:
        def index_document(self, path, progress_callback=None, wait_callback=None):
            gate.wait(5)
            seen["priority"] = broker_client.current_priority()
            try:
                broker_client.check_cancelled("the embedder")
                seen["cancelled"] = False
            except broker_client.LeaseWaitCancelled:
                seen["cancelled"] = True
            return {"success": True}

    turn_stop = threading.Event()
    rag = _SlowRag()
    with broker_client.interactive_turn(cancel=turn_stop):
        result, job = rag_tools._index_within_budget(rag, "doc.pdf", budget=0)
    assert result is None  # still indexing when the turn ends
    turn_stop.set()  # the turn's normal end
    gate.set()
    assert job.done.wait(5)

    assert seen == {"priority": "background", "cancelled": False}


def test_a_renewal_that_lands_after_the_release_is_not_reported_as_lost(
    monkeypatch, caplog
):
    in_flight, released, done = threading.Event(), threading.Event(), threading.Event()

    def _slow_renew(lease_id, **_kw):
        in_flight.set()
        released.wait(5)  # the holder releases while this renewal is in flight
        done.set()
        return 409, "lease 'L1' is not a lease this caller holds"

    monkeypatch.setattr(broker_client, "renew_lease", _slow_renew)
    beat = broker_client._Heartbeat(
        {"lease_id": "L1", "model": "m", "renew_interval_s": 0.01}
    )
    assert in_flight.wait(5)
    beat.stop()
    released.set()
    assert done.wait(5)
    time.sleep(0.1)

    assert "lost the model-slot lease" not in caplog.text


def test_a_hung_holder_that_keeps_renewing_is_reclaimed_at_its_own_budget():
    """Renewal proves the process is alive, not that its request progresses.
    A holder wedged past its own call budget must not keep the slot for hours."""
    clock = _Clock()
    broker = ModelSlotBroker(heartbeat_ttl_s=60, time_fn=clock)
    lease = broker.acquire("m", renewable=True, max_hold_s=1200)
    for _ in range(40):  # renews every 30 s, forever
        clock.t += 30
        try:
            broker.renew(lease.lease_id)
        except LeaseNotHeldError:
            break

    assert clock.t - 1000 <= 1200 + 30
    assert broker.acquire("other", timeout=0).model == "other"


def test_a_renewing_holder_that_declares_no_budget_keeps_mains_900s_cap():
    clock = _Clock()
    broker = ModelSlotBroker(lease_ttl_s=900, heartbeat_ttl_s=60, time_fn=clock)
    lease = broker.acquire("m", renewable=True)
    for _ in range(60):  # renews every 30 s, forever
        clock.t += 30
        try:
            broker.renew(lease.lease_id)
        except LeaseNotHeldError:
            break

    assert clock.t - 1000 <= 900 + 30
    assert broker.acquire("other", timeout=0).model == "other"


def test_a_declared_budget_is_still_held_to_the_brokers_ceiling():
    clock = _Clock()
    broker = ModelSlotBroker(heartbeat_ttl_s=60, max_hold_s=600, time_fn=clock)
    lease = broker.acquire("m", renewable=True, max_hold_s=10_000)

    assert lease.max_hold_s == 600


def test_a_lemonade_request_declares_its_own_call_budget(monkeypatch):
    from gaia.llm import lemonade_client

    seen = {}

    @contextmanager
    def _record(model, **kwargs):
        seen.update(kwargs)
        yield None

    monkeypatch.setattr(broker_client, "model_lease", _record)
    monkeypatch.setattr(lemonade_client, "request_budget_seconds", lambda: 2048)
    # The lease budget must track the bounded drain, including test overrides.
    monkeypatch.setattr(lemonade_client.stream_watchdog, "DRAIN_LIMIT_S", 17)
    deadline = lemonade_client.RetryPolicy.from_env().deadline
    margin = lemonade_client.LEASE_LOAD_MARGIN_S
    drain = lemonade_client.stream_watchdog.DRAIN_LIMIT_S
    client = _local_client()

    with client._model_slot_lease("local-model"):
        pass
    assert seen["max_hold_s"] == 2048 + deadline + margin + drain

    # An explicit per-call timeout is what bounds that call, not the default.
    with client._model_slot_lease("local-model", request_timeout=5000):
        pass
    assert seen["max_hold_s"] == 5000 + deadline + margin + drain


def test_background_work_is_not_starved_by_a_stream_of_turns():
    from gaia.daemon.broker import AGING_S

    clock = _Clock()
    broker = ModelSlotBroker(time_fn=clock)
    held = broker.acquire("m")
    order = []

    def _wait(model, priority):
        order.append(broker.acquire(model, priority=priority).model)

    background = threading.Thread(
        target=_wait, args=("brief", "background"), daemon=True
    )
    background.start()
    _until(lambda: len(broker.snapshot()["waiting"]) == 1)
    clock.t += AGING_S + 1  # the background request has waited ten minutes
    turn = threading.Thread(target=_wait, args=("turn", "interactive"), daemon=True)
    turn.start()
    _until(lambda: len(broker.snapshot()["waiting"]) == 2)

    broker.release(held.lease_id)
    _until(lambda: order)
    assert order == ["brief"], "a fresh turn jumped a request queued ten minutes"
    broker.release(broker._active.lease_id)
    turn.join(5)
    assert not turn.is_alive()


def _until(check, timeout=5.0):
    deadline = time.time() + timeout
    while not check():
        assert time.time() < deadline
        time.sleep(0.01)


def test_the_wait_limit_also_caps_a_wait_on_this_processs_model_lock(monkeypatch):
    monkeypatch.delenv(BROKER_URL_ENV_VAR, raising=False)
    monkeypatch.setattr(broker_client, "_attached", None)
    monkeypatch.setenv(LEASE_WAIT_LIMIT_ENV_VAR, "0.5")
    client = _local_client()
    holding, done = threading.Event(), threading.Event()

    def _hold():
        with client._model_slot_lease("capped-model"):
            holding.set()
            done.wait(10)

    threading.Thread(target=_hold, daemon=True).start()
    assert holding.wait(5)
    started = time.monotonic()
    try:
        with pytest.raises(broker_client.BrokerUnavailableError) as err:
            with client._model_slot_lease("capped-model"):
                pass
    finally:
        done.set()

    assert time.monotonic() - started < 3
    assert LEASE_WAIT_LIMIT_ENV_VAR in str(err.value)


@pytest.mark.allow_network
def test_a_scoped_wait_limit_caps_work_that_must_not_wait_forever(daemon_factory):
    """Side work such as a chat title gives up instead of tying up a worker
    thread behind a long queue."""
    daemon_factory()
    holder, _ = _hold_in_thread("holder-model", 4.0)

    started = time.monotonic()
    with broker_client.lease_wait_limit(1.0):
        with pytest.raises(broker_client.BrokerUnavailableError) as err:
            with broker_client.model_lease("title-model"):
                pass

    assert time.monotonic() - started < 3
    assert err.value.status_code == 504
    assert LEASE_WAIT_LIMIT_ENV_VAR not in str(err.value)
    holder.join(10)


def test_a_scoped_wait_limit_also_caps_this_processs_model_lock(monkeypatch):
    monkeypatch.delenv(BROKER_URL_ENV_VAR, raising=False)
    monkeypatch.setattr(broker_client, "_attached", None)
    client = _local_client()
    holding, done = threading.Event(), threading.Event()

    def _hold():
        with client._model_slot_lease("scoped-model"):
            holding.set()
            done.wait(10)

    threading.Thread(target=_hold, daemon=True).start()
    assert holding.wait(5)
    started = time.monotonic()
    try:
        with broker_client.lease_wait_limit(0.5):
            with pytest.raises(broker_client.BrokerUnavailableError):
                with client._model_slot_lease("scoped-model"):
                    pass
    finally:
        done.set()
    assert time.monotonic() - started < 3


@pytest.mark.allow_network
@pytest.mark.parametrize("field", ["timeout", "max_hold_s"])
@pytest.mark.parametrize("value", ["NaN", "Infinity"])
def test_a_non_finite_wait_or_hold_is_refused(daemon_factory, field, value):
    """NaN compares false with everything, so it would quietly turn a cap off."""
    daemon = daemon_factory()
    r = requests.post(
        f"{daemon.url}/host/v1/models/lease",
        data='{"model": "m", "%s": %s}' % (field, value),
        headers={
            "Authorization": f"Bearer {_TOKEN}",
            "Content-Type": "application/json",
        },
        timeout=10,
    )
    assert r.status_code == 422, r.text


@pytest.mark.parametrize(
    "failure",
    [
        broker_client.BrokerUnavailableError(
            "the model-slot broker stopped answering while 'm' was queued"
        ),
        broker_client.BrokerUnavailableError(
            "GAIA_MODEL_LEASE_WAIT_S must be a number of seconds; got 'soon'"
        ),
    ],
    ids=["silent-mid-queue", "bad-env-value"],
)
def test_only_an_unreachable_daemon_triggers_a_reattach(monkeypatch, failure):
    """Re-discovering after a mid-queue silence or a config error would drop
    the request to the back of the line, or retry a request that cannot work."""
    monkeypatch.setattr(broker_client, "_attached", ("http://127.0.0.1:1", "t"))
    monkeypatch.setattr(broker_client, "_discovery_enabled", True)
    attempts = []

    def _acquire(model, **_kw):
        attempts.append(model)
        raise failure

    monkeypatch.setattr(broker_client, "acquire_lease", _acquire)
    monkeypatch.setattr(broker_client, "attach_broker_env", lambda: True)

    with pytest.raises(broker_client.BrokerUnavailableError):
        broker_client._acquire_with_reattach("m", None)

    assert attempts == ["m"], "re-queued after a failure that was not a stale attach"


def test_an_unreachable_daemon_still_triggers_one_reattach(monkeypatch):
    monkeypatch.setattr(broker_client, "_attached", ("http://127.0.0.1:1", "t"))
    monkeypatch.setattr(broker_client, "_discovery_enabled", True)
    attempts = []

    def _acquire(model, **_kw):
        attempts.append(model)
        if len(attempts) == 1:
            raise broker_client.BrokerUnavailableError(
                "could not reach the model-slot broker", unreachable=True
            )
        return {"lease_id": "L"}

    monkeypatch.setattr(broker_client, "acquire_lease", _acquire)
    monkeypatch.setattr(broker_client, "attach_broker_env", lambda: True)

    assert broker_client._acquire_with_reattach("m", None) == {"lease_id": "L"}
    assert attempts == ["m", "m"]


def test_the_in_process_broker_refuses_a_non_finite_hold():
    broker = ModelSlotBroker()
    for bad in (float("nan"), float("inf"), 0, -5):
        with pytest.raises(ValueError):
            broker.acquire("m", renewable=True, max_hold_s=bad)
    assert broker.snapshot()["waiting"] == []


@pytest.mark.parametrize(
    "error, unreachable",
    [
        (requests.exceptions.ConnectionError("refused"), True),
        (requests.exceptions.ConnectTimeout("no route"), True),
        (requests.exceptions.ReadTimeout("no headers after 310s"), False),
    ],
    ids=["refused", "connect-timeout", "read-timeout"],
)
def test_only_a_failed_connection_counts_as_an_unreachable_daemon(
    monkeypatch, error, unreachable
):
    """A daemon that accepted the request and then went quiet was reachable;
    re-attaching would re-queue the request at the back of the line."""
    monkeypatch.setenv(BROKER_URL_ENV_VAR, "http://127.0.0.1:1")
    monkeypatch.setenv(BROKER_TOKEN_ENV_VAR, _TOKEN)

    def _post(*_a, **_k):
        raise error

    monkeypatch.setattr(requests, "post", _post)

    with pytest.raises(broker_client.BrokerUnavailableError) as err:
        broker_client.acquire_lease("m")
    assert err.value.unreachable is unreachable


# ── An Agent UI upload queued for the embedder behind a chat ────────────────


def _rag_that_leases(model):
    """A RAGSDK stand-in whose index_document takes a real lease, like the embedder load."""

    class _Rag:
        def __init__(self, _config):
            pass

        def index_document(self, path, progress_callback=None, heartbeat=None):
            with broker_client.model_lease(model):
                return {"success": True, "num_chunks": 1}

    return _Rag


@pytest.mark.allow_network
def test_an_upload_queued_behind_a_chat_receives_queue_updates(
    daemon_factory, monkeypatch, tmp_path
):
    """The broker forwards queue updates to an upload while it waits."""
    import asyncio

    from gaia.ui import _chat_helpers as helpers

    daemon = daemon_factory()
    monkeypatch.setattr(broker_routes, "QUEUE_UPDATE_EVERY_S", 0.1)
    monkeypatch.setattr("gaia.rag.sdk.RAGSDK", _rag_that_leases("embed-model"))
    doc = tmp_path / "doc.txt"
    doc.write_text("content", encoding="utf-8")
    queued = threading.Event()
    real_listener = broker_client.lease_wait_listener

    def record_queue_updates(listener):
        def recorded(event):
            if event.get("event") == "queued":
                queued.set()
            listener(event)

        return real_listener(recorded)

    monkeypatch.setattr(broker_client, "lease_wait_listener", record_queue_updates)
    # The chat must still own the slot when we observe the queue update.
    # A fixed sleep can expire before a busy runner resumes this coroutine.
    release_chat = threading.Event()
    holder, released = _hold_in_thread("chat-model", 30, release_on=release_chat)

    async def run_upload():
        task = asyncio.create_task(helpers._index_document(doc))
        try:
            assert await asyncio.to_thread(
                queued.wait, 15
            ), "the upload never saw a queue update"
            assert "at" not in released, "the chat released its slot too soon"
            assert not task.done(), "indexed before the chat let go of the slot"
        finally:
            release_chat.set()
        return await asyncio.wait_for(task, 10)

    assert asyncio.run(run_upload()) == 1
    holder.join(10)
    assert not holder.is_alive()
    assert daemon.waiting() == 0


@pytest.mark.allow_network
def test_cancelling_an_upload_queued_behind_a_chat_leaves_the_queue(
    daemon_factory, monkeypatch, tmp_path
):
    import asyncio

    from gaia.ui import _chat_helpers as helpers

    daemon = daemon_factory()
    monkeypatch.setattr(broker_routes, "QUEUE_UPDATE_EVERY_S", 0.1)
    monkeypatch.setattr("gaia.rag.sdk.RAGSDK", _rag_that_leases("embed-model"))
    doc = tmp_path / "doc.txt"
    doc.write_text("content", encoding="utf-8")
    holder, _ = _hold_in_thread("chat-model", 6.0)
    posts = []
    real_post = requests.post

    def _counting_post(url, *a, **k):
        if url.endswith("/models/lease"):
            posts.append(url)
        return real_post(url, *a, **k)

    monkeypatch.setattr(requests, "post", _counting_post)

    async def _run():
        task = asyncio.create_task(helpers._index_document(doc))
        await asyncio.to_thread(
            daemon.wait_until, lambda: daemon.waiting() == 1, "the upload to queue"
        )
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run())
    daemon.wait_until(lambda: daemon.waiting() == 0, "the upload to leave the queue")
    assert len(posts) == 1, "Cancel was retried as a fresh lease request"
    holder.join(10)


@pytest.mark.allow_network
def test_an_upload_queued_behind_a_dead_holder_receives_queue_updates(
    daemon_factory, monkeypatch, tmp_path
):
    """A queued upload still receives broker updates before a dead lease expires."""
    import asyncio

    from gaia.ui import _chat_helpers as helpers

    daemon = daemon_factory(ModelSlotBroker(heartbeat_ttl_s=4.0))
    monkeypatch.setattr(broker_routes, "QUEUE_UPDATE_EVERY_S", 0.1)
    monkeypatch.setattr("gaia.rag.sdk.RAGSDK", _rag_that_leases("embed-model"))
    doc = tmp_path / "doc.txt"
    doc.write_text("content", encoding="utf-8")
    queued = threading.Event()
    real_listener = broker_client.lease_wait_listener

    def record_queue_updates(listener):
        def recorded(event):
            if event.get("event") == "queued":
                queued.set()
            listener(event)

        return real_listener(recorded)

    monkeypatch.setattr(broker_client, "lease_wait_listener", record_queue_updates)
    # Granted, then never renewed or released: its process died holding it.
    dead = daemon.raw_lease("chat-model", renewable=True)
    assert dead.status_code == 200, dead.text

    async def run_upload():
        task = asyncio.create_task(helpers._index_document(doc))
        assert await asyncio.to_thread(
            queued.wait, 5
        ), "the upload never saw a queue update"
        return await asyncio.wait_for(task, 15)

    assert asyncio.run(run_upload()) == 1
