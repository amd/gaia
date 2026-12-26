# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp is told where the app itself answers, so a shell request there always asks.

The desktop app starts its backend on a new port each time, which gaiacpp has
no other way to know.
"""

from __future__ import annotations

import sys

import pytest
import uvicorn

import gaia.ports as ports
import gaia.ui._chat_helpers as helpers
import gaia.ui.server as server
from gaia import cli
from tests.unit.chat.ui.test_relayed_ctx_size import _Proxy, _turn, sized  # noqa: F401

APP_PORT = 54321
CAN = {"vision_model": True, "ctx_size": True, "app_ports": True}


@pytest.fixture(autouse=True)
def no_ports(monkeypatch):
    monkeypatch.setattr(ports, "_app_ports", set())


def test_a_backend_started_as_the_desktop_app_does_sends_its_port(monkeypatch):
    served = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **k: served.update(k))
    monkeypatch.setattr(server, "start_model_server_owner", lambda: None)
    monkeypatch.setattr(
        sys, "argv", ["gaia", "chat", "--ui", "--ui-port", str(APP_PORT)]
    )
    try:
        cli.main()
    except SystemExit as exc:
        assert not exc.code
    assert served["port"] == APP_PORT

    [body], errors = _turn(monkeypatch, _Proxy(CAN), flagship_agent="gaiacpp")
    assert body["app_ports"] == [APP_PORT] and not errors


def test_a_gaiacpp_that_does_not_take_them_is_sent_none(monkeypatch):
    ports.note_app_port(APP_PORT)
    old = {"vision_model": True, "ctx_size": True}
    [body], errors = _turn(monkeypatch, _Proxy(old), flagship_agent="gaiacpp")
    assert "app_ports" not in body and not errors
    monkeypatch.setattr(helpers, "_turn_program", lambda _agent: "gaiapy")
    assert helpers._relayed_app_ports(_Proxy(CAN), "gaia") is None


def test_a_port_gaiacpp_knows_or_cannot_use_is_not_sent(monkeypatch):
    ports.note_app_port(0)
    ports.note_app_port(ports.AGENT_UI_PORT)
    [body], errors = _turn(monkeypatch, _Proxy(CAN), flagship_agent="gaiacpp")
    assert "app_ports" not in body and not errors
