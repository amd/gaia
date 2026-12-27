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

from gaia.ui import auto_mode
from gaia.ui.auto_mode import AutoReviewer, model_asker

pytestmark = pytest.mark.allow_network

MODEL = "Fake-Model-GGUF"
#: Only an explicit, retryable watchdog reset permits a reload.
WATCHDOG = json.dumps(
    {
        "error": {
            "details": {"code": "backend_watchdog_reset", "retryable": True},
            "message": "llama-server backend connection failed during request",
            "type": "backend_error",
        }
    }
).encode()


class CrashingLemonade:
    """A local model with a scripted restart, unload, watchdog reset or answer."""

    def __init__(self, *script, comes_back=True):
        self.script = list(script)
        self.comes_back = comes_back
        self.loaded = True
        self.pid = 100
        self.on_event = lambda _step: None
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
                entry["pid"] = server.pid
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
                    server.on_event("reload")
                    if not server.comes_back:
                        server.release.wait(30)
                        return
                    server.loaded = True
                    self._send(200, b'{"status": "success"}')
                    return
                server.asked += 1
                step = server.script.pop(0)
                server.on_event(step)
                if step == "restart":
                    server.pid += 1
                    return
                if step in ("drop", "unloaded", "watchdog", "unconfirmed"):
                    server.loaded = step == "drop"
                    if step == "watchdog":
                        self._send(500, WATCHDOG)
                    elif step == "unconfirmed":
                        self._send(500, b'{"error":{"code":"backend_watchdog_reset"}}')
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
    )
    return reviewer.review("run_shell_command", {"command": "pytest"}, **kw)


def assert_asked_plainly(verdict):
    assert verdict.allow is False
    assert verdict.code == "check_failed"
    assert verdict.reason == auto_mode._CHECK_FAILED
    assert verdict.detail


@pytest.mark.parametrize("crash, loads", [("restart", 0), ("watchdog", 1)])
def test_one_confirmed_crash_retries_the_check(lemonade, tmp_path, crash, loads):
    server = lemonade(crash, "ALLOW")
    phases = []

    verdict = check(tmp_path, on_check=lambda: phases.append("auto_check"))

    assert verdict.allow is True and verdict.checked is True
    assert (server.asked, server.loads) == (2, loads)
    assert phases == ["auto_check"]


@pytest.mark.parametrize("crash, loads", [("restart", 0), ("watchdog", 1)])
def test_a_crash_every_time_asks_the_person_after_one_more_attempt(
    lemonade, tmp_path, crash, loads
):
    server = lemonade(*[crash] * 10)

    assert_asked_plainly(check(tmp_path))
    assert (server.asked, server.loads) == (2, loads)


def test_both_questions_of_a_check_share_one_more_attempt(lemonade, tmp_path):
    server = lemonade(
        "restart", "CHECK", "watchdog", '{"decision": "allow", "reason": ""}'
    )

    assert_asked_plainly(check(tmp_path))
    assert (server.asked, server.loads) == (3, 0)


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
    server = lemonade("watchdog", "ALLOW", comes_back=False)

    start = time.monotonic()
    assert_asked_plainly(check(tmp_path))

    assert time.monotonic() - start < 25
    assert server.loads == 1
    server.release.set()
    time.sleep(0.5)
    assert server.asked == 1, "the question was sent after the check gave up"


def test_stop_while_the_model_loads_again_ends_the_check_at_once(lemonade, tmp_path):
    server = lemonade("watchdog", "ALLOW", comes_back=False)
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


@pytest.mark.parametrize(
    "steps, elapsed, allowed",
    [
        (["ALLOW"], [61], False),
        (["CHECK", "second"], [6, 67], False),
        (["restart", "ALLOW"], [10, 62], False),
        (["CHECK", "restart", "second"], [45, 55, 90], False),
        (["CHECK", "second"], [59, 118], True),
    ],
)
def test_each_pass_includes_its_retry_and_both_share_the_crash_limit(
    lemonade, tmp_path, monkeypatch, steps, elapsed, allowed
):
    now = 0
    monkeypatch.setattr(auto_mode, "time", SimpleNamespace(monotonic=lambda: now))
    second = '{"decision": "allow", "reason": ""}'
    server = lemonade(*(second if step == "second" else step for step in steps))

    def at_reply(_step):
        nonlocal now
        now = elapsed[server.asked - 1]

    server.on_event = at_reply
    verdict = check(tmp_path)
    assert server.asked == len(steps)
    if allowed:
        assert verdict.allow
    else:
        assert_asked_plainly(verdict)


def test_stop_from_the_parent_turn_wins_over_an_approval(lemonade, tmp_path):
    from gaia.llm.retry import model_retry_notices

    stopped = threading.Event()
    server = lemonade("ALLOW")
    server.on_event = lambda _step: stopped.set()
    with model_retry_notices([].append, stopped.is_set):
        assert_asked_plainly(check(tmp_path))
    assert server.asked == 1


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
    "phase, script, expected",
    [
        ("ALLOW", ["ALLOW"], (1, 0)),
        ("second", ["CHECK", "second"], (2, 0)),
        ("watchdog", ["watchdog", "ALLOW"], (1, 0)),
        ("reload", ["watchdog", "ALLOW"], (1, 1)),
        ("ALLOW", ["watchdog", "ALLOW"], (2, 1)),
    ],
)
def test_check_ends_as_the_worker_returns(
    lemonade, tmp_path, monkeypatch, end, phase, script, expected
):
    """The worker may finish before the waiter next polls for Stop or timeout."""
    now = 0.0
    monkeypatch.setattr(auto_mode, "time", SimpleNamespace(monotonic=lambda: now))
    stopped = threading.Event()
    second = '{"decision": "allow", "reason": ""}'
    server = lemonade(*(second if step == "second" else step for step in script))

    def finish(step):
        nonlocal now
        if step != (second if phase == "second" else phase):
            return
        if end == "stop":
            stopped.set()
        elif expected[1]:
            now = auto_mode.CRASHED_CHECK_SECONDS
        else:
            now = auto_mode.CHECK_TOTAL_SECONDS

    server.on_event = finish
    assert_asked_plainly(check(tmp_path, stopped=stopped.is_set))
    assert (server.asked, server.loads) == expected


@pytest.mark.parametrize("failure", ["drop", "unloaded", "unconfirmed"])
def test_a_lost_connection_is_not_permission_to_reload(lemonade, tmp_path, failure):
    server = lemonade(failure, "ALLOW")
    assert_asked_plainly(check(tmp_path))
    assert (server.asked, server.loads) == (1, 0)


@pytest.mark.parametrize(
    "error", ["HTTP 429 slow down", "HTTP 500 model_load_error", "its reply was empty"]
)
def test_another_failure_is_not_tried_again(tmp_path, error):
    asked = []

    def ask(_prompt, _max_tokens):
        asked.append(1)
        raise auto_mode.AutoCheckError(error)

    reviewer = AutoReviewer(
        folders=[str(tmp_path)], user_messages=["run"], ask_model=ask
    )
    assert_asked_plainly(reviewer.review("run_shell_command", {"command": "pytest"}))
    assert len(asked) == 1
