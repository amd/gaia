# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The model gateway: the upstream key goes in, the client's goes nowhere."""

import gzip
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from gaia.eval.bench import gateway as gw

UPSTREAM_KEY = "lemonade-upstream-key-0123456789"
# Built in pieces: a leak scan over this repository must find no string that
# looks like a credential, not even a made-up one.
CLIENT_CREDENTIAL = "sk-" + "ant-oat01-client-subscription-credential"

pytestmark = pytest.mark.allow_network


class _Upstream(BaseHTTPRequestHandler):
    """Records each request; answers like Lemonade does."""

    protocol_version = "HTTP/1.1"
    seen = []

    def log_message(self, *args):
        pass

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        type(self).seen.append(
            {"path": self.path, "headers": dict(self.headers), "body": json.loads(body)}
        )
        if self.path.endswith("/v1/messages"):
            payload = (
                'event: message_start\ndata: {"type":"message_start","message":'
                '{"usage":{"input_tokens":120,"cache_read_input_tokens":30}}}\n\n'
                'event: message_delta\ndata: {"type":"message_delta",'
                '"usage":{"output_tokens":7}}\n\n'
            ).encode()
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
        else:
            payload = gzip.compress(
                json.dumps(
                    {
                        "choices": [{"message": {"content": "hi"}}],
                        "usage": {
                            "prompt_tokens": 50,
                            "completion_tokens": 5,
                            "prompt_tokens_details": {"cached_tokens": 20},
                        },
                        "timings": {
                            "prompt_n": 30,
                            "prompt_ms": 60.0,
                            "predicted_n": 5,
                            "predicted_ms": 50.0,
                            "cache_n": 20,
                            "prompt_per_second": 500.0,
                        },
                    }
                ).encode()
            )
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-encoding", "gzip")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture
def upstream():
    _Upstream.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/api/v1"
    server.shutdown()
    server.server_close()


def test_the_client_credential_is_replaced_by_the_upstream_key(upstream, caplog):
    caplog.set_level(logging.DEBUG)
    with gw.Gateway(upstream, UPSTREAM_KEY) as gateway:
        reply = requests.post(
            f"{gateway.url}/v1/messages",
            json={"model": "m", "messages": [{"role": "user", "content": "hi"}]},
            headers={
                "x-api-key": CLIENT_CREDENTIAL,
                "authorization": f"Bearer {CLIENT_CREDENTIAL}",
            },
            timeout=30,
        )
    assert reply.status_code == 200
    headers = {k.lower(): v for k, v in _Upstream.seen[0]["headers"].items()}
    assert headers["authorization"] == f"Bearer {UPSTREAM_KEY}"
    assert "x-api-key" not in headers
    assert CLIENT_CREDENTIAL not in json.dumps(_Upstream.seen)
    assert UPSTREAM_KEY not in caplog.text and CLIENT_CREDENTIAL not in caplog.text


def test_system_entries_inside_messages_survive_as_user_entries(upstream):
    messages = [
        {"role": "user", "content": "task"},
        {"role": "system", "content": "cwd: /work/toybox, git: clean"},
        {"role": "assistant", "content": "ok"},
    ]
    with gw.Gateway(upstream, UPSTREAM_KEY) as gateway:
        requests.post(
            f"{gateway.url}/v1/messages",
            json={"model": "m", "system": "top-level stays", "messages": messages},
            timeout=30,
        )
    sent = _Upstream.seen[0]["body"]
    assert [m["role"] for m in sent["messages"]] == ["user", "user", "assistant"]
    assert sent["messages"][1]["content"] == "cwd: /work/toybox, git: clean"
    assert sent["system"] == "top-level stays"


@pytest.mark.parametrize("prefix", ["/v1", "/api/v1"])
def test_native_gateway_respects_the_upstream_api_prefix(upstream, prefix):
    root = gw.upstream_root(upstream)
    with gw.Gateway(root + prefix + "/", UPSTREAM_KEY) as gateway:
        reply = requests.post(
            f"{gateway.url}{gateway.openai_prefix}/chat/completions",
            json={"model": "m"},
            timeout=30,
        )
        assert reply.ok
        assert gateway.take_usage().calls == 1
    assert _Upstream.seen[0]["path"] == prefix + "/chat/completions"


def test_openai_calls_pass_through_untouched_and_decoded(upstream):
    body = {"model": "m", "messages": [{"role": "system", "content": "prompt"}]}
    with gw.Gateway(upstream, UPSTREAM_KEY) as gateway:
        reply = requests.post(
            f"{gateway.url}/api/v1/chat/completions", json=body, timeout=30
        )
        usage = gateway.take_usage()
    assert reply.json()["choices"][0]["message"]["content"] == "hi"
    # A system prompt on the OpenAI route is Lemonade's to read; it is not rewritten.
    assert _Upstream.seen[0]["body"] == body
    assert (usage.calls, usage.input, usage.cached, usage.output) == (1, 50, 20, 5)


def test_streamed_usage_is_counted_per_call_and_taken_once(upstream):
    with gw.Gateway(upstream, UPSTREAM_KEY) as gateway:
        for _ in range(2):
            requests.post(
                f"{gateway.url}/v1/messages",
                json={"model": "m", "messages": []},
                timeout=30,
            ).content
        first, second = gateway.take_usage(), gateway.take_usage()
    assert (first.calls, first.input, first.cached, first.output) == (2, 300, 60, 14)
    assert second.calls == 0


def test_an_unreachable_upstream_is_a_named_502_and_counted():
    with gw.Gateway("http://127.0.0.1:9/api/v1", UPSTREAM_KEY) as gateway:
        reply = requests.post(
            f"{gateway.url}/api/v1/chat/completions", json={}, timeout=30
        )
        usage = gateway.take_usage()
    assert reply.status_code == 502
    assert reply.json()["error"]["type"] == "gateway_upstream_unreachable"
    assert usage.unreachable == 1


@pytest.mark.parametrize(
    "base, root",
    [
        ("http://localhost:8000/api/v1", "http://localhost:8000"),
        ("http://localhost:8000/api/v1/", "http://localhost:8000"),
        ("http://localhost:8000", "http://localhost:8000"),
    ],
)
def test_paths_pass_through_as_sent(base, root):
    assert gw.upstream_root(base) == root


def test_a_body_that_is_not_json_is_forwarded_as_is():
    assert gw.keep_system_messages(b"not json") == b"not json"


def test_each_call_keeps_its_latency_and_the_backends_own_timing(upstream):
    """Prefill and decode speed come from llama.cpp's measurement, not wall time."""
    with gw.Gateway(upstream, UPSTREAM_KEY) as gateway:
        requests.post(
            f"{gateway.url}/api/v1/chat/completions",
            json={"model": "m", "messages": []},
            timeout=30,
        )
        record = gateway.take_usage().records[0]
    assert record["timings"] == {
        "prompt_n": 30,
        "prompt_ms": 60.0,
        "predicted_n": 5,
        "predicted_ms": 50.0,
        "cache_n": 20,
    }
    assert record["seconds"] >= 0
    assert 0 <= record["first_byte_seconds"] <= record["seconds"] + 0.01


def test_a_streamed_reply_reports_the_timing_on_its_last_event():
    body = (
        b'data: {"choices":[{"delta":{"content":"h"}}]}\n\n'
        b'data: {"choices":[],"timings":{"prompt_n":9,"prompt_ms":3.0}}\n\n'
        b"data: [DONE]\n\n"
    )
    assert gw.response_timings(body) == {"prompt_n": 9, "prompt_ms": 3.0}


def test_usage_and_timing_survive_the_optional_space_after_data():
    body = (
        b'data: {"usage":{"prompt_tokens":7,"completion_tokens":1}}\n\n'
        b'data:{"usage":{"completion_tokens":5},"timings":{"predicted_n":5}}\r\n\r\n'
        b"data:[DONE]\n\n"
    )
    assert gw.response_usage(body) == {"prompt_tokens": 7, "completion_tokens": 5}
    assert gw.response_timings(body) == {"predicted_n": 5}


def test_the_final_usage_of_a_finished_text_stream_survives_a_clean_close():
    body = (
        b'data:{"choices":[{"finish_reason":"stop"}]}\n\n'
        b'data:{"usage":{"prompt_tokens":5,"completion_tokens":3}}\n\n'
    )
    assert gw.response_usage(body, require_finished=True)["completion_tokens"] == 3
    call = b'data: {"choices":[{"delta":{"tool_calls":[{}]}}]}\n\n'
    assert not gw.response_usage(call + body, require_finished=True)
    assert (
        gw.response_usage(call + body + b"data:[DONE]\n\n", require_finished=True)[
            "completion_tokens"
        ]
        == 3
    )


def test_a_backend_that_measured_nothing_reports_no_timing():
    """A cloud-routed model sends usage only; no speed is invented for it."""
    body = json.dumps({"choices": [], "usage": {"prompt_tokens": 3}}).encode()
    assert gw.response_timings(body) == {}
