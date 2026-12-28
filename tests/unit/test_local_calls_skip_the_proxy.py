# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""GAIA's calls to servers on this PC never go through a proxy.

A proxy can't reach this PC, and the HTTP libraries use one even for 127.0.0.1.
So every HTTP call in GAIA says how it treats the proxy, through ``gaia.this_pc``.
"""

import ast
import http.server
import os
import re
import threading
from pathlib import Path

import httpx
import pytest
import requests

from gaia import this_pc
from tests.fixtures.fake_proxy import FakeProxy

pytestmark = pytest.mark.allow_network

_REPO = Path(__file__).resolve().parents[2]
_SOURCES = (_REPO / "src" / "gaia", _REPO / "hub" / "agents" / "gaia" / "python")

_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "request"}

#: Files whose calls only go to a fixed address on the internet, or that build their
#: own direct client. A file that calls a server on this PC never belongs here.
_NOT_THIS_PC = {
    "src/gaia/agents/tools/_calendar/google.py": "Google",
    "src/gaia/agents/tools/_calendar/graph.py": "Microsoft",
    "src/gaia/agents/tools/_email/gmail.py": "Google",
    "src/gaia/agents/tools/_email/graph.py": "Microsoft",
    "src/gaia/agents/tools/_email/fixture.py": "in-memory transport",
    "src/gaia/audio/diarize.py": "model download",
    "src/gaia/automations/github.py": "GitHub",
    "src/gaia/connectors/flow.py": "sign-in providers",
    "src/gaia/connectors/mcp_server.py": "sign-in providers",
    "src/gaia/connectors/tokens.py": "sign-in providers",
    "src/gaia/eval/bench/swebench.py": "dataset download",
    "src/gaia/eval/model_log.py": "session with trust_env off",
    "src/gaia/eval/retrieval/sources.py": "dataset download",
    "src/gaia/installer/lemonade_installer.py": "installer download",
    "src/gaia/llm/failure_record.py": "session with trust_env off",
    "src/gaia/messaging/discord/adapter.py": "Discord",
    "src/gaia/messaging/discord/github_watch.py": "GitHub",
    "src/gaia/messaging/discord/transport.py": "Discord",
    "src/gaia/messaging/slack/adapter.py": "Slack",
    "src/gaia/messaging/telegram_api.py": "Telegram",
    "src/gaia/schedule/sinks.py": "Telegram",
    "src/gaia/skills/cli.py": "skill download",
    "src/gaia/this_pc.py": "the helper itself",
    "src/gaia/web/client.py": "web pages; refuses addresses on this PC",
}


def _undecided(source: str) -> list:
    """The lines of *source* whose HTTP call doesn't say how it treats a proxy."""
    found = []
    session = "requests.Session(" in source or "self._session" in source
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            names = {alias.name for alias in node.names}
            hidden = {
                "requests": _VERBS | {"Session"},
                "httpx": _VERBS | {"stream", "Client", "AsyncClient"},
                "urllib.request": {"urlopen", "build_opener"},
                "openai": {"OpenAI", "AsyncOpenAI"},
            }.get(node.module or "", set())
            if names & hidden:
                found.append(node.lineno)
        if not isinstance(node, ast.Call):
            continue
        called = ast.unparse(node.func)
        module, _, name = called.rpartition(".")
        given = {keyword.arg for keyword in node.keywords}
        needs = None
        if re.search(r"\brequests\b", module) and name in _VERBS:
            needs = {"proxies"}  # also (session or requests).get
        elif session and module.endswith("session") and name in _VERBS:
            needs = {"proxies"}
        elif module == "httpx" and name in _VERBS | {"stream"}:
            needs = {"trust_env"}
        elif called in ("httpx.Client", "httpx.AsyncClient"):
            needs = {"trust_env", "mounts"}
        elif called in ("urllib.request.urlopen", "urllib.request.build_opener"):
            needs = set()
        elif name in ("ClientSession",) and "trust_env" in given:
            needs = set()  # aiohttp reads proxy settings only when asked to
        if needs is not None and not needs & given:
            found.append(node.lineno)
    return found


def test_every_http_call_says_how_it_treats_a_proxy():
    undecided = []
    for root in _SOURCES:
        for path in sorted(root.rglob("*.py")):
            name = path.relative_to(_REPO).as_posix()
            if name in _NOT_THIS_PC or "/packaging/" in name or "/tests/" in name:
                continue
            lines = _undecided(path.read_text(encoding="utf-8"))
            undecided += [f"{name}:{line}" for line in lines]
    assert not undecided, (
        "These calls would go through a proxy even to a server on this PC. Pass "
        "proxies=proxies_for(url), trust_env=follows_proxy(url) or "
        "mounts=direct_mounts(), or use urlopen, all from gaia.this_pc: "
        + ", ".join(undecided)
    )


@pytest.mark.parametrize(
    "call",
    [
        "requests.get('http://127.0.0.1:1/')",
        "self._session.post(url, json={})",
        "(session or requests).get(url)",
        "httpx.post(url)",
        "httpx.AsyncClient(timeout=5)",
        "urllib.request.urlopen(url)",
        "from requests import get",
        "from openai import OpenAI",
    ],
)
def test_the_check_catches_a_new_call(call):
    assert _undecided(call) == [1]


def test_files_marked_as_not_this_pc_still_exist():
    assert [name for name in _NOT_THIS_PC if not (_REPO / name).is_file()] == []


@pytest.mark.parametrize(
    "url, expected",
    [
        ("http://localhost:13305/api/v1", True),
        ("http://LOCALHOST:1", True),
        ("http://app.localhost", True),
        ("http://127.0.0.1:4200", True),
        ("http://[::1]:80/", True),
        ("http://0.0.0.0:80/", True),
        ("http://192.168.1.20:13305", False),
        ("http://notlocalhost:1", False),
        ("http://127.0.0.1.example.com", False),
        ("https://example.com/?u=http://localhost", False),
        ("", False),
    ],
)
def test_is_this_pc(url, expected):
    assert this_pc.is_this_pc(url) is expected


class _Local(http.server.BaseHTTPRequestHandler):
    def do_HEAD(self):  # pylint: disable=invalid-name
        self.do_GET()

    def do_GET(self):  # pylint: disable=invalid-name
        moved = self.path == "/moved"
        self.send_response(307 if moved else 200)
        if moved:
            self.send_header("Location", "/here")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):  # pylint: disable=arguments-differ
        pass


@pytest.fixture
def local_port():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Local)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


@pytest.fixture(params=["HTTP_PROXY", "ALL_PROXY"])
def proxy(request, monkeypatch):
    for name in list(os.environ):
        if name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    with FakeProxy() as running:
        monkeypatch.setenv(request.param, running.env[request.param])
        yield running


def _by_requests(url):
    return requests.get(url, proxies=this_pc.proxies_for(url), timeout=10).status_code


def _by_httpx(url):
    follows = this_pc.follows_proxy(url)
    return httpx.get(
        url, trust_env=follows, follow_redirects=True, timeout=10
    ).status_code


def _by_httpx_client(url):
    with httpx.Client(
        mounts=this_pc.direct_mounts(), follow_redirects=True, timeout=10
    ) as client:
        return client.get(url).status_code


def _by_urlopen(url):
    with this_pc.urlopen(url, timeout=10) as response:
        return response.status


_LIBRARIES = [_by_requests, _by_httpx, _by_httpx_client, _by_urlopen]


@pytest.mark.parametrize("call", _LIBRARIES)
@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_a_server_on_this_pc_is_reached_directly(call, host, proxy, local_port):
    assert call(f"http://{host}:{local_port}/moved") == 200
    assert proxy.asked == []


@pytest.mark.parametrize("call", [_by_requests, _by_httpx, _by_httpx_client])
def test_a_server_elsewhere_still_follows_the_proxy_settings(call, proxy):
    assert call("http://model-server.invalid/v1") == 502
    assert proxy.asked == ["GET http://model-server.invalid/v1 HTTP/1.1"]


def test_the_native_agent_is_fetched_directly_from_a_mirror_on_this_pc(
    proxy, local_port
):
    from gaia.daemon.sidecars import gaiacpp_fetch

    assert gaiacpp_fetch._size(f"http://127.0.0.1:{local_port}/moved", None) == 0
    assert proxy.asked == []


def test_the_openai_client_reaches_this_pc_directly(proxy, local_port):
    from gaia.llm.lazy_openai import OpenAI

    client = OpenAI(
        base_url=f"http://127.0.0.1:{local_port}/v1", api_key="x", max_retries=0
    )
    client.get("/moved", cast_to=httpx.Response)
    assert proxy.asked == []


def test_the_terminal_ui_client_reaches_this_pc_directly(proxy, local_port):
    from gaia.mcp.servers import tui_mcp

    info = {"host": "127.0.0.1", "port": local_port, "token": "x", "pid": 1}
    assert tui_mcp._raw_request(info, "GET", "/status", timeout=10).status_code == 200
    assert proxy.asked == []
