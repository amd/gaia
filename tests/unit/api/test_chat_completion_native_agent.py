# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Native-agent request handling through ``/v1/chat/completions`` (#11881).

These cases pin behavior that only the NativeApiAgent path owns: a failed
gaiacpp turn must surface as a 502 (not a generic 500), a cancelled request
must tell the native child to stop, and sampling settings must reach the
native request payload.
"""

import asyncio
import json
import threading

import pytest
from fastapi.testclient import TestClient

from gaia.api import openai_server
from gaia.api.native_agent import NativeApiAgent
from gaia.api.openai_server import app
from gaia.api.sse_handler import SSEOutputHandler
from gaia.gaiacpp_client import GaiacppError


def _native_agent(mocker, *, streaming=False):
    """A NativeApiAgent-shaped object that never starts a real child process."""
    agent = object.__new__(NativeApiAgent)
    agent.output_handler = SSEOutputHandler()
    agent._cancel_event = threading.Event()
    agent._request = {"streaming": streaming, "show_prompts": False, "history": []}
    agent._in_turn = False
    agent.start = mocker.Mock()
    agent._turn_events = mocker.Mock()
    agent.close = mocker.Mock()
    mocker.spy(agent, "cancel")
    return agent


_PAYLOAD = {
    "model": "gaia",
    "stream": False,
    "messages": [{"role": "user", "content": "hello"}],
}


@pytest.fixture(autouse=True)
def _no_memory(monkeypatch):
    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


def test_non_streaming_native_failure_returns_502(client, mocker):
    agent = _native_agent(mocker)
    agent.process_query = mocker.Mock(
        side_effect=GaiacppError("boom: /private/data.db on https://private.invalid")
    )
    mocker.patch.object(openai_server.registry, "get_agent", return_value=agent)

    response = client.post("/v1/chat/completions", json=_PAYLOAD)

    assert response.status_code == 502
    body = response.json()
    assert "gaiacpp" in body["error"]["message"].lower()
    assert "boom" not in response.text
    assert "private.invalid" not in response.text
    agent.close.assert_called_once()


def test_non_streaming_cancel_calls_native_agent_cancel(mocker):
    agent = _native_agent(mocker)
    started = threading.Event()
    release = threading.Event()

    def slow_query(_query):
        started.set()
        release.wait(timeout=5)
        return {"status": "success", "result": "late"}

    agent.process_query = slow_query
    mocker.patch.object(openai_server.registry, "get_agent", return_value=agent)

    request = openai_server.ChatCompletionRequest(**_PAYLOAD)

    async def run():
        task = asyncio.create_task(openai_server.create_chat_completion(request))
        await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The close is scheduled on a daemon thread once the worker finishes.
        release.set()
        await asyncio.sleep(0)
        for _ in range(50):
            if agent.close.called:
                break
            await asyncio.sleep(0.05)

    asyncio.run(run())

    agent.cancel.assert_called_once()
    assert agent.close.called


def test_sampling_parameters_are_forwarded_to_native_agent_prepare(client, mocker):
    agent = _native_agent(mocker)
    captured = {}

    def process_query(_query):
        captured["request"] = dict(agent._request)
        return {"status": "success", "result": "ok", "usage": {}}

    agent.process_query = process_query
    mocker.patch.object(openai_server.registry, "get_agent", return_value=agent)

    response = client.post(
        "/v1/chat/completions",
        json={
            **_PAYLOAD,
            "temperature": 0.2,
            "top_p": 0.9,
            "max_tokens": 256,
        },
    )

    assert response.status_code == 200, response.text
    assert captured["request"]["temperature"] == 0.2
    assert captured["request"]["top_p"] == 0.9
    assert captured["request"]["max_tokens"] == 256


def test_unset_sampling_parameters_are_not_forwarded_to_native_agent(client, mocker):
    agent = _native_agent(mocker)
    captured = {}

    def process_query(_query):
        captured["request"] = dict(agent._request)
        return {"status": "success", "result": "ok", "usage": {}}

    agent.process_query = process_query
    mocker.patch.object(openai_server.registry, "get_agent", return_value=agent)

    response = client.post("/v1/chat/completions", json=_PAYLOAD)

    assert response.status_code == 200, response.text
    assert "temperature" not in captured["request"]
    assert "top_p" not in captured["request"]
    assert "max_tokens" not in captured["request"]


async def _run_streaming_disconnect(agent, *, cancel_after=None):
    body = json.dumps({**_PAYLOAD, "stream": True}).encode()
    pending = [{"type": "http.request", "body": body, "more_body": False}]
    first_chunk = asyncio.Event()
    chunks = []

    async def receive():
        if pending:
            return pending.pop(0)
        await first_chunk.wait()
        if cancel_after is not None:
            await asyncio.to_thread(cancel_after.wait, 5)
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body" and message.get("body"):
            chunks.append(message["body"].decode())
            first_chunk.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"127.0.0.1"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8080),
    }
    await asyncio.wait_for(app(scope, receive, send), timeout=10)
    return "".join(chunks)


def test_streaming_disconnect_calls_native_agent_cancel(mocker):
    agent = _native_agent(mocker, streaming=True)
    started = threading.Event()
    released = threading.Event()

    def slow_query(_query):
        started.set()
        if agent._cancel_event.wait(timeout=5):
            released.set()
        return {"status": "cancelled", "result": ""}

    agent.process_query = slow_query
    mocker.patch.object(openai_server.registry, "get_agent", return_value=agent)

    asyncio.run(_run_streaming_disconnect(agent, cancel_after=started))

    assert started.wait(timeout=5)
    assert released.wait(timeout=5)
    agent.cancel.assert_called_once()
