# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp reads pictures with the model the Python agent would read them with.

gaiacpp has no model rules of its own, so each turn the Agent UI picks the
reader by the Python agent's rule and sends it, or says why none can read them.
Before, gaiacpp sent pictures to the chat model: a cloud model without vision
answered 400 and the agent spent dozens of shell commands guessing.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import requests

import gaia.llm.lemonade_client as lemonade_client
import gaia.ui._chat_helpers as helpers
from gaia.config import GaiaConfig
from gaia.daemon.sidecars.errors import SidecarHTTPError
from gaia.llm.lemonade_client import (
    DEFAULT_MODEL_NAME,
    SMALL_DEFAULT_MODEL_NAME,
    LemonadeClientError,
)
from gaia.ui.models import ChatRequest
from gaia.ui.sidecar import daemon_client
from gaia.ui.sidecar.proxy import SidecarProxy
from gaia.ui.sse_handler import SSEOutputHandler

CLOUD_CHAT = "fireworks.deepseek-v4p1-flash"


class _Lemonade:
    """The model server's catalog: model id -> downloaded."""

    downloaded: dict = {DEFAULT_MODEL_NAME: True}
    unreadable = False

    def __init__(self, *_a, **_k):
        self.base_url = "http://127.0.0.1:13305/api/v1"

    def list_models(self, show_all=False):
        if self.unreadable:
            raise LemonadeClientError("connection refused")
        return {
            "data": [
                {"id": name, "downloaded": done}
                for name, done in self.downloaded.items()
            ]
        }

    def health_check(self):
        return {"all_models_loaded": []}


@pytest.fixture(autouse=True)
def catalog(monkeypatch):
    monkeypatch.setattr(lemonade_client, "LemonadeClient", _Lemonade)
    monkeypatch.setattr(_Lemonade, "downloaded", {DEFAULT_MODEL_NAME: True})
    monkeypatch.setattr(_Lemonade, "unreadable", False)
    return _Lemonade


class _Proxy:
    agent_id = "gaia"

    def __init__(self, capabilities=None, fails=False):
        self.bodies: list = []
        self.asked = 0
        self._capabilities = capabilities or {}
        self._fails = fails

    def init(self):
        return 200, {}

    def capabilities(self):
        self.asked += 1
        if self._fails:
            raise SidecarHTTPError(
                500, "boom", path="/v1/gaia/version", agent_id="gaia"
            )
        return self._capabilities

    def query_stream(self, body, read_timeout, on_response):
        self.bodies.append(body)
        yield {"type": "final", "answer": "ok"}

    def cancel_query(self, _rid):
        pass

    def set_bypass(self, _session_id, _on):
        pass


@pytest.fixture
def saved():
    def write(**config):
        GaiaConfig.config_path().write_text(
            json.dumps(
                {"default_model": CLOUD_CHAT, "last_model": CLOUD_CHAT, **config}
            ),
            encoding="utf-8",
        )

    return write


def _turn(monkeypatch, proxy):
    handle = SimpleNamespace(api_version="2.27", proxy=lambda: proxy)
    monkeypatch.setattr(daemon_client, "acquire_handle", lambda _id: handle)
    monkeypatch.setattr(helpers, "_replay_cloud_key_for_relay", lambda *_a: True)
    handler = SSEOutputHandler()
    helpers._dispatch_sidecar_query(
        handler,
        ChatRequest(session_id="s", message="What does this say?", agent_type="gaia"),
        [],
        None,
        "gaia",
    )
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return proxy.bodies, events


def test_a_cloud_chat_on_gaiacpp_reads_pictures_with_the_local_reading_model(
    monkeypatch, saved
):
    saved(flagship_agent="gaiacpp")
    bodies, events = _turn(monkeypatch, _Proxy({"vision_model": True}))
    [body] = bodies
    assert body["vision_model"] == DEFAULT_MODEL_NAME
    assert not [e for e in events if e["type"] == "agent_error"]


def test_the_reading_model_chosen_in_settings_reaches_gaiacpp(monkeypatch, saved):
    saved(flagship_agent="gaiacpp", vision_model="Qwen3-VL-4B-Instruct-GGUF")
    [body], _ = _turn(monkeypatch, _Proxy({"vision_model": True}))
    assert body["vision_model"] == "Qwen3-VL-4B-Instruct-GGUF"


def test_a_downloaded_tested_reader_stands_in_for_a_missing_gemma(
    monkeypatch, saved, catalog
):
    saved(flagship_agent="gaiacpp")
    catalog.downloaded = {DEFAULT_MODEL_NAME: False, SMALL_DEFAULT_MODEL_NAME: True}
    [body], _ = _turn(monkeypatch, _Proxy({"vision_model": True}))
    assert body["vision_model"] == SMALL_DEFAULT_MODEL_NAME
    assert "vision_unavailable" not in body


def test_with_no_reader_downloaded_gaiacpp_is_told_why_and_what_to_download(
    monkeypatch, saved, catalog
):
    saved(flagship_agent="gaiacpp")
    catalog.downloaded = {DEFAULT_MODEL_NAME: False}
    [body], events = _turn(monkeypatch, _Proxy({"vision_model": True}))
    assert "vision_model" not in body, "the picture must not go to the chat model"
    why = body["vision_unavailable"]
    assert f"reads images with {DEFAULT_MODEL_NAME}, which isn't downloaded" in why
    assert "Settings > Models > Model provider > Manage downloads" in why
    assert "`gaia " not in why, "a desktop user can't run a gaia command"
    assert not [e for e in events if e["type"] == "agent_error"]


def test_an_unreadable_catalog_still_sends_the_pick(monkeypatch, saved, catalog):
    saved(flagship_agent="gaiacpp")
    catalog.unreadable = True
    [body], _ = _turn(monkeypatch, _Proxy({"vision_model": True}))
    assert body["vision_model"] == DEFAULT_MODEL_NAME


def test_a_gaiacpp_that_does_not_list_it_is_sent_no_reading_model(monkeypatch, saved):
    saved(flagship_agent="gaiacpp")
    proxy = _Proxy({"one_shot_fields": ["time_limit"]})
    [body], _ = _turn(monkeypatch, proxy)
    assert "vision_model" not in body and "vision_unavailable" not in body
    assert proxy.asked == 1


def test_saved_python_alias_uses_the_native_vision_reader(monkeypatch, saved):
    saved(flagship_agent="gaiapy", vision_model="Qwen3-VL-4B-Instruct-GGUF")
    proxy = _Proxy({"vision_model": True})
    [body], _ = _turn(monkeypatch, proxy)
    assert body["vision_model"] == "Qwen3-VL-4B-Instruct-GGUF"
    assert proxy.asked == 1


def test_a_gaiacpp_that_cannot_say_stops_the_turn_with_a_reason(monkeypatch, saved):
    saved(flagship_agent="gaiacpp")
    bodies, events = _turn(monkeypatch, _Proxy(fails=True))
    assert bodies == []
    [error] = [e for e in events if e["type"] == "agent_error"]
    assert "which model reads pictures" in error["content"]
    assert "boom" in error["content"]


class _Session:
    def __init__(self, body):
        self.headers: dict = {}
        self.gets: list = []
        self._body = body

    def get(self, url, params=None, timeout=None, proxies=None):
        self.gets.append(url)
        resp = requests.Response()
        resp.status_code = 200
        resp._content = json.dumps(self._body).encode()
        return resp


@pytest.mark.parametrize(
    "version, expected",
    [
        (
            {"apiVersion": "2.27", "capabilities": {"vision_model": True}},
            {"vision_model": True},
        ),
        ({"apiVersion": "2.32"}, {}),
    ],
)
def test_capabilities_are_read_from_the_agents_own_version_route(version, expected):
    session = _Session(version)
    proxy = SidecarProxy("http://127.0.0.1:9100", agent_id="gaia", session=session)
    assert proxy.capabilities() == expected
    assert session.gets == ["http://127.0.0.1:9100/v1/gaia/version"]
