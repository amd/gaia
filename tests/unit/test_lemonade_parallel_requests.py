# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Requests to a local model run side by side when Lemonade says it serves them.

Lemonade's ``/health`` reports per loaded model how many requests compute at
once (``parallel``). These tests pin how this process admits them: the gate
in front of each model, the capacity it reads, and that loads still run alone.
"""

from __future__ import annotations

import json
import threading
import time
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from unittest.mock import patch

import pytest

from gaia.llm import lemonade_client
from gaia.llm.lemonade_client import (
    LemonadeClient,
    LemonadeClientError,
    _capacity_from_parallel,
    _ModelRequestGate,
)

MODEL = "Qwen3-8B-GGUF"


def _client() -> LemonadeClient:
    return LemonadeClient(host="localhost", port=13305)


def _health(*entries) -> dict:
    return {"status": "ok", "all_models_loaded": list(entries)}


def _entry(name=MODEL, **parallel) -> dict:
    return (
        {"model_name": name, "parallel": parallel} if parallel else {"model_name": name}
    )


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(lemonade_client, "_PARALLEL_CAPACITY", {})
    monkeypatch.setattr(lemonade_client, "_LOCAL_REQUEST_LOCKS", {})
    monkeypatch.setattr(lemonade_client, "_MODEL_LOAD_LOCKS", {})


def _hold_in_thread(gate, capacity, entered, leave):
    def run():
        assert gate.acquire(capacity=capacity)
        entered.release()
        leave.wait(5.0)
        gate.release()

    t = threading.Thread(target=run)
    t.start()
    return t


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


def test_gate_admits_up_to_its_capacity():
    gate = _ModelRequestGate()
    entered, leave = threading.Semaphore(0), threading.Event()
    threads = [_hold_in_thread(gate, 2, entered, leave) for _ in range(2)]
    assert entered.acquire(timeout=2.0) and entered.acquire(timeout=2.0)
    assert gate.acquire(timeout=0.1, capacity=2) is False
    leave.set()
    for t in threads:
        t.join(2.0)
    assert gate.acquire(timeout=0.1, capacity=2) is True
    gate.release()


def test_gate_is_reentrant_per_thread():
    gate = _ModelRequestGate()
    assert gate.acquire()
    assert gate.acquire(capacity=4)
    gate.release()
    other = threading.Thread(target=lambda: result.append(gate.acquire(timeout=0.1)))
    result = []
    other.start()
    other.join(2.0)
    assert result == [False]  # still held once
    gate.release()
    assert gate.acquire(blocking=False)
    gate.release()


def test_capacity_one_waits_until_alone_and_holds_newcomers_back():
    gate = _ModelRequestGate()
    entered, leave = threading.Semaphore(0), threading.Event()
    sharer = _hold_in_thread(gate, 2, entered, leave)
    assert entered.acquire(timeout=2.0)
    alone_in = threading.Event()
    alone_leave = threading.Event()

    def alone():
        gate.acquire()
        alone_in.set()
        alone_leave.wait(5.0)
        gate.release()

    lone = threading.Thread(target=alone)
    lone.start()
    time.sleep(0.1)
    assert not alone_in.is_set()
    # A sharer arriving while the lone request waits queues behind it.
    assert gate.acquire(timeout=0.1, capacity=2) is False
    leave.set()
    sharer.join(2.0)
    assert alone_in.wait(2.0)
    assert gate.acquire(timeout=0.1, capacity=2) is False
    alone_leave.set()
    lone.join(2.0)


def test_gate_release_without_holding_raises():
    with pytest.raises(RuntimeError):
        _ModelRequestGate().release()


def test_two_requests_hold_the_local_lock_together():
    barrier = threading.Barrier(2, timeout=2.0)
    errors = []

    def request():
        try:
            with lemonade_client._holding_local_request_lock(MODEL, 2):
                barrier.wait()
        except threading.BrokenBarrierError as e:
            errors.append(e)

    threads = [threading.Thread(target=request) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5.0)
    assert errors == []


# ---------------------------------------------------------------------------
# Capacity from /health
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "parallel,capacity",
    [
        ({"requests": 4, "kv": "per_request", "verified": True}, 4),
        ({"requests": 4, "kv": "shared", "on_overflow": "queue"}, 4),
        ({"requests": 16, "kv": "paged", "on_overflow": "queue"}, 16),
        ({"requests": 4, "kv": "shared", "on_overflow": "error"}, 1),
        ({"requests": 3, "kv": "shared"}, 1),
        ({"kv": "paged", "on_overflow": "queue"}, 1),
        ({"requests": 1, "kv": "per_request"}, 1),
        ({"requests": True, "kv": "per_request"}, 1),
        ({"requests": "4", "kv": "per_request"}, 1),
        (None, 1),
        ([], 1),
    ],
)
def test_capacity_counts_only_requests_that_cannot_fail_each_other(parallel, capacity):
    assert _capacity_from_parallel(parallel) == capacity


def test_health_check_records_and_forgets_capacities():
    client = _client()
    loaded = _health(
        _entry(requests=4, kv="per_request"),
        _entry("Other-GGUF", requests=2, kv="shared"),
    )
    with patch.object(client, "_send_request", return_value=loaded):
        client.health_check()
    assert client.parallel_capacity(MODEL) == 4
    assert client.parallel_capacity(f"user.{MODEL}") == 4
    assert client.parallel_capacity("Other-GGUF") == 1
    with patch.object(
        client, "_send_request", return_value=_health(_entry("Other-GGUF"))
    ):
        client.health_check()
    assert client.parallel_capacity(MODEL) == 1


#: Real /health responses from lemond (Lemonade main at 0ae3353, 2026.52.0 dev)
#: serving a llama.cpp model on llama-server, loaded once with
#: ``parallel_requests: 2`` and once with Lemonade's default: recorded from the
#: server, not written by hand.
_RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "lemonade"


def _recorded_health(name: str) -> dict:
    return json.loads((_RECORDED / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "recording,capacity",
    [
        ("health_parallel_requests_2.json", 2),
        ("health_parallel_requests_default.json", 1),
    ],
    ids=["parallel_requests-2", "default-load"],
)
def test_a_recorded_lemonade_health_gives_the_capacity_the_model_was_loaded_with(
    recording, capacity
):
    health = _recorded_health(recording)
    (entry,) = health["all_models_loaded"]
    assert entry["parallel"]["verified"] is True  # read back from llama-server
    client = _client()
    with patch.object(client, "_send_request", return_value=health):
        client.health_check()
    assert client.parallel_capacity(entry["model_name"]) == capacity


def test_two_requests_share_a_model_its_recorded_health_serves_two_at_once():
    """Through the client's own lease, from the recorded parallel block."""
    health = _recorded_health("health_parallel_requests_2.json")
    model = health["all_models_loaded"][0]["model_name"]
    client = _client()
    with patch.object(client, "_send_request", return_value=health):
        client.health_check()
    shares, errors = [], []
    barrier = threading.Barrier(2, timeout=2.0)

    def _lease(_model, **kwargs):
        shares.append(kwargs["shares"])
        return nullcontext()

    def request():
        try:
            with client._model_slot_lease(model, shared=True):
                barrier.wait()  # both inside at once
        except threading.BrokenBarrierError as e:
            errors.append(e)

    with (
        patch.object(client, "cloud_model_provider", return_value=None),
        patch.object(client, "_is_cloud_model", return_value=False),
        patch("gaia.daemon.broker_client.model_lease", _lease),
    ):
        threads = [threading.Thread(target=request) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5.0)
    assert errors == []
    assert shares == [2, 2]


def test_a_model_never_seen_loaded_counts_as_one_without_a_request():
    client = _client()
    with patch.object(client, "_send_request") as send:
        assert client.parallel_capacity(MODEL) == 1
    send.assert_not_called()


def test_capacity_belongs_to_its_server():
    client, other = _client(), LemonadeClient(host="localhost", port=13306)
    with patch.object(
        client,
        "_send_request",
        return_value=_health(_entry(requests=4, kv="per_request")),
    ):
        client.health_check()
    assert other.parallel_capacity(MODEL) == 1


def test_a_failed_health_check_keeps_what_it_knew_and_raises():
    client = _client()
    with patch.object(
        client,
        "_send_request",
        return_value=_health(_entry(requests=4, kv="per_request")),
    ):
        client.health_check()
    with patch.object(client, "_send_request", side_effect=LemonadeClientError("down")):
        with pytest.raises(LemonadeClientError):
            client.health_check()
    assert client.parallel_capacity(MODEL) == 4


# ---------------------------------------------------------------------------
# Leases: inference shares, loads run alone
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("shared,capacity", [(True, 4), (False, 1)])
def test_only_a_shared_lease_asks_for_the_model_capacity(shared, capacity):
    client = _client()
    with patch.object(
        client,
        "_send_request",
        return_value=_health(_entry(requests=4, kv="per_request")),
    ):
        client.health_check()
    seen = {}

    def _lease(model, **kwargs):
        seen["shares"] = kwargs["shares"]
        return nullcontext()

    def _local(model, capacity=1):
        seen["capacity"] = capacity
        return nullcontext()

    with (
        patch.object(client, "cloud_model_provider", return_value=None),
        patch.object(client, "_is_cloud_model", return_value=False),
        patch("gaia.daemon.broker_client.model_lease", _lease),
        patch.object(lemonade_client, "_holding_local_request_lock", _local),
    ):
        with client._model_slot_lease(MODEL, shared=shared):
            pass
    assert seen == {"shares": capacity, "capacity": capacity}


def test_requests_sharing_a_model_never_load_it_at_once():
    client = _client()
    inside, most = [0], [0]
    count = threading.Lock()

    def _check_and_load(model, *, force, resize):
        with count:
            inside[0] += 1
            most[0] = max(most[0], inside[0])
        time.sleep(0.1)
        with count:
            inside[0] -= 1

    def request():
        with lemonade_client._holding_local_request_lock(MODEL, 2):
            client._ensure_model_loaded(MODEL)

    with (
        patch.object(client, "cloud_model_provider", return_value=None),
        patch.object(client, "_is_cloud_model", return_value=False),
        patch.object(client, "_fail_fast_if_engine_cannot_start"),
        patch.object(
            client, "_ensure_model_loaded_locked", side_effect=_check_and_load
        ),
    ):
        threads = [threading.Thread(target=request) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5.0)
    assert most[0] == 1


def test_a_load_or_unload_here_forgets_the_capacity():
    """After this process (re)loads a model its slots may differ, so requests
    run alone until the next /health says otherwise."""
    client = _client()
    four = _health(_entry(requests=4, kv="per_request"))
    for change in ("load", "unload"):
        with patch.object(client, "_send_request", return_value=four):
            client.health_check()
        assert client.parallel_capacity(MODEL) == 4
        if change == "load":
            with (
                patch.object(client, "cloud_model_provider", return_value=None),
                patch.object(client, "_is_cloud_model", return_value=False),
                patch.object(
                    client, "_saved_llamacpp_options", return_value=(None, None)
                ),
                patch.object(
                    client, "_post_load_with_transient_retry", return_value={}
                ),
            ):
                client.load_model(MODEL, auto_download=False, prompt=False)
        else:
            with patch.object(client, "_send_request", return_value={}):
                client.unload_model(MODEL)
        assert client.parallel_capacity(MODEL) == 1, change


# ---------------------------------------------------------------------------
# A load or unload never cuts off a reply sharing the model
# ---------------------------------------------------------------------------


def test_a_load_waits_for_the_threads_using_the_model_and_holds_newcomers():
    gate = _ModelRequestGate()
    entered, leave = threading.Semaphore(0), threading.Event()
    sharer = _hold_in_thread(gate, 2, entered, leave)
    assert entered.acquire(timeout=2.0)
    assert gate.acquire(capacity=2)
    gate.want_load()
    assert gate.begin_load(0.1) is False  # the sharer is mid-reply
    # Nobody new comes in while the load waits.
    result = []
    newcomer = threading.Thread(
        target=lambda: result.append(gate.acquire(timeout=0.1, capacity=2))
    )
    newcomer.start()
    newcomer.join(2.0)
    assert result == [False]
    leave.set()
    sharer.join(2.0)
    assert gate.begin_load(2.0) is True
    gate.end_load()
    gate.release()


def test_threads_stepped_aside_do_not_hold_a_load_back():
    gate = _ModelRequestGate()
    aside_in, done = threading.Event(), threading.Event()

    def waits_for_a_load_of_its_own():
        assert gate.acquire(capacity=2)
        assert gate.step_aside()
        aside_in.set()
        done.wait(5.0)
        gate.leave_aside()
        gate.release()

    other = threading.Thread(target=waits_for_a_load_of_its_own)
    other.start()
    assert aside_in.wait(2.0)
    assert gate.acquire(capacity=2)
    gate.want_load()
    assert gate.begin_load(0.5) is True
    gate.end_load()
    gate.release()
    done.set()
    other.join(2.0)


def test_stepping_back_waits_for_the_load_and_for_room_after_it():
    """After a load the model may serve fewer requests at once; a request that
    waited aside comes back only with room under what it serves now."""
    gate = _ModelRequestGate()
    loader_loading, finish_load = threading.Event(), threading.Event()
    reply_running, finish_reply = threading.Event(), threading.Event()

    def loader():
        assert gate.acquire(capacity=2)
        gate.want_load()
        assert gate.begin_load(2.0)
        loader_loading.set()
        finish_load.wait(5.0)
        gate.end_load()
        # Its own reply on the reloaded model, which serves one at a time.
        reply_running.set()
        finish_reply.wait(5.0)
        gate.release()

    assert gate.acquire(capacity=2)
    assert gate.step_aside()
    t = threading.Thread(target=loader)
    t.start()
    assert loader_loading.wait(2.0)
    assert gate.step_back(0.1, capacity=1) is False  # the load runs
    finish_load.set()
    assert reply_running.wait(2.0)
    assert gate.step_back(0.1, capacity=1) is False  # no room beside it now
    finish_reply.set()
    t.join(2.0)
    assert gate.step_back(2.0, capacity=1) is True
    gate.release()


def test_a_load_from_a_thread_outside_keeps_newcomers_out_of_an_empty_gate():
    gate = _ModelRequestGate()
    gate.want_load()
    assert gate.begin_load(0) is True
    result = []
    newcomer = threading.Thread(
        target=lambda: result.append(gate.acquire(timeout=0.1, capacity=2))
    )
    newcomer.start()
    newcomer.join(2.0)
    assert result == [False]
    gate.end_load()
    assert gate.acquire(timeout=0.5, capacity=2)
    gate.release()


def test_a_load_nests_in_a_load_the_same_thread_runs():
    """An unload and load that belong together: the inner one starts at once,
    and the gate stays closed until the outer one ends."""
    gate = _ModelRequestGate()
    assert gate.acquire(capacity=2)
    gate.want_load()
    assert gate.begin_load(0) is True
    gate.want_load()
    assert gate.begin_load(0) is True
    gate.end_load()
    result = []
    newcomer = threading.Thread(
        target=lambda: result.append(gate.acquire(timeout=0.1, capacity=2))
    )
    newcomer.start()
    newcomer.join(2.0)
    assert result == [False]  # the outer load still runs
    gate.end_load()
    gate.release()
    assert gate.acquire(timeout=0.5, capacity=2)
    gate.release()


@contextmanager
def _resident(client, load):
    """*client* sees MODEL loaded at the window it wants; *load* stands in for
    ``load_model``."""
    entry = {"id": MODEL, "recipe_options": {"ctx_size": 65536}}
    status = lemonade_client.LemonadeStatus(running=True, loaded_models=[entry])
    with ExitStack() as stack:
        for name, value in (
            ("cloud_model_provider", None),
            ("_is_cloud_model", False),
            ("_fail_fast_if_engine_cannot_start", None),
            ("is_users_server", False),
            ("get_status", status),
            ("_find_loaded_entry", entry),
            ("get_model_max_context_window", None),
            ("list_models", {"data": []}),
        ):
            stack.enter_context(patch.object(client, name, return_value=value))
        stack.enter_context(
            patch("gaia.llm.lemonade_client.resolve_ctx_size", return_value=65536)
        )
        yield stack.enter_context(patch.object(client, "load_model", **load))


def _share_two(client):
    with patch.object(
        client,
        "_send_request",
        return_value=_health(_entry(requests=2, kv="per_request")),
    ):
        client.health_check()
    assert client.parallel_capacity(MODEL) == 2


def test_a_recovery_reload_waits_for_the_reply_sharing_the_model():
    client = _client()
    _share_two(client)
    events = []
    b_replying, b_finish = threading.Event(), threading.Event()

    def reload(model, **kwargs):
        events.append("reload")
        lemonade_client._forget_parallel_capacity(client.base_url, model)

    def request_b():
        with lemonade_client._holding_local_request_lock(MODEL, 2):
            b_replying.set()
            b_finish.wait(5.0)
            events.append("B replied")

    def request_a():
        with lemonade_client._holding_local_request_lock(MODEL, 2):
            # A's reply failed; its recovery reloads the model (force=True).
            client._ensure_model_loaded(MODEL, force=True)
            events.append("A retries")

    with _resident(client, {"side_effect": reload}):
        b = threading.Thread(target=request_b)
        b.start()
        assert b_replying.wait(2.0)
        a = threading.Thread(target=request_a)
        a.start()
        time.sleep(0.4)
        assert events == []  # the reload waits for B's reply
        b_finish.set()
        b.join(5.0)
        a.join(5.0)
    assert events == ["B replied", "reload", "A retries"]


def test_two_requests_that_both_reload_neither_deadlock_nor_overlap():
    """Each waits aside for the load lock, so the other's load is not held
    back by it; after the first load the model serves one at a time."""
    client = _client()
    _share_two(client)
    using, most, loads = [0], [0], []
    count = threading.Lock()

    def reload(model, **kwargs):
        with count:
            loads.append(using[0])
        lemonade_client._forget_parallel_capacity(client.base_url, model)

    def request():
        with lemonade_client._holding_local_request_lock(MODEL, 2):
            client._ensure_model_loaded(MODEL, force=True)
            with count:
                using[0] += 1
                most[0] = max(most[0], using[0])
            time.sleep(0.1)
            with count:
                using[0] -= 1

    with _resident(client, {"side_effect": reload}):
        threads = [threading.Thread(target=request) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10.0)
        assert not any(t.is_alive() for t in threads)
    assert loads == [0, 0]  # nobody was mid-reply during either load
    assert most[0] == 1  # the reloaded model serves one request at a time


def test_a_reload_fails_at_the_wait_limit_instead_of_cutting_a_reply_off():
    from gaia.daemon import broker_client

    client = _client()
    _share_two(client)
    b_replying, b_finish = threading.Event(), threading.Event()
    outcome = []

    def request_b():
        with lemonade_client._holding_local_request_lock(MODEL, 2):
            b_replying.set()
            b_finish.wait(5.0)

    def request_a():
        try:
            with lemonade_client._holding_local_request_lock(MODEL, 2):
                with broker_client.lease_wait_limit(0.3):
                    client._ensure_model_loaded(MODEL, force=True)
        except broker_client.BrokerUnavailableError as e:
            outcome.append(e)

    with _resident(client, {}) as load:
        b = threading.Thread(target=request_b)
        b.start()
        assert b_replying.wait(2.0)
        a = threading.Thread(target=request_a)
        a.start()
        a.join(5.0)
        load.assert_not_called()
        b_finish.set()
        b.join(5.0)
    assert len(outcome) == 1 and "would cut them off" in str(outcome[0])
    # The failed load left the gate as it was: a request gets in at once.
    gate = lemonade_client._local_request_lock(MODEL)
    assert gate.acquire(timeout=0.5, capacity=2)
    gate.release()


def test_checking_a_resident_model_does_not_wait_for_replies_sharing_it():
    """Only a load waits; the per-request check runs beside other replies."""
    client = _client()
    _share_two(client)
    b_replying, b_finish = threading.Event(), threading.Event()
    checked = threading.Event()

    def request_b():
        with lemonade_client._holding_local_request_lock(MODEL, 2):
            b_replying.set()
            b_finish.wait(5.0)

    def request_a():
        with lemonade_client._holding_local_request_lock(MODEL, 2):
            client._ensure_model_loaded(MODEL)
            checked.set()

    with _resident(client, {}) as load:
        b = threading.Thread(target=request_b)
        b.start()
        assert b_replying.wait(2.0)
        a = threading.Thread(target=request_a)
        a.start()
        assert checked.wait(2.0)
        load.assert_not_called()
        b_finish.set()
        a.join(5.0)
        b.join(5.0)


def test_unloading_after_a_corrupted_reply_waits_for_the_reply_sharing_it():
    from gaia.llm.degenerate_output import DegenerateOutput

    client = _client()
    _share_two(client)
    events = []
    b_replying, b_finish = threading.Event(), threading.Event()

    def request_b():
        with lemonade_client._holding_local_request_lock(MODEL, 2):
            b_replying.set()
            b_finish.wait(5.0)
            events.append("B replied")

    def request_a():
        with lemonade_client._holding_local_request_lock(MODEL, 2):
            events.append(
                type(
                    client._corrupted_output(
                        MODEL,
                        [{"role": "user", "content": "hi"}],
                        DegenerateOutput("<unused>", "repeated token"),
                        3,
                    )
                ).__name__
            )

    with (
        patch.object(client, "cloud_model_provider", return_value=None),
        patch("gaia.llm.lemonade_client.is_cloud_model", return_value=False),
        patch.object(client, "is_users_server", return_value=False),
        patch.object(
            client, "unload_model", side_effect=lambda *a, **k: events.append("unload")
        ),
    ):
        b = threading.Thread(target=request_b)
        b.start()
        assert b_replying.wait(2.0)
        a = threading.Thread(target=request_a)
        a.start()
        time.sleep(0.4)
        assert events == []
        b_finish.set()
        b.join(5.0)
        a.join(5.0)
    assert events == ["B replied", "unload", "ModelOutputCorruptedError"]


# ---------------------------------------------------------------------------
# load_model and unload_model themselves: whoever calls them inside a request
# sharing the model, the other replies finish first
# ---------------------------------------------------------------------------


@contextmanager
def _reply_b_running(events):
    """Request B holds MODEL beside another request and replies until the
    block ends; its reply lands in *events*."""
    b_replying, b_finish = threading.Event(), threading.Event()

    def request_b():
        with lemonade_client._holding_local_request_lock(MODEL, 2):
            b_replying.set()
            b_finish.wait(5.0)
            events.append("B replied")

    b = threading.Thread(target=request_b)
    b.start()
    assert b_replying.wait(2.0)
    try:
        yield
    finally:
        b_finish.set()
        b.join(5.0)


def _call_inside_a_shared_request(call, outcome):
    def request_a():
        try:
            with lemonade_client._holding_local_request_lock(MODEL, 2):
                call()
        except Exception as e:  # pylint: disable=broad-except
            outcome.append(e)

    a = threading.Thread(target=request_a)
    a.start()
    return a


def test_a_load_called_inside_a_shared_request_waits_for_the_other_reply():
    """load_model is the one place a load reaches Lemonade; a caller already
    inside a request sharing the model gets no shortcut past the replies."""
    client = _client()
    _share_two(client)
    events, outcome = [], []
    with (
        patch.object(client, "cloud_model_provider", return_value=None),
        patch.object(
            client,
            "_load_model_leased",
            side_effect=lambda *a, **k: events.append("load"),
        ),
    ):
        with _reply_b_running(events):
            a = _call_inside_a_shared_request(
                lambda: client.load_model(MODEL, prompt=False), outcome
            )
            time.sleep(0.4)
            assert events == []  # the load waits for B's reply
        a.join(5.0)
    assert outcome == []
    assert events == ["B replied", "load"]


@pytest.mark.parametrize("model_name", [MODEL, None], ids=["scoped", "global"])
def test_an_unload_called_inside_a_shared_request_waits_for_the_other_reply(
    model_name,
):
    client = _client()
    _share_two(client)
    events, outcome = [], []
    with patch.object(
        client, "_send_request", side_effect=lambda *a, **k: events.append("unload")
    ):
        with _reply_b_running(events):
            a = _call_inside_a_shared_request(
                lambda: client.unload_model(model_name), outcome
            )
            time.sleep(0.4)
            assert events == []  # the unload waits for B's reply
        a.join(5.0)
    assert outcome == []
    assert events == ["B replied", "unload"]


@pytest.mark.parametrize("action", ["load", "unload"])
def test_a_load_or_unload_inside_a_shared_request_fails_at_the_wait_limit(action):
    from gaia.daemon import broker_client

    client = _client()
    _share_two(client)
    events, outcome = [], []

    def call():
        with broker_client.lease_wait_limit(0.3):
            if action == "load":
                client.load_model(MODEL, prompt=False)
            else:
                client.unload_model(MODEL)

    with (
        patch.object(client, "cloud_model_provider", return_value=None),
        patch.object(
            client, "_load_model_leased", side_effect=lambda *a, **k: events.append(a)
        ),
        patch.object(
            client, "_send_request", side_effect=lambda *a, **k: events.append(a)
        ),
    ):
        with _reply_b_running(events):
            a = _call_inside_a_shared_request(call, outcome)
            a.join(5.0)
            assert events == []  # nothing reached Lemonade beside B's reply
    assert len(outcome) == 1
    assert isinstance(outcome[0], broker_client.BrokerUnavailableError)
    assert f"{action}ing it now would cut them off" in str(outcome[0])
    # The failed wait left the gate as it was: a request gets in at once.
    gate = lemonade_client._local_request_lock(MODEL)
    assert gate.acquire(timeout=0.5, capacity=2)
    gate.release()


def test_an_unload_from_outside_any_request_runs_at_once():
    """Unchanged from before sharing: an unload asked for from outside the
    model's requests is not held back by their replies."""
    client = _client()
    _share_two(client)
    events = []
    with patch.object(
        client, "_send_request", side_effect=lambda *a, **k: events.append("unload")
    ):
        with _reply_b_running(events):
            client.unload_model(MODEL)
            assert events == ["unload"]
