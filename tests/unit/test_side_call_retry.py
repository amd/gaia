# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A side question whose model server crashed is asked once more, and only then."""

import json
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
    _health(100, 100, [])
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
    ],
    ids=["switched-after-a-crash", "switched", "freed"],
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
