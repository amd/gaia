# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Mail tool errors must not echo the message or thread id they were given."""

import json
import logging
from urllib.parse import quote

import httpx
import pytest

from gaia.agents.tools._email.gmail import GmailReadBackend
from gaia.agents.tools._email.graph import GRAPH_API_BASE, OutlookReadBackend
from gaia.mail_service import MailService


def _service(monkeypatch, call):
    service = MailService()
    monkeypatch.setattr(service, "_email_call", call)
    return service


def _dispatch(service, method, args):
    return service.dispatch(method, {"turn": 1, "surface": "cli", "args": args})


def test_failed_read_does_not_echo_the_message_id(monkeypatch, caplog):
    def call(method, *args, **kwargs):
        raise RuntimeError(f"backend rejected message {args[0]}")

    service = _service(monkeypatch, call)
    with caplog.at_level(logging.INFO):
        out = _dispatch(service, "read_email", {"message_id": "m1"})
    assert out["success"] is False
    assert out["error"]
    assert "m1" not in json.dumps(out)
    assert "m1" not in caplog.text


def test_failed_thread_read_does_not_echo_the_thread_id(monkeypatch, caplog):
    def call(method, *args, **kwargs):
        raise RuntimeError(f"backend rejected thread {args[0]}")

    service = _service(monkeypatch, call)
    with caplog.at_level(logging.INFO):
        out = _dispatch(service, "get_thread", {"thread_id": "t1"})
    assert out["success"] is False
    assert out["error"]
    assert "t1" not in json.dumps(out)
    assert "t1" not in caplog.text


@pytest.mark.parametrize("identifier", ["part/abc+def=", "part\nabc", ["part-abc"]])
def test_rejected_identifier_is_private_even_when_escaped(
    monkeypatch, caplog, identifier
):
    def call(method, key):
        encoded = quote(str(key), safe="")
        raise ValueError(f"Invalid {key!r} for {encoded}. Try another message.")

    service = _service(monkeypatch, call)
    out = _dispatch(service, "read_email", {"message_id": identifier})
    assert out["success"] is False
    assert "Try another message" in out["error"]
    assert "part" not in str(out) + caplog.text


def test_empty_thread_guides_without_echoing_the_thread_id(monkeypatch, caplog):
    def call(method, *args, **kwargs):
        return {"messages": []}

    service = _service(monkeypatch, call)
    with caplog.at_level(logging.INFO):
        out = _dispatch(service, "get_thread", {"thread_id": "t1"})
    assert out["success"] is False
    assert "no messages" in out["error"]
    assert "thread_id" in out["error"]
    assert "t1" not in json.dumps(out)
    assert "t1" not in caplog.text


def test_thread_budget_refusal_does_not_echo_the_thread_id(monkeypatch, caplog):
    def call(method, *args, **kwargs):
        return {"messages": [{"body": "x" * 500} for _ in range(3)]}

    service = _service(monkeypatch, call)
    service._email_turn_budget_chars = lambda: 1_000
    service._email_turn_reset_if_stale()
    service._email_turn_body_chars = 900
    with caplog.at_level(logging.INFO):
        out = _dispatch(service, "get_thread", {"thread_id": "t1"})
    assert out["success"] is False
    assert out["turn_budget_exhausted"] is True
    assert "3 messages" in out["error"]
    assert "t1" not in json.dumps(out)
    assert "t1" not in caplog.text


def test_normal_provider_error_is_preserved(monkeypatch, caplog):
    def call(method, *args, **kwargs):
        raise RuntimeError("mailbox is not connected")

    service = _service(monkeypatch, call)
    with caplog.at_level(logging.INFO):
        out = _dispatch(service, "read_email", {"message_id": "m1"})
    assert out["success"] is False
    assert out["error"] == "mailbox is not connected"
    assert "mailbox is not connected" in caplog.text


def test_successful_read_still_returns_the_message(monkeypatch):
    def call(method, *args, **kwargs):
        return {"id": "m1", "body": "hello"}

    service = _service(monkeypatch, call)
    out = _dispatch(service, "read_email", {"message_id": "m1"})
    assert out["success"] is True
    assert out["message"]["id"] == "m1"


@pytest.mark.parametrize("backend", [GmailReadBackend, OutlookReadBackend])
@pytest.mark.parametrize(
    ("method", "field"), [("read_email", "message_id"), ("get_thread", "thread_id")]
)
def test_httpx_info_log_redacts_requested_id_on_404(backend, method, field, caplog):
    requested = []

    def handler(request):
        requested.append(request)
        return httpx.Response(404, json={"error": {"code": "ErrorItemNotFound"}})

    identifier = "msg-abc" if backend is GmailReadBackend else "part/abc+def="
    with httpx.Client(
        transport=httpx.MockTransport(handler), trust_env=False
    ) as client:
        service = MailService()
        service._email_backend = backend(lambda: "synthetic", http_client=client)
        with caplog.at_level(logging.INFO, logger="httpx"):
            out = _dispatch(service, method, {field: identifier})
    assert len(requested) == 1
    assert out["success"] is False
    assert "abc" not in json.dumps(out) + caplog.text
    assert "HTTP Request" in caplog.text


def test_mail_log_filter_omits_query_terms_but_preserves_non_mail_requests(caplog):
    transport = httpx.MockTransport(lambda request: httpx.Response(200))
    with httpx.Client(transport=transport, trust_env=False) as client:
        with caplog.at_level(logging.INFO, logger="httpx"):
            client.get(
                f"{GRAPH_API_BASE}/me/messages", params={"$search": "private-query"}
            )
            client.get(
                f"{GRAPH_API_BASE}/me/events", params={"$filter": "public-example"}
            )
    assert "private-query" not in caplog.text
    assert "public-example" in caplog.text
