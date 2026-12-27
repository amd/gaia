# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A side question whose model server died is asked once more, and only then."""

import json

import pytest
import requests
import responses

from gaia.llm.lemonade_client import LemonadeClientError
from gaia.ui.side_call import ask_resident_model

BASE = "http://127.0.0.1:18799/api/v1"
MODEL = "Qwen4-35B-A3B-GGUF"
ANSWER = {"choices": [{"message": {"content": "ALLOW"}}]}


@pytest.fixture(autouse=True)
def _no_broker(monkeypatch):
    from contextlib import nullcontext

    monkeypatch.setattr(
        "gaia.daemon.broker_client.model_lease", lambda *a, **k: nullcontext()
    )


def _health(*pids):
    """/health naming the model's engine process, one answer per read."""
    for pid in pids:
        entry = {
            "model_name": MODEL,
            "recipe": "llamacpp",
            "pid": pid,
            "recipe_options": {"llamacpp_args": "--parallel 3", "ctx_size": 65536},
        }
        responses.get(
            f"{BASE}/health",
            json={"status": "ok", "all_models_loaded": [entry] if pid else []},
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
