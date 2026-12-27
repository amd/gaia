# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A side question whose model server crashed is asked once more, and only then."""

import asyncio
import json
import os
import subprocess
import sys
from threading import Event, Thread
from threading import enumerate as enumerate_threads
from unittest.mock import patch

import pytest
import requests
import responses

from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError
from gaia.ui.side_call import ask_resident_model

BASE = "http://127.0.0.1:18799/api/v1"
MODEL = "Qwen4-35B-A3B-GGUF"
ANSWER = {"choices": [{"message": {"content": "ALLOW"}}]}
#: Lemonade 2026.52's answer when llama-server dies under a request.
CRASH = {
    "error": {
        "message": "llama-server backend watchdog reset the backend",
        "details": {"code": "backend_watchdog_reset", "retryable": True},
    }
}


@pytest.fixture(autouse=True)
def _no_broker(monkeypatch):
    from contextlib import nullcontext

    monkeypatch.setattr(
        "gaia.daemon.broker_client.model_lease", lambda *a, **k: nullcontext()
    )


@pytest.fixture(autouse=True)
def loads():
    """The models GAIA's own loader was asked for."""
    with patch.object(LemonadeClient, "_ensure_model_loaded") as load:
        yield load


def _health(*reads):
    """/health, one answer per read: a pid of the model, or what is loaded instead."""
    for loaded in reads:
        if isinstance(loaded, int):
            loaded = [
                {
                    "model_name": MODEL,
                    "recipe": "llamacpp",
                    "pid": loaded,
                    "recipe_options": {
                        "llamacpp_args": "--parallel 3",
                        "ctx_size": 65536,
                    },
                }
            ]
        responses.get(
            f"{BASE}/health", json={"status": "ok", "all_models_loaded": loaded}
        )


def _ask():
    return ask_resident_model(
        MODEL,
        "May it run?",
        base_url=BASE,
        local=True,
        max_tokens=8,
        cloud_max_tokens=8,
        temperature=0,
        timeout=60,
    )


def _chats():
    return [c for c in responses.calls if c.request.url.endswith("/chat/completions")]


@responses.activate
def test_a_crash_that_left_no_model_loads_it_the_way_a_chat_does(loads):
    _health(100, 100, [], 200)
    responses.post(f"{BASE}/chat/completions", status=500, json=CRASH)
    responses.post(f"{BASE}/chat/completions", json=ANSWER)
    # Lemonade's own load would give it one slot and the full window.
    loads.side_effect = lambda _model: len(_chats()) == 1 or pytest.fail("sent first")
    assert _ask() == ANSWER
    loads.assert_called_once_with(MODEL)
    assert len(_chats()) == 2


@responses.activate
@pytest.mark.parametrize(
    "after, failure",
    [
        ([{"model_name": "Gemma-4-E4B-it-GGUF", "pid": 7}], CRASH),
        ([{"model_name": "Gemma-4-E4B-it-GGUF", "pid": 7}], {"error": "unloaded"}),
        ([], {"error": "unloaded"}),
        ([], {"error": "a message mentioning backend_watchdog_reset"}),
    ],
    ids=["switched-after-a-crash", "switched", "freed", "unconfirmed"],
)
def test_a_model_the_person_switched_away_from_is_not_loaded_again(
    after, failure, loads
):
    _health(100, 100, after)
    responses.post(f"{BASE}/chat/completions", status=500, json=failure)
    with pytest.raises(LemonadeClientError):
        _ask()
    assert len(_chats()) == 1
    loads.assert_not_called()


@responses.activate
def test_a_question_lost_to_a_server_restart_is_asked_once_more():
    # The reload outlasted the wait: the first request timed out meanwhile.
    _health(100, 100, 200)
    responses.post(
        f"{BASE}/chat/completions", body=requests.exceptions.ReadTimeout("60s")
    )
    responses.post(f"{BASE}/chat/completions", json=ANSWER)
    assert _ask() == ANSWER
    first, second = _chats()
    # The length that crashed the server would crash it again.
    said = [
        json.loads(c.request.body)["messages"][0]["content"] for c in (first, second)
    ]
    assert said == ["May it run?", "May it run?\n\u200b"]


def test_nested_stops_keep_the_turn_signal_and_restore_it_after_the_check():
    from gaia.llm.retry import (
        cancel_retries_when,
        current_cancel_check,
        current_retry_listener,
        model_retry_notices,
    )

    parent, child = Event(), Event()
    listener = [].append
    with model_retry_notices(listener, parent.is_set):
        with cancel_retries_when(child.is_set):
            assert current_retry_listener() is listener
            assert not current_cancel_check()()
            child.set()
            assert current_cancel_check()()
            child.clear()
            parent.set()
            assert current_cancel_check()()
        parent.clear()
        child.set()
        assert not current_cancel_check()()


@responses.activate
def test_cancelling_the_title_task_prevents_a_background_resend():
    from gaia.ui import _chat_helpers as chat

    release = Event()
    _health(100, 100, 200)

    async def run():
        started = asyncio.Event()
        loop = asyncio.get_running_loop()

        def reply(*_args, **_kwargs):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(timeout=10)
            raise requests.ReadTimeout("lost before the title was ready")

        with (
            patch.object(chat, "_ui_cloud_provider", return_value=None),
            patch.object(LemonadeClient, "chat_completions", side_effect=reply) as ask,
        ):
            task = asyncio.create_task(
                chat._generate_session_title(
                    BASE, MODEL, "How do I make tea?", "Boil water."
                )
            )
            try:
                await asyncio.wait_for(started.wait(), timeout=5)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            finally:
                release.set()
                await loop.shutdown_default_executor()
            assert ask.call_count == 1

    asyncio.run(run())


@responses.activate
def test_a_slow_server_is_not_asked_twice():
    _health(100)
    responses.post(
        f"{BASE}/chat/completions", body=requests.exceptions.ReadTimeout("60s")
    )
    with pytest.raises((LemonadeClientError, OSError)):
        _ask()
    assert len(_chats()) == 1


@responses.activate
def test_a_second_failure_is_the_callers():
    _health(100, 100, 200)
    responses.post(f"{BASE}/chat/completions", status=500, json={"error": "gone"})
    with pytest.raises(LemonadeClientError):
        _ask()
    assert len(_chats()) == 2


@responses.activate
@pytest.mark.parametrize("before", [[], 100])
def test_an_unloaded_model_never_starts_a_request(before, loads):
    _health(before, [])
    responses.post(f"{BASE}/chat/completions", json=ANSWER)
    assert _ask() is None
    assert not _chats()
    loads.assert_not_called()


@responses.activate
@pytest.mark.parametrize("restored", [[], [{"model_name": "other"}]])
def test_the_model_must_still_be_resident_after_recovery(restored, loads):
    _health(100, 100, [], restored)
    responses.post(f"{BASE}/chat/completions", status=500, json=CRASH)
    responses.post(f"{BASE}/chat/completions", json=ANSWER)
    with pytest.raises(LemonadeClientError, match="backend_watchdog_reset"):
        _ask()
    loads.assert_called_once_with(MODEL)
    assert len(_chats()) == 1


@responses.activate
def test_recovery_that_outlasts_the_budget_does_not_resend(monkeypatch, loads):
    clock = [0.0]
    monkeypatch.setattr("gaia.ui.side_call.monotonic", lambda: clock[0])
    _health(100, 100, [], 200)
    responses.post(f"{BASE}/chat/completions", status=500, json=CRASH)
    responses.post(f"{BASE}/chat/completions", json=ANSWER)

    def delayed_load(_model):
        clock[0] += 60

    loads.side_effect = delayed_load
    with pytest.raises(LemonadeClientError, match="backend_watchdog_reset"):
        _ask()
    loads.assert_called_once_with(MODEL)
    assert len(_chats()) == 1


@responses.activate
@pytest.mark.parametrize(
    "before, after",
    [(200, 200), (None, 200), (100, None), (100, 0), (100, -1), (100, "100")],
)
def test_a_slow_call_needs_two_distinct_valid_engine_pids(before, after, loads):
    # The first health read may already be out of date when the request leaves.
    def resident(pid):
        return [{"model_name": MODEL, "pid": pid}]

    _health(100, resident(before), resident(after))
    responses.post(f"{BASE}/chat/completions", body=requests.ReadTimeout("slow"))
    responses.post(f"{BASE}/chat/completions", json=ANSWER)
    with pytest.raises(requests.ReadTimeout):
        _ask()
    assert len(_chats()) == 1
    loads.assert_not_called()


@responses.activate
@pytest.mark.parametrize("status", [400, 401, 403, 404, 422, 429])
def test_a_refusal_is_final_even_if_the_engine_changed(status, loads):
    _health(100, 100, 200)
    responses.post(f"{BASE}/chat/completions", status=status, json={"error": "no"})
    responses.post(f"{BASE}/chat/completions", json=ANSWER)
    with pytest.raises(LemonadeClientError):
        _ask()
    assert len(_chats()) == 1
    assert len(responses.calls) == 3  # Don't even probe after the refusal.
    loads.assert_not_called()


@responses.activate
def test_a_failed_health_probe_keeps_the_original_error(loads):
    _health(100, 100)
    responses.get(f"{BASE}/health", body=requests.ReadTimeout("probe timed out"))
    responses.post(f"{BASE}/chat/completions", status=500, json={"error": "original"})
    with pytest.raises(LemonadeClientError, match="original"):
        _ask()
    assert len(_chats()) == 1
    loads.assert_not_called()


@responses.activate
@pytest.mark.parametrize("elapsed", [18, 60])
def test_a_restart_uses_only_the_remaining_time(elapsed, monkeypatch, loads):
    clock = [100.0]
    monkeypatch.setattr("gaia.ui.side_call.monotonic", lambda: clock[0])
    _health(100, 100, 200)

    def fail(_request):
        clock[0] += elapsed
        return 500, {}, json.dumps({"error": "private fixture text"})

    responses.add_callback(responses.POST, f"{BASE}/chat/completions", callback=fail)
    responses.post(f"{BASE}/chat/completions", json=ANSWER)
    with patch("gaia.ui.side_call.log.warning") as warning:
        if elapsed == 60:
            with pytest.raises(LemonadeClientError, match="private fixture text"):
                _ask()
            assert len(_chats()) == 1
        else:
            assert _ask() == ANSWER
            assert [c.request.req_kwargs["timeout"] for c in _chats()] == [60, 42]
            warning.assert_called_once()
            assert "private fixture text" not in str(warning.call_args)
    loads.assert_not_called()  # The restarted engine is already resident.


def _review(stopped=lambda: False):
    from gaia.ui.auto_mode import AutoReviewer, model_asker

    with patch(
        "gaia.llm.lemonade_manager.LemonadeManager.get_base_url", return_value=BASE
    ):
        reviewer = AutoReviewer(
            folders=[], user_messages=[], ask_model=model_asker(MODEL)
        )
        return reviewer.review("run_shell_command", {"command": "x"}, stopped=stopped)


@pytest.fixture
def held_request():
    """A chat request Lemonade holds, as it does while it restarts an engine."""
    sent, release = Event(), Event()

    def hold(_request):
        sent.set()
        assert release.wait(timeout=20)
        return 200, {}, json.dumps(ANSWER)

    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock, hold, sent, release
        release.set()
        for thread in enumerate_threads():
            if thread.name == "gaia-side-call":
                thread.join(timeout=10)


def _resident(mock, pid):
    mock.get(
        f"{BASE}/health",
        json={"all_models_loaded": [{"model_name": MODEL, "pid": pid}]},
    )


def test_an_auto_check_asks_the_person_as_soon_as_the_engine_dies(held_request, loads):
    mock, hold, sent, release = held_request
    engine = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        _resident(mock, engine.pid)
        mock.add_callback(responses.POST, f"{BASE}/chat/completions", callback=hold)
        killer = Thread(target=lambda: (sent.wait(10), engine.kill(), engine.wait()))
        killer.start()
        verdict = _review()
        killer.join()
    finally:
        engine.kill()
        engine.wait()
    assert not release.is_set()  # The verdict came while the request was still held.
    assert not verdict.allow
    assert verdict.code == "check_failed"
    assert "model server stopped" in verdict.detail
    loads.assert_not_called()


def test_an_auto_check_waits_for_a_slow_engine_it_cannot_see(held_request):
    # No such process here: the engine runs in a container or on another PC.
    mock, hold, sent, release = held_request
    _resident(mock, 2**22 + 1)
    mock.add_callback(responses.POST, f"{BASE}/chat/completions", callback=hold)
    Thread(target=lambda: (sent.wait(10), Event().wait(1.2), release.set())).start()
    assert _review().allow


def test_stop_ends_an_auto_check_that_is_waiting(held_request):
    mock, hold, sent, release = held_request
    _resident(mock, os.getpid())
    mock.add_callback(responses.POST, f"{BASE}/chat/completions", callback=hold)
    verdict = _review(stopped=sent.is_set)
    assert not release.is_set()
    assert not verdict.allow
    assert verdict.code == "check_failed"
    assert "turn was stopped" in verdict.detail


@responses.activate
def test_an_auto_check_never_resends(loads):
    _health(100, 100, 200)
    responses.post(f"{BASE}/chat/completions", status=500, json=CRASH)
    responses.post(f"{BASE}/chat/completions", json=ANSWER)
    assert _review().code == "check_failed"
    assert len(_chats()) == 1
    loads.assert_not_called()


def test_an_auto_check_is_not_sent_again_when_all_of_lemonade_stops():
    with (
        responses.RequestsMock(assert_all_requests_are_fired=False) as mock,
        patch.object(
            LemonadeClient, "_recover_stopped_gaia_lemonade", return_value=True
        ) as reconnect,
    ):
        _resident(mock, os.getpid())
        chat = f"{BASE}/chat/completions"
        lost = mock.post(chat, body=requests.exceptions.ReadTimeout("gone"))
        again = mock.post(chat, json=ANSWER)
        verdict = _review()
        assert (lost.call_count, again.call_count) == (1, 0)
    assert not verdict.allow
    assert verdict.code == "check_failed"
    reconnect.assert_not_called()


def test_stop_beats_an_allow_that_arrives_with_it():
    from gaia.ui.side_call import _while_engine_runs

    stop = Event()

    def answer():
        stop.set()
        return ANSWER

    with pytest.raises(InterruptedError):
        _while_engine_runs(answer, None, stop.is_set)
