# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A cloud account out of credit is named as such, whatever status the provider uses."""

import json

import httpx
import pytest
import responses
from openai import OpenAI

from gaia.llm.lemonade_client import LemonadeClient
from gaia.llm.providers.lemonade import (
    LemonadeCloudAccountError,
    classify_lemonade_exception,
)
from gaia.llm.retry import RetryPolicy, retry_state_of

MODEL = "fireworks.gpt-oss-120b"
EMPTY_ACCOUNTS = [
    (429, {"code": "insufficient_quota", "message": "Check your plan."}),
    (429, {"code": "credit_balance_exhausted", "message": "No credits remaining."}),
    (429, {"code": "organization_spend_limit_exceeded", "message": "Over."}),
    (
        400,
        {
            "type": "invalid_request_error",
            "message": "Your credit balance is too low to access the Anthropic API.",
        },
    ),
]
RATE_LIMIT = {
    "code": "rate_limit_exceeded",
    "message": "You exceeded your current quota, please check your plan.",
}


def _body(status, error):
    """Lemonade 2026.51.5's unstreamed error, which keeps the provider's own body."""
    return {
        "error": {
            "message": "cloud (fireworks) request failed",
            "type": "backend_error",
            "details": {"status_code": status, "response": {"error": error}},
        }
    }


@pytest.fixture
def client():
    c = LemonadeClient(verbose=False, ctx_size_override=1024)
    c.retry_policy = RetryPolicy(max_attempts=3, deadline=1e9)
    c.sleeps = []
    c._retry_sleep = c.sleeps.append
    return c


def _posts():
    return [c for c in responses.calls if c.request.url.endswith("/chat/completions")]


def _stream(client, monkeypatch, status):
    """A chat whose stream carries only the status, as Lemonade relays it."""
    frame = {
        "error": {
            "message": "cloud (fireworks) request failed",
            "status_code": status,
            "type": "backend_error",
        }
    }

    def handle(request):
        return httpx.Response(
            200,
            content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n",
            headers={"content-type": "text/event-stream"},
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as transport:
        with OpenAI(
            base_url=client.base_url, api_key="test-placeholder", http_client=transport
        ) as sdk:
            monkeypatch.setattr("gaia.llm.lemonade_client.OpenAI", lambda **kw: sdk)
            return list(
                client.chat_completions(
                    MODEL,
                    [{"role": "user", "content": "a private question"}],
                    stream=True,
                )
            )


def _assert_says_add_funds(raised, status):
    error = classify_lemonade_exception(RuntimeError(f"Error: {raised.value}"))
    assert isinstance(error, LemonadeCloudAccountError)
    assert error.user_message.startswith(
        f"Fireworks AI refused the request (HTTP {status})"
    )
    assert "out of credit" in error.user_message


@pytest.mark.parametrize("status, error", EMPTY_ACCOUNTS)
@responses.activate
def test_a_plain_call_says_to_add_funds_and_is_not_retried(client, status, error):
    responses.post(
        f"{client.base_url}/chat/completions", status=status, json=_body(status, error)
    )
    with pytest.raises(Exception) as raised:
        client.chat_completions(MODEL, [{"role": "user", "content": "hi"}])
    _assert_says_add_funds(raised, status)
    assert len(_posts()) == 1


@pytest.mark.parametrize("status, error", EMPTY_ACCOUNTS)
@responses.activate
def test_a_streamed_chat_says_to_add_funds_at_once(client, monkeypatch, status, error):
    responses.post(
        f"{client.base_url}/chat/completions", status=status, json=_body(status, error)
    )
    with pytest.raises(Exception) as raised:
        _stream(client, monkeypatch, status)
    _assert_says_add_funds(raised, status)
    assert client.sleeps == [], "no waiting before the account is named"
    assert retry_state_of(raised.value) is None, "or the agent waits and tries again"
    assert len(_posts()) == 1
    assert "a private question" not in _posts()[0].request.body.decode()


@responses.activate
def test_a_rate_limit_is_still_retried_and_named(client, monkeypatch):
    responses.post(
        f"{client.base_url}/chat/completions", status=429, json=_body(429, RATE_LIMIT)
    )
    with pytest.raises(Exception, match="rate limit"):
        client.chat_completions(MODEL, [{"role": "user", "content": "hi"}])
    assert len(_posts()) == 3
    with pytest.raises(Exception, match="rate limit"):
        _stream(client, monkeypatch, 429)
