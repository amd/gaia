# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A cloud content filter's 403 is reported as a filter verdict, not a denied key.

The AMD LLM Gateway relays Azure OpenAI's content filter, which answers a
flagged prompt with HTTP 403: the same status as a denied key. Reported as
"authentication or access was denied", the user re-pastes a working key and
the same message fails again. A real denial must still read as one.
"""

import json
from unittest.mock import MagicMock

import httpx
import pytest
import requests
import responses
from openai import OpenAI

from gaia.llm.lemonade_client import (
    CloudContentFilteredError,
    LemonadeAuthError,
    LemonadeClient,
    LemonadeClientError,
    _cloud_request_error,
    provider_content_filter_verdict,
)
from gaia.llm.retry import RetryPolicy, retry_state_of
from tests.unit import test_provider_error_surface_advice as _surface

MODEL = "amd.DeepSeek-V4.1-Flash"
SECRET = "private-upstream-text"

# The body Lemonade forwards when the gateway's filter flags a prompt
# (trimmed from a real response; the inner message is the provider's text).
JAILBREAK_BODY = {
    "error": {
        "details": {
            "response": {
                "error": {
                    "code": "403",
                    "message": (
                        "The request was filtered due to content filtering by "
                        'AzureOpenAI. | {"choices":[{"finish_reason":"content_filter",'
                        '"content_filter_results":{"error":{"code":"content_filter",'
                        '"message":"Response content blocked by label \'Jailbreak\'. '
                        f'{SECRET}"}}}}]}}'
                    ),
                }
            },
            "status_code": 403,
        },
        "message": "cloud (amd) request failed",
        "type": "backend_error",
    }
}
HATE_BODY = {
    "error": {
        "code": "content_filter",
        "message": f"The response was filtered: content management policy. {SECRET}",
    }
}
DENIED_BODY = {
    "error": {
        "details": {
            "response": {"statusCode": 403, "message": f"Forbidden. {SECRET}"},
            "status_code": 403,
        },
        "message": "cloud (amd) request failed",
    }
}
STREAM_403_FRAME = {
    "error": {
        "message": "cloud (amd) request failed",
        "status_code": 403,
        "type": "backend_error",
    }
}


@pytest.fixture
def client():
    c = LemonadeClient(verbose=False, ctx_size_override=1024)
    c.retry_policy = RetryPolicy(max_attempts=5, deadline=1e9)
    c._retry_sleep = lambda _s: None
    return c


# ── Recognising the verdict ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "body, verdict",
    [
        (JAILBREAK_BODY, "jailbreak"),
        (json.dumps(JAILBREAK_BODY), "jailbreak"),
        (json.dumps(JAILBREAK_BODY).encode(), "jailbreak"),
        (HATE_BODY, "filtered"),
        (DENIED_BODY, None),
        ({"error": "Invalid or missing API key"}, None),
        (None, None),
        ("", None),
    ],
)
def test_content_filter_verdict(body, verdict):
    assert provider_content_filter_verdict(body) == verdict


def test_jailbreak_named_outside_a_filter_refusal_is_not_a_verdict():
    """Adversarial: the word alone, in a key denial, must not reclassify it."""
    body = {"error": {"message": "Access denied. Jailbreak detection is enabled."}}
    assert provider_content_filter_verdict(body) is None


@pytest.mark.parametrize("status", [400, 403])
def test_a_filter_refusal_is_its_own_error(status):
    error = _cloud_request_error(status, "amd", body=JAILBREAK_BODY)
    assert isinstance(error, CloudContentFilteredError)
    assert not isinstance(error, LemonadeAuthError)
    text = str(error)
    assert "content filter blocked this request as a possible jailbreak" in text
    assert f"HTTP {status}" in text
    assert "key and model access are fine" in text
    assert "AMD LLM Gateway" in text
    assert SECRET not in text


@pytest.mark.parametrize("status", [401, 403])
def test_a_real_denial_is_still_reported_as_access_denied(status):
    error = _cloud_request_error(status, "amd", body=DENIED_BODY)
    assert isinstance(error, LemonadeAuthError)
    assert "authentication or access was denied" in str(error)


def test_a_filter_body_on_a_401_stays_an_auth_error():
    """Adversarial: only 400/403 carry a filter verdict; a 401 is the key."""
    error = _cloud_request_error(401, "amd", body=JAILBREAK_BODY)
    assert isinstance(error, LemonadeAuthError)


def test_other_providers_get_their_own_name():
    error = _cloud_request_error(403, "fireworks", body=HATE_BODY)
    assert isinstance(error, CloudContentFilteredError)
    assert str(error).startswith("Fireworks AI's content filter blocked this request")
    assert "jailbreak" not in str(error)


def test_a_400_filter_verdict_is_not_blamed_on_reasoning_effort(client):
    """A refused prompt is not a refused effort level: keep the filter's advice."""
    error = client._cloud_failure(
        400, MODEL, reasoning_effort="high", body=JAILBREAK_BODY
    )
    assert isinstance(error, CloudContentFilteredError)
    assert "reasoning" not in str(error)


def test_a_plain_400_with_effort_still_names_the_effort(client):
    error = client._cloud_failure(400, MODEL, reasoning_effort="high", body=HATE_BODY)
    assert isinstance(error, CloudContentFilteredError)
    plain = client._cloud_failure(
        400, MODEL, reasoning_effort="high", body={"error": "bad request"}
    )
    assert "reasoning_effort=high" in str(plain)


# ── Non-streaming ────────────────────────────────────────────────────────


def _chat_posts():
    return [c for c in responses.calls if c.request.url.endswith("/chat/completions")]


@responses.activate
def test_non_streaming_filter_refusal_is_reported_and_sent_once(client, caplog):
    responses.post(
        f"{client.base_url}/chat/completions", status=403, json=JAILBREAK_BODY
    )
    with pytest.raises(CloudContentFilteredError) as raised:
        client.chat_completions(MODEL, [{"role": "user", "content": "hi"}])
    assert len(_chat_posts()) == 1, "a filter verdict is not retried"
    assert retry_state_of(raised.value) is None
    assert SECRET not in str(raised.value)
    assert SECRET not in caplog.text


@responses.activate
def test_non_streaming_key_denial_still_reads_as_denied(client):
    responses.post(f"{client.base_url}/chat/completions", status=403, json=DENIED_BODY)
    with pytest.raises(LemonadeAuthError):
        client.chat_completions(MODEL, [{"role": "user", "content": "hi"}])
    assert len(_chat_posts()) == 1


# ── Streaming ────────────────────────────────────────────────────────────


def _stream(client, monkeypatch, frame):
    """One streaming request answered with *frame* inside an opened stream."""

    def handle(request):
        body = f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n"
        return httpx.Response(
            200, content=body, headers={"content-type": "text/event-stream"}
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as transport:
        with OpenAI(
            base_url=client.base_url, api_key="test-placeholder", http_client=transport
        ) as sdk:
            monkeypatch.setattr("gaia.llm.lemonade_client.OpenAI", lambda **kw: sdk)
            return list(
                client.chat_completions(
                    MODEL,
                    [{"role": "user", "content": "hi"}],
                    stream=True,
                    tools=[{"type": "function", "function": {"name": "t"}}],
                )
            )


@responses.activate
def test_streaming_bare_403_asks_once_why_and_reports_the_filter(
    client, monkeypatch, caplog
):
    responses.post(
        f"{client.base_url}/chat/completions", status=403, json=JAILBREAK_BODY
    )
    with pytest.raises(CloudContentFilteredError) as raised:
        _stream(client, monkeypatch, STREAM_403_FRAME)
    probes = _chat_posts()
    assert len(probes) == 1, "one diagnostic request, never a loop"
    sent = json.loads(probes[0].request.body)
    # The same request, unstreamed and capped so the probe costs nothing to answer.
    assert sent["stream"] is False
    assert sent["max_completion_tokens"] == 1
    assert "stream_options" not in sent and "extra_body" not in sent
    assert sent["messages"] == [{"role": "user", "content": "hi"}]
    assert sent["tools"] == [{"type": "function", "function": {"name": "t"}}]
    assert "possible jailbreak" in str(raised.value)
    assert SECRET not in str(raised.value)
    assert SECRET not in caplog.text


@responses.activate
def test_streaming_403_that_is_a_key_denial_stays_denied(client, monkeypatch):
    responses.post(f"{client.base_url}/chat/completions", status=403, json=DENIED_BODY)
    with pytest.raises(LemonadeAuthError):
        _stream(client, monkeypatch, STREAM_403_FRAME)
    assert len(_chat_posts()) == 1


@responses.activate
def test_streaming_403_whose_probe_succeeds_keeps_the_original_error(
    client, monkeypatch, caplog
):
    """Adversarial: a probe that passes proves nothing; report what happened."""
    responses.post(f"{client.base_url}/chat/completions", json={"choices": []})
    with pytest.raises(LemonadeAuthError):
        _stream(client, monkeypatch, STREAM_403_FRAME)
    assert "answered the same request with HTTP 200" in caplog.text


@responses.activate
def test_streaming_403_whose_probe_cannot_connect_keeps_the_original_error(
    client, monkeypatch, caplog
):
    responses.post(
        f"{client.base_url}/chat/completions",
        body=requests.exceptions.ConnectionError("down"),
    )
    with pytest.raises(LemonadeAuthError):
        _stream(client, monkeypatch, STREAM_403_FRAME)
    assert "Could not ask the cloud provider why" in caplog.text


@pytest.mark.parametrize("status", [401, 404, 429, 500])
@responses.activate
def test_other_stream_failures_send_no_probe(client, monkeypatch, status):
    frame = {"error": dict(STREAM_403_FRAME["error"], status_code=status)}
    with pytest.raises(LemonadeClientError):
        _stream(client, monkeypatch, frame)
    assert _chat_posts() == []


@responses.activate
def test_a_stream_frame_that_already_names_the_filter_sends_no_probe(
    client, monkeypatch
):
    frame = {
        "error": dict(
            STREAM_403_FRAME["error"], details=JAILBREAK_BODY["error"]["details"]
        )
    }
    with pytest.raises(CloudContentFilteredError):
        _stream(client, monkeypatch, frame)
    assert _chat_posts() == []


# ── Agent loop ───────────────────────────────────────────────────────────

# The shared agent fixture, bound by name so pytest finds it in this module.
agent = _surface.agent


@pytest.mark.parametrize("wrap", [False, True])
def test_agent_answer_gives_the_filter_advice_not_resend(agent, wrap):
    """The turn ends on the filter's own advice. "Send it again" would just
    trip the filter again, and "reconnect" would send the user after a key
    that works."""
    error = _cloud_request_error(403, "amd", body=JAILBREAK_BODY)
    agent.chat = MagicMock()
    agent.chat.send_messages.side_effect = _surface._wrapped(error) if wrap else error
    result = agent.process_query(_surface.QUERY)
    answer = result["result"]
    assert result["status"] == "failed"
    assert answer.startswith(
        "The model call failed at step 1, so this request is unfinished. "
        "The AMD LLM Gateway's content filter blocked this request"
    ), answer
    assert "Reword the message" in answer
    assert "Send the message again" not in answer
    assert "authentication" not in answer.lower()
    assert "paste" not in answer.lower()
    assert agent.chat.send_messages.call_count == 1, "a filter verdict is not retried"
