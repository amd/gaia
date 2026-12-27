# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Auto's check when the model server dies under it.

Real sockets and the real model client against a local server that crashes on
purpose. Whatever happens, a call runs only on a verdict the model gave.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from gaia.llm.lemonade_client import (
    LemonadeClientError,
    LemonadeServerDownError,
    model_server_stopped,
)
from gaia.ui import auto_mode
from gaia.ui.auto_mode import AutoReviewer, model_asker, model_reloader

pytestmark = pytest.mark.allow_network

MODEL = "Fake-Model-GGUF"
#: What Lemonade sent when llama-server died twice under one check.
WATCHDOG = json.dumps(
    {
        "error": {
            "code": "backend_watchdog_reset",
            "message": "llama-server backend connection failed during request",
            "type": "backend_error",
        }
    }
).encode()


class CrashingLemonade:
    """Lemonade with one model, whose next answers are *script*: ``"drop"``
    (the connection dies), ``"watchdog"`` (its 500) or a reply's text."""

    def __init__(self, *script, comes_back=True):
        self.script = list(script)
        self.comes_back = comes_back
        self.loaded = True
        self.asked = 0
        self.loads = 0
        self.loading = threading.Event()
        self.release = threading.Event()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, body):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                entry = {"model_name": MODEL, "id": MODEL, "recipe": "llamacpp"}
                entry["recipe_options"] = {"ctx_size": 1 << 20}
                if "/health" in self.path:
                    loaded = [entry] if server.loaded else []
                    body = {"status": "ok", "all_models_loaded": loaded}
                elif "/models" in self.path:
                    body = {"data": [{**entry, "downloaded": True}]}
                else:
                    body = {}
                self._send(200, json.dumps(body).encode())

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if "/load" in self.path:
                    server.loads += 1
                    server.loading.set()
                    if not server.comes_back:
                        server.release.wait(30)
                        return
                    server.loaded = True
                    self._send(200, b'{"status": "success"}')
                    return
                server.asked += 1
                step = server.script.pop(0)
                if step in ("drop", "watchdog"):
                    server.loaded = False
                    if step == "watchdog":
                        self._send(500, WATCHDOG)
                    return
                message = {"role": "assistant", "content": step}
                reply = {"choices": [{"index": 0, "message": message}]}
                self._send(200, json.dumps(reply).encode())

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._httpd.server_port}/api/v1"

    def close(self):
        self.release.set()
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture
def lemonade(monkeypatch):
    servers = []

    def start(*script, **kw):
        server = CrashingLemonade(*script, **kw)
        servers.append(server)
        monkeypatch.setenv("LEMONADE_BASE_URL", server.url)
        monkeypatch.setattr(
            "gaia.llm.lemonade_manager.LemonadeManager.get_base_url",
            lambda *a, **k: server.url,
        )
        return server

    yield start
    for server in servers:
        server.close()


def check(tmp_path, **kw):
    reviewer = AutoReviewer(
        folders=[str(tmp_path)],
        user_messages=["run the tests"],
        ask_model=model_asker(MODEL),
        reload_model=model_reloader(MODEL),
    )
    return reviewer.review("run_shell_command", {"command": "pytest"}, **kw)


def assert_asked_plainly(verdict):
    assert verdict.allow is False
    assert verdict.code == "check_failed"
    assert verdict.reason == auto_mode._CHECK_FAILED
    assert verdict.detail


@pytest.mark.parametrize("crash", ["drop", "watchdog"])
def test_one_crash_loads_the_model_again_and_the_check_goes_on(
    lemonade, tmp_path, crash
):
    server = lemonade(crash, "ALLOW")
    phases = []

    verdict = check(tmp_path, on_check=lambda: phases.append("auto_check"))

    assert verdict.allow is True and verdict.checked is True
    assert (server.asked, server.loads) == (2, 1)
    assert phases == ["auto_check"]


@pytest.mark.parametrize("crash", ["drop", "watchdog"])
def test_a_crash_every_time_asks_the_person_after_one_more_attempt(
    lemonade, tmp_path, crash
):
    server = lemonade(*[crash] * 10)

    assert_asked_plainly(check(tmp_path))
    assert (server.asked, server.loads) == (2, 1)


def test_both_questions_of_a_check_share_one_more_attempt(lemonade, tmp_path):
    server = lemonade("drop", "CHECK", "drop", '{"decision": "allow", "reason": ""}')

    assert_asked_plainly(check(tmp_path))
    assert server.asked == 3


def test_a_crash_after_the_first_question_flagged_the_call_never_runs_it(
    lemonade, tmp_path
):
    lemonade("CHECK", "watchdog", '{"decision": "ask", "reason": "It deletes."}')

    verdict = check(tmp_path)

    assert (verdict.allow, verdict.code) == (False, "flagged")


def test_a_model_that_does_not_come_back_asks_within_the_limit(
    lemonade, tmp_path, monkeypatch
):
    monkeypatch.setattr(auto_mode, "CRASHED_CHECK_SECONDS", 6)
    server = lemonade("drop", "ALLOW", comes_back=False)

    start = time.monotonic()
    assert_asked_plainly(check(tmp_path))

    assert time.monotonic() - start < 25
    assert server.loads == 1
    server.release.set()
    time.sleep(0.5)
    assert server.asked == 1, "the question was sent after the check gave up"


def test_stop_while_the_model_loads_again_ends_the_check_at_once(lemonade, tmp_path):
    server = lemonade("drop", "ALLOW", comes_back=False)
    pressed = []

    def stopped():
        if server.loading.is_set() and not pressed:
            pressed.append(time.monotonic())
        return bool(pressed)

    assert_asked_plainly(check(tmp_path, stopped=stopped))
    assert time.monotonic() - pressed[0] < 2
    assert server.asked == 1


def test_an_answer_after_the_limit_is_never_a_yes(tmp_path, monkeypatch):
    monkeypatch.setattr(auto_mode, "CHECK_TOTAL_SECONDS", 0.3)
    late = threading.Event()

    def slow(_prompt, _max_tokens):
        late.wait(10)
        return "ALLOW"

    reviewer = AutoReviewer(
        folders=[str(tmp_path)], user_messages=["run"], ask_model=slow
    )
    verdict = reviewer.review("run_shell_command", {"command": "pytest"})
    late.set()
    assert_asked_plainly(verdict)


def test_stop_before_the_check_sends_no_question(tmp_path):
    asked = []

    def ask(_prompt, _max_tokens):
        asked.append(True)
        return "ALLOW"

    reviewer = AutoReviewer(
        folders=[str(tmp_path)],
        user_messages=["run"],
        ask_model=ask,
    )

    verdict = reviewer.review(
        "run_shell_command", {"command": "pytest"}, stopped=lambda: True
    )

    assert_asked_plainly(verdict)
    assert not asked


@pytest.mark.parametrize("end", ["stop", "deadline"])
@pytest.mark.parametrize(
    "phase, expected",
    [
        ("first", ["ask"]),
        ("second", ["ask", "ask"]),
        ("drop", ["ask"]),
        ("reload", ["ask", "reload"]),
        ("retry", ["ask", "reload", "ask"]),
    ],
)
def test_check_ends_as_the_worker_returns(tmp_path, monkeypatch, end, phase, expected):
    """Completion can wake the waiter before it has polled for Stop or timeout."""
    now = 0.0
    monkeypatch.setattr(auto_mode, "time", SimpleNamespace(monotonic=lambda: now))
    stopped = threading.Event()
    calls = []

    def finish():
        nonlocal now
        if end == "stop":
            stopped.set()
        elif phase in ("reload", "retry"):
            now = auto_mode.CRASHED_CHECK_SECONDS
        else:
            now = auto_mode.CHECK_TOTAL_SECONDS

    def ask(_prompt, _max_tokens):
        calls.append("ask")
        if len(calls) == 1:
            if phase == "second":
                return "CHECK"
            if phase in ("drop", "reload", "retry"):
                if phase == "drop":
                    finish()
                raise auto_mode.ModelStoppedError("connection dropped")
        finish()
        if phase == "second":
            return '{"decision": "allow", "reason": ""}'
        return "ALLOW"

    def reload():
        calls.append("reload")
        if phase == "reload":
            finish()

    reviewer = AutoReviewer(
        folders=[str(tmp_path)],
        user_messages=["run"],
        ask_model=ask,
        reload_model=reload,
    )
    verdict = reviewer.review(
        "run_shell_command", {"command": "pytest"}, stopped=stopped.is_set
    )

    assert_asked_plainly(verdict)
    assert calls == expected


@pytest.mark.parametrize(
    "error", ["HTTP 429 slow down", "HTTP 500 model_load_error", "its reply was empty"]
)
def test_another_failure_is_not_tried_again(tmp_path, error):
    asked = []

    def ask(_prompt, _max_tokens):
        asked.append(1)
        raise auto_mode._asking_failed(LemonadeClientError(error))

    reviewer = AutoReviewer(
        folders=[str(tmp_path)],
        user_messages=["run"],
        ask_model=ask,
        reload_model=lambda: pytest.fail("reloaded for a failure that isn't a stop"),
    )
    assert_asked_plainly(reviewer.review("run_shell_command", {"command": "pytest"}))
    assert len(asked) == 1


def test_what_counts_as_the_model_server_stopping():
    import requests

    assert model_server_stopped(WATCHDOG.decode())
    assert model_server_stopped(LemonadeClientError(WATCHDOG.decode()))
    assert model_server_stopped(LemonadeServerDownError("localhost:13305"))
    assert model_server_stopped(requests.exceptions.ConnectionError("dropped"))
    assert not model_server_stopped(requests.exceptions.ConnectTimeout("slow"))
    assert not model_server_stopped(requests.exceptions.ReadTimeout("slow"))
    assert not model_server_stopped(LemonadeClientError("status 500: out of memory"))
