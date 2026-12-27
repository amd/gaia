# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A side request never makes a chat outgrow the window they share.

The model server here fails every running request once they outgrow its window,
as llama.cpp does with ``--kv-unified``.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from gaia.daemon import broker_client
from gaia.llm import lemonade_client, window_share
from gaia.llm.lemonade_client import CONVERSATION_SLOT, SIDE_SLOT, LemonadeClient
from gaia.llm.window_share import WindowShare, folder_for, tokens_at_most

pytestmark = pytest.mark.allow_network

REPO = Path(__file__).resolve().parents[2]
MODEL = "Qwen3.5-4B-GGUF"
WINDOW = 32768
FULL_CHAT, SMALL_CHAT, SIDE = 32100, 8000, 900
REPLY = 100


@pytest.fixture(autouse=True)
def _own_home(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(lemonade_client, "_PARALLEL_CAPACITY", {})
    monkeypatch.setattr(lemonade_client, "_SHARED_WINDOWS", {})
    monkeypatch.setattr(broker_client, "_discovery_enabled", False)
    monkeypatch.delenv("GAIA_MODEL_BROKER_URL", raising=False)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, flags: str) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.flags = flags
        self.lock = threading.Condition()
        self.running: dict[int, int] = {}
        self.failed: set[int] = set()
        self.most = 0
        self.slots: list[int] = []
        self.text_requests: list[dict] = []


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, *_args) -> None:
        pass

    def _json(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        loaded = {
            "model_name": MODEL,
            "recipe": "llamacpp",
            "type": "llm",
            "recipe_options": {"ctx_size": WINDOW, "llamacpp_args": self.server.flags},
        }
        self._json(200, {"status": "ok", "all_models_loaded": [loaded]})

    def do_POST(self) -> None:  # noqa: N802 - stdlib name
        srv = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/v1/completions":
            srv.text_requests.append(body)
            data = (
                b'data: {"choices":[{"index":0,"text":"ok","finish_reason":"stop"}]}\n\n'
                b"data: [DONE]\n\n"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        slot = body.get("id_slot", SIDE_SLOT)
        with srv.lock:
            srv.lock.wait_for(lambda: slot not in srv.running)
            srv.slots.append(slot)
            srv.running[slot] = len(body["messages"][0]["content"]) // 2
            srv.most = max(srv.most, len(srv.running))
            if sum(srv.running.values()) > WINDOW - REPLY:
                srv.failed.update(srv.running)
        time.sleep(0.8 if slot == CONVERSATION_SLOT else 0.4)
        with srv.lock:
            del srv.running[slot]
            overflowed = slot in srv.failed
            srv.failed.discard(slot)
            srv.lock.notify_all()
        if overflowed:
            self._json(500, {"error": {"message": "Context size has been exceeded."}})
            return
        message = {"role": "assistant", "content": "ok"}
        self._json(200, {"choices": [{"message": message, "finish_reason": "stop"}]})


@pytest.fixture
def serve():
    made: list[_Server] = []

    def start(flags: str = "--parallel 2 --kv-unified") -> _Server:
        server = _Server(flags)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        made.append(server)
        return server

    yield start
    for server in made:
        server.shutdown()
        server.server_close()


def _ask(server: _Server, slot: int, tokens: int) -> dict:
    client = LemonadeClient(
        base_url=f"http://127.0.0.1:{server.server_port}/api/v1", verbose=False
    )
    client.health_check()
    return client.chat_completions(
        MODEL,
        [{"role": "user", "content": "x" * tokens * 2}],
        max_tokens=REPLY,
        auto_download=False,
        id_slot=slot,
    )


#: A second GAIA process: this one's requests to a model already take turns.
_OTHER = """
import sys
sys.path[:0] = {path!r}
from tests.unit.test_window_share import _ask
class S: server_port = {port}
print(_ask(S, {slot}, {tokens})["choices"][0]["message"]["content"])
"""


def _elsewhere(server: _Server, slot: int, tokens: int) -> subprocess.Popen:
    code = _OTHER.format(
        path=[str(REPO), str(REPO / "src")],
        port=server.server_port,
        slot=slot,
        tokens=tokens,
    )
    return subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True
    )


def _wait_until_running(server: _Server, slot: int) -> None:
    deadline = time.monotonic() + 60
    while slot not in server.running:
        assert time.monotonic() < deadline, "the other process never asked"
        time.sleep(0.01)


@pytest.mark.parametrize("first", [CONVERSATION_SLOT, SIDE_SLOT])
def test_a_side_request_and_a_full_chat_in_two_processes_both_answer(serve, first):
    server = serve()
    sizes = {CONVERSATION_SLOT: FULL_CHAT, SIDE_SLOT: SIDE}
    other = _elsewhere(server, first, sizes[first])
    _wait_until_running(server, first)
    second = SIDE_SLOT if first == CONVERSATION_SLOT else CONVERSATION_SLOT
    _ask(server, second, sizes[second])
    assert other.communicate(timeout=60)[0].strip() == "ok"
    assert server.most == 1


def test_a_side_request_runs_beside_a_small_chat(serve):
    server = serve()
    other = _elsewhere(server, CONVERSATION_SLOT, SMALL_CHAT)
    _wait_until_running(server, CONVERSATION_SLOT)
    _ask(server, SIDE_SLOT, SIDE)
    assert other.communicate(timeout=60)[0].strip() == "ok"
    assert server.most == 2


@pytest.mark.parametrize("cap, expected", [(120.0, 0.3), (0.1, 0.1)])
def test_a_side_request_takes_the_shorter_of_its_callers_limit_and_the_cap(
    serve, monkeypatch, cap, expected
):
    monkeypatch.setattr(window_share, "SIDE_WAIT_LIMIT_S", cap)
    server = serve()
    folder = folder_for(f"http://127.0.0.1:{server.server_port}/api/v1", MODEL)
    chat = WindowShare(folder, chat=True, tokens=WINDOW, window=WINDOW)
    assert chat.try_enter()
    try:
        with broker_client.lease_wait_limit(0.3):
            with pytest.raises(broker_client.BrokerUnavailableError) as raised:
                _ask(server, SIDE_SLOT, SIDE)
            assert broker_client.current_wait_limit()[0] == 0.3
    finally:
        chat.leave()
    assert raised.value.status_code == 504
    assert f"{expected:g}s wait limit" in str(raised.value)
    assert server.slots == []
    assert list(folder.glob("*-*")) == []


def _client_with_loaded(monkeypatch, *entries):
    client = LemonadeClient(base_url="http://127.0.0.1:1/api/v1", verbose=False)
    health = {"status": "ok", "all_models_loaded": list(entries)}

    def reply(method, url, *args, **kwargs):
        return health if url.endswith("/health") else {}

    monkeypatch.setattr(client, "_send_request", reply)
    assert client.health_check() == health
    return client


@pytest.mark.parametrize("target", [f"user.{MODEL}", None])
def test_an_unload_forgets_only_the_affected_windows(monkeypatch, target):
    options = {"ctx_size": WINDOW, "llamacpp_args": "--parallel 2 --kv-unified"}
    entry = {"model_name": MODEL, "recipe": "llamacpp", "recipe_options": options}
    client = _client_with_loaded(monkeypatch, entry, dict(entry, model_name="other"))
    assert lemonade_client._SHARED_WINDOWS[(client.base_url, MODEL)] == WINDOW
    client.unload_model(target)
    expected = {(client.base_url, "other"): WINDOW} if target else {}
    assert lemonade_client._SHARED_WINDOWS == expected


@pytest.mark.parametrize(
    "metadata, slots, shared",
    [
        ({"recipe_options": "unknown"}, 1, False),
        ({"launch_command": 7}, 2, True),
        ({"launch_command": ["-np", "1"]}, 1, False),
        ({"recipe_options": {"ctx_size": WINDOW, "llamacpp_args": 7}}, 1, False),
    ],
)
def test_health_uses_only_valid_slot_metadata(monkeypatch, metadata, slots, shared):
    entry = {
        "model_name": MODEL,
        "recipe": "llamacpp",
        "recipe_options": {"ctx_size": WINDOW, "llamacpp_args": "-np 2 -kvu"},
        **metadata,
    }
    client = _client_with_loaded(monkeypatch, entry)
    assert client.slot_count(MODEL) == slots
    assert ((client.base_url, MODEL) in lemonade_client._SHARED_WINDOWS) is shared


def test_slots_with_windows_of_their_own_never_wait(serve):
    server = serve("--parallel 2")
    folder = folder_for(f"http://127.0.0.1:{server.server_port}/api/v1", MODEL)
    chat = WindowShare(folder, chat=True, tokens=WINDOW, window=WINDOW)
    assert chat.try_enter()
    try:
        _ask(server, SIDE_SLOT, SIDE)
    finally:
        chat.leave()


def test_a_side_request_takes_turns_when_the_folder_cannot_be_used(serve, tmp_path):
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "run").write_text("a file where the folder should be")
    server = serve()
    _ask(server, SIDE_SLOT, SIDE)
    assert server.slots == [CONVERSATION_SLOT]


@pytest.mark.parametrize("blocked", [True, False])
def test_streaming_text_sends_the_slot_chosen_for_the_window(serve, tmp_path, blocked):
    if blocked:
        (tmp_path / "home").mkdir()
        (tmp_path / "home" / "run").touch()
    server = serve()
    client = LemonadeClient(
        base_url=f"http://127.0.0.1:{server.server_port}/api/v1", verbose=False
    )
    client.health_check()
    extra = {"id_slot": SIDE_SLOT, "repeat_penalty": 1.1}
    chunks = list(
        client.completions(
            MODEL, "hello", stream=True, auto_download=False, extra_body=extra
        )
    )
    assert chunks[0]["choices"][0]["text"] == "ok"
    (sent,) = server.text_requests
    assert sent["id_slot"] == (CONVERSATION_SLOT if blocked else SIDE_SLOT)
    assert sent["repeat_penalty"] == 1.1
    assert extra["id_slot"] == SIDE_SLOT


def test_a_chat_goes_before_a_side_request_that_came_later(tmp_path):
    def place(chat, tokens):
        return WindowShare(tmp_path, chat=chat, tokens=tokens, window=WINDOW)

    running, chat, late = place(False, 3000), place(True, 31000), place(False, 3000)
    assert running.try_enter()
    assert not chat.try_enter()
    assert not late.try_enter()
    running.leave()
    assert chat.try_enter()
    assert not late.try_enter()
    chat.leave()
    assert late.try_enter()
    late.leave()


def test_with_no_chat_running_a_side_request_never_waits(tmp_path):
    places = [
        WindowShare(tmp_path, chat=False, tokens=WINDOW, window=WINDOW)
        for _ in range(2)
    ]
    assert [p.try_enter() for p in places] == [True, True]
    for p in places:
        p.leave()


def test_a_place_left_by_an_ended_process_is_removed(tmp_path):
    left = tmp_path / "chat-32768-1-1"
    left.touch()
    side = WindowShare(tmp_path, chat=False, tokens=1000, window=WINDOW)
    assert side.try_enter()
    assert not left.exists()
    side.leave()


def test_python_and_gaiacpp_keep_the_same_files():
    """cpp/tests/test_window_share.cpp pins the same folder and counts."""
    assert folder_for("http://localhost:13305/api/v1", "user.Qwen3.5-4B-GGUF").name == (
        "13305-qwen3.5-4b-gguf"
    )
    assert tokens_at_most("1234ab") == 4 + 2  # the quotes count too
    source = (REPO / "cpp" / "src" / "window_share.cpp").read_text(encoding="utf-8")
    for shared in ('"guard.lock"', '"chat-" : "side-"', '"run" / "window"'):
        assert shared in source
