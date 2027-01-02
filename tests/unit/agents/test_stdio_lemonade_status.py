# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Why Lemonade could not be used, as the checkout reference status event reports it."""

import json
from pathlib import Path

import pytest
import requests

from gaia.llm.lemonade_client import (
    AdminKeyRequiredError,
    LemonadeAuthError,
    LemonadeClientError,
    LemonadeServerDownError,
    LemonadeUnresponsiveError,
)

stdio = pytest.importorskip("gaia_reference.stdio")

URL = "http://127.0.0.1:13305/api/v1"
WIRE = json.loads(
    (
        Path(__file__).resolve().parents[2] / "fixtures/stdio/gaia_stdio_wire.json"
    ).read_text(encoding="utf-8")
)


class _Reply:
    def __init__(self, status_code, text="{}"):
        self.status_code = status_code
        self.text = text

    def json(self):
        return json.loads(self.text)


def _serve(monkeypatch, reply):
    """Answer the real client's health probe with *reply* (a reply or an error)."""

    def get(*_args, **_kwargs):
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr("gaia.llm.lemonade_client.requests.get", get)


def _probe_raises(monkeypatch, exc):
    """A client whose health probe fails with *exc*."""

    class _Client:
        def __init__(self, base_url=None, verbose=True):
            self.base_url = base_url

        def health_check(self):
            raise exc

    monkeypatch.setattr(stdio, "LemonadeClient", _Client)


def _wrapped(cause):
    error = LemonadeClientError(f"Request failed: {cause}")
    error.__cause__ = cause
    return error


def test_a_healthy_server_is_ok_with_its_version(monkeypatch):
    _serve(monkeypatch, _Reply(200, '{"status": "ok", "version": "11.8.0"}'))

    state = stdio._lemonade_health(URL)

    assert state["lemonade_reachable"] is True
    assert state["lemonade_status"] == "ok"
    assert state["lemonade_version"] == "11.8.0"


@pytest.mark.parametrize(
    "reply, expected",
    [
        (_Reply(401), "unauthorized"),
        (_Reply(403), "unauthorized"),
        (_Reply(500), "server-error"),
        (_Reply(503), "server-error"),
        (requests.exceptions.ConnectionError("refused"), "unreachable"),
        (requests.exceptions.ReadTimeout("slow"), "unresponsive"),
    ],
    ids=["401", "403", "500", "503", "refused", "read-timeout"],
)
def test_the_real_client_s_failures_get_a_reason(monkeypatch, reply, expected):
    _serve(monkeypatch, reply)

    state = stdio._lemonade_health(URL)

    assert state["lemonade_reachable"] is False
    assert state["lemonade_status"] == expected


@pytest.mark.parametrize(
    "exc, expected",
    [
        (LemonadeServerDownError(endpoint="127.0.0.1:13305"), "not-running"),
        (
            LemonadeUnresponsiveError("no answer before the read timeout"),
            "unresponsive",
        ),
        (LemonadeAuthError("401 Unauthorized"), "unauthorized"),
        (AdminKeyRequiredError("admin key required"), "unauthorized"),
        (_wrapped(requests.exceptions.ConnectionError("refused")), "unreachable"),
        (_wrapped(requests.exceptions.ConnectTimeout("no answer")), "unreachable"),
    ],
    ids=[
        "server-down",
        "unresponsive",
        "auth",
        "admin-key",
        "wrapped-connection-error",
        "wrapped-connect-timeout",
    ],
)
def test_each_client_error_class_names_its_reason(monkeypatch, exc, expected):
    _probe_raises(monkeypatch, exc)

    state = stdio._lemonade_health(URL)

    assert state["lemonade_reachable"] is False
    assert state["lemonade_status"] == expected
    assert expected in WIRE["lemonade_status_values"]


def test_a_5xx_wins_over_the_error_class():
    error = LemonadeAuthError("odd server")
    error.http_status = 502

    assert stdio._lemonade_failure_status(error) == "server-error"


def test_a_connection_error_deep_in_the_cause_chain_is_unreachable():
    inner = _wrapped(requests.exceptions.ConnectionError("refused"))
    outer = RuntimeError("probe failed")
    outer.__cause__ = inner

    assert stdio._lemonade_failure_status(outer) == "unreachable"


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("a bug in the probe"),
        _wrapped(ValueError("not json")),
        LemonadeClientError("Request failed with status 404"),
    ],
    ids=["probe-bug", "wrapped-non-transport", "unrecognised-client-error"],
)
def test_an_unrecognised_failure_leaves_the_field_out(monkeypatch, exc):
    _probe_raises(monkeypatch, exc)

    state = stdio._lemonade_health(URL)

    assert state["lemonade_reachable"] is False
    assert "lemonade_status" not in state


def test_an_unrecognised_http_reply_leaves_the_field_out(monkeypatch):
    _serve(monkeypatch, _Reply(404, "not found"))

    state = stdio._lemonade_health(URL)

    assert state["lemonade_reachable"] is False
    assert "lemonade_status" not in state


def test_a_client_that_cannot_be_built_is_a_bad_address(monkeypatch):
    class _Unbuildable:
        def __init__(self, base_url=None, verbose=True):
            raise ValueError("invalid base_url")

    monkeypatch.setattr(stdio, "LemonadeClient", _Unbuildable)

    state = stdio._lemonade_health("http:/not-a-url")

    assert state == {
        "lemonade_base_url": "http:/not-a-url",
        "lemonade_reachable": False,
        "lemonade_status": "bad-address",
    }
