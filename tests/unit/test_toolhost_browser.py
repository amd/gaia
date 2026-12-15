# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The live browser tools as gaiacpp reaches them: the tool host's ``browser`` builtin.

A fake browser stands in for Playwright, so these run anywhere and open nothing.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from gaia.agents.tools.browser_use_tools import BrowserUseToolsMixin
from gaia.browser import driver as browser_driver
from gaia.browser import session as session_store
from gaia.toolhost import ToolHost
from gaia.toolhost.server import serve

REPO = Path(__file__).resolve().parents[2]
SITE = "https://shop.example"


class _FakeBrowser:
    """A browser whose every page offers a search box and a 'Place order' button."""

    opened: list = []

    def __init__(self, *, headless=None, storage_state=None, allow_navigation=None):
        self.started = False
        self.closed = False
        self.storage_state = storage_state
        self.url = "about:blank"
        _FakeBrowser.opened.append(self)

    where = "[headless browser]"

    def start(self):
        self.started = True

    def close(self):
        self.closed = True
        self.started = False

    def _snap(self):
        return {
            "url": self.url,
            "title": "Shop",
            "elements": [
                {"ref": "e1", "role": "textbox", "name": "Search"},
                {"ref": "e2", "role": "button", "name": "Place order"},
            ],
            "truncated": False,
            "text": "Cart: 1 item.",
        }

    def goto(self, url):
        self.url = url
        return self._snap()

    def snapshot(self):
        return self._snap()

    def click(self, ref):
        return self._snap()

    def type_text(self, ref, text, press_enter=False):
        return self._snap()

    def origin_has_cookies(self, origin):
        return self.storage_state is not None


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    _FakeBrowser.opened = []
    monkeypatch.setattr(browser_driver, "installed", lambda: True)
    monkeypatch.setattr(browser_driver, "PlaywrightDriver", _FakeBrowser)
    monkeypatch.setattr(
        session_store, "_sessions_path", lambda: tmp_path / "browser" / "sessions"
    )
    # Public sites only in these tests; no name is looked up.
    monkeypatch.setattr(
        BrowserUseToolsMixin, "_check_navigable", staticmethod(lambda url: None)
    )
    return tmp_path


def _exchange(host, *requests):
    reader = io.StringIO("".join(json.dumps(r) + "\n" for r in requests))
    writer = io.StringIO()
    serve(host, reader, writer)
    return {r["id"]: r for r in map(json.loads, writer.getvalue().splitlines())}


def _init():
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}


def _meta(folder, chat="chat-1", request="Find a desk lamp"):
    return {
        "gaia/allowed_paths": [str(folder)],
        "gaia/chat": chat,
        "gaia/request": request,
    }


def _call(rid, name, args, meta):
    params = {"name": name, "arguments": args, "_meta": meta}
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": params}


def _ask(rid, name, args, meta):
    params = {"name": name, "arguments": args, "_meta": meta}
    return {
        "jsonrpc": "2.0",
        "id": rid,
        "method": "gaia/confirmation",
        "params": params,
    }


def test_the_browser_host_serves_the_headless_browser_tools(browser):
    replies = _exchange(
        ToolHost(builtin="browser"),
        _init(),
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    names = {t["name"] for t in replies[2]["result"]["tools"]}
    assert names == {
        "browser_open",
        "browser_snapshot",
        "browser_click",
        "browser_type",
        "browser_login",
        "browser_back",
        "browser_find",
        "browser_sessions",
    }


def test_without_playwright_a_call_says_what_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(browser_driver, "installed", lambda: False)
    replies = _exchange(
        ToolHost(builtin="browser"),
        _init(),
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        _call(3, "browser_open", {"url": SITE}, _meta(tmp_path)),
        _ask(4, "browser_open", {"url": SITE}, _meta(tmp_path)),
    )
    assert replies[2]["result"]["tools"] == []
    # Nothing to approve: the call itself says what is missing.
    assert replies[4]["result"] == {"needed": False, "note": ""}
    refused = replies[3]["result"]
    assert refused["isError"] is True
    assert "live browser isn't installed" in refused["content"][0]["text"]


def test_reading_asks_nothing_and_an_irreversible_click_asks(browser):
    meta = _meta(browser)
    replies = _exchange(
        ToolHost(builtin="browser"),
        _init(),
        _ask(2, "browser_open", {"url": SITE}, meta),
        _call(3, "browser_open", {"url": SITE}, meta),
        _ask(4, "browser_click", {"ref": "e1"}, meta),
        _ask(5, "browser_click", {"ref": "e2"}, meta),
        _ask(6, "browser_login", {"url": SITE}, meta),
    )
    assert replies[2]["result"] == {"needed": False, "note": ""}
    assert "Place order" in replies[3]["result"]["content"][0]["text"]
    assert replies[4]["result"]["needed"] is False
    assert replies[5]["result"]["needed"] is True, "'Place order' can't be undone"
    assert replies[6]["result"]["needed"] is True, "signing in always asks"


def test_a_saved_sign_in_asks_first_unless_the_user_named_the_site(
    browser, monkeypatch
):
    monkeypatch.setattr(session_store, "has_saved", lambda url: True)
    replies = _exchange(
        ToolHost(builtin="browser"),
        _init(),
        _ask(2, "browser_open", {"url": SITE}, _meta(browser)),
        _ask(
            3,
            "browser_open",
            {"url": SITE},
            _meta(browser, request=f"Open {SITE} and check my order"),
        ),
    )
    first = replies[2]["result"]
    assert first["needed"] is True
    assert "sign-in you saved" in first["note"]
    assert replies[3]["result"] == {"needed": False, "note": ""}


def test_a_new_chat_closes_the_browser_and_forgets_its_sign_ins(browser, monkeypatch):
    monkeypatch.setattr(session_store, "has_saved", lambda url: True)
    monkeypatch.setattr(session_store, "load", lambda url: {"cookies": []})
    named = f"Open {SITE}"
    first = _meta(browser, request=named)
    replies = _exchange(
        ToolHost(builtin="browser"),
        _init(),
        _call(2, "browser_open", {"url": SITE}, first),
        _ask(3, "browser_click", {"ref": "e1"}, first),
        _ask(4, "browser_open", {"url": SITE}, _meta(browser, chat="chat-2")),
    )
    assert "Place order" in replies[2]["result"]["content"][0]["text"], replies[2]
    assert _FakeBrowser.opened[-1].storage_state == {"cookies": []}, "signed in"
    assert replies[3]["result"]["needed"] is True, "acting while signed in asks"
    assert _FakeBrowser.opened[-1].closed, "the next chat's browser starts fresh"
    assert replies[4]["result"]["needed"] is True, "the sign-in is asked about again"


def test_a_confirmation_that_cant_be_answered_is_an_error_not_a_yes(browser):
    replies = _exchange(
        ToolHost(builtin="browser"),
        _init(),
        _ask(2, "browser_click", {"ref": "e2"}, {"gaia/allowed_paths": [str(browser)]}),
        _ask(3, "no_such_tool", {}, _meta(browser)),
        _ask(4, "browser_click", "e2", _meta(browser)),
    )
    for rid in (2, 3, 4):
        assert "error" in replies[rid] and "result" not in replies[rid], replies[rid]
    assert "gaia/chat" in replies[2]["error"]["message"]


def test_the_host_serves_the_arguments_gaiacpp_offers(browser):
    fixture = json.loads(
        (REPO / "tests" / "fixtures" / "browser_tool_params.json").read_text("utf-8")
    )["tools"]
    replies = _exchange(
        ToolHost(builtin="browser"),
        _init(),
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    served = {}
    for t in replies[2]["result"]["tools"]:
        schema = t["inputSchema"]
        required = set(schema.get("required") or [])
        served[t["name"]] = {p: p in required for p in schema.get("properties") or {}}
    assert served == fixture
