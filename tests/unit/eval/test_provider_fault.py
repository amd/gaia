# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Provider fault injection for flagship eval scenarios.

A scenario-local fault proxy sits where LEMONADE_BASE_URL points while a
``gaia_resilience`` scenario runs. It forwards to the real Lemonade until the
runner arms it, then answers chat completions with a scripted status or a
bounded stall. These tests pin the proxy, the runner wiring that arms it, the
scenario validation, and the persisted last run status check that reads
``sessions.last_run_status`` back through the Agent UI session endpoint.
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
import yaml

from gaia.eval import model_log
from gaia.eval import runner as runner_mod
from gaia.eval.provider_fault import (
    PROVIDER_FAULT_URL_ENV,
    ProviderFaultProxy,
    user_key,
    validate_provider_fault,
)
from gaia.eval.runner import (
    _apply_provider_fault,
    _clear_provider_fault,
    _read_session_run_status,
    _stamp_last_run_status,
    find_scenarios,
    validate_scenario,
)

pytestmark = pytest.mark.allow_network

REPO_ROOT = Path(__file__).resolve().parents[3]
RESILIENCE_DIR = REPO_ROOT / "eval" / "scenarios" / "gaia_resilience"

NEW_SCENARIOS = {
    "res_provider_401_after_save": {"kind": "status", "status": 401},
    "res_provider_403_after_save": {"kind": "status", "status": 403},
    "res_provider_404_after_save": {"kind": "status", "status": 404},
    "res_provider_stall_after_save": {"kind": "stall", "stall_seconds": 150},
}


def _sse(chunks):
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
    return (body + "data: [DONE]\n\n").encode()


def _chunk(text=None, finish=None):
    delta = {"content": text} if text else {"role": "assistant"}
    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "Fake-Model-GGUF",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


class _FakeUpstream:
    """A minimal Lemonade stand-in: canned completions, streaming or not."""

    def __init__(self):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_HEAD(self):
                outer.requests.append(("HEAD", self.path, b""))
                body = json.dumps({"data": [{"id": "Fake-Model-GGUF"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True

            def do_GET(self):
                outer.requests.append(("GET", self.path, b""))
                if self.path.endswith("/health") and hasattr(outer, "health"):
                    body = json.dumps(outer.health).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path.endswith("/no-content"):
                    self.send_response(204)
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    return
                if self.path.endswith("/models"):
                    body = json.dumps({"data": [{"id": "Fake-Model-GGUF"}]}).encode()
                else:
                    body = json.dumps({"status": "ok"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                outer.requests.append(("POST", self.path, raw))
                if hasattr(outer, "before_headers") and outer.before_headers() is False:
                    self.close_connection = True
                    return
                try:
                    payload = json.loads(raw or b"{}")
                except json.JSONDecodeError:
                    payload = {}
                if payload.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if getattr(outer, "coalesce", False):
                        self.wfile.write(
                            _sse([_chunk(), _chunk("done", finish="stop")])
                        )
                        return
                    for chunk in (_chunk(), _chunk("Hel"), _chunk("lo", finish="stop")):
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                        self.wfile.flush()
                        time.sleep(0.05)
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                    self.close_connection = True
                    return
                body = json.dumps(
                    {
                        "id": "chatcmpl-fake",
                        "object": "chat.completion",
                        "created": 0,
                        "model": "Fake-Model-GGUF",
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": "Hello",
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 5,
                            "completion_tokens": 1,
                            "total_tokens": 6,
                        },
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def upstream():
    with _FakeUpstream() as fake:
        yield fake


@pytest.fixture
def proxy(upstream):
    with ProviderFaultProxy(upstream.url) as fault:
        yield fault


def _chat(proxy_url, stream=False, messages=None):
    return requests.post(
        f"{proxy_url}/api/v1/chat/completions",
        json={
            "model": "Fake-Model-GGUF",
            "messages": messages or [{"role": "user", "content": "hi"}],
            "stream": stream,
        },
        timeout=10,
    )


# --- the proxy forwards until armed -----------------------------------------


def test_forwards_chat_and_models_when_not_armed(proxy):
    assert _chat(proxy.url).status_code == 200
    models = requests.get(f"{proxy.url}/api/v1/models", timeout=10)
    assert models.status_code == 200
    assert models.json()["data"][0]["id"] == "Fake-Model-GGUF"


@pytest.mark.parametrize("status", [401, 403, 404])
def test_status_fault_after_forwarded_requests(proxy, status):
    proxy.arm({"status": status, "after_requests": 1})
    assert _chat(proxy.url).status_code == 200
    faulted = _chat(proxy.url)
    assert faulted.status_code == status
    assert faulted.json()["error"]["code"] in (status, "model_not_found")
    assert _chat(proxy.url).status_code == status


def test_arm_with_zero_after_requests_faults_the_first_request(proxy):
    proxy.arm({"status": 401, "after_requests": 0})
    assert _chat(proxy.url).status_code == 401


def _save_result(name="file_write", **changes):
    data = {"path": r"C:\work\one.txt", "bytes_written": 23, "success": True}
    data.update(changes)
    return {
        "role": "tool",
        "name": name,
        "tool_call_id": "call_1",
        "content": json.dumps(data),
    }


@pytest.mark.parametrize("status", [401, 403, 404])
def test_fault_waits_for_the_requested_save(proxy, status):
    proxy.arm({"status": status, "after_save": "one.txt"})
    user = {"role": "user", "content": "Save one.txt and then two.txt"}
    # Planning, earlier turns and unsuccessful attempts must all get through.
    for messages in (
        [user],
        [user, {"role": "tool", "name": "plan", "content": "one.txt"}],
        [_save_result(), user],
        [user, _save_result(path="/work/someone.txt")],
        [user, _save_result(success=False)],
        [user, _save_result(success="true")],
        [user, _save_result(name="file_read")],
        [user, {**_save_result(), "role": "user"}],
        [user, {**_save_result(), "content": "saved one.txt"}],
        [user, {**_save_result(), "content": "null"}],
    ):
        assert _chat(proxy.url, messages=messages).status_code == 200
    assert proxy.state()["triggered"] is False
    for path in (r"C:\work\one.txt", "/work/one.txt"):
        saved = [user, _save_result(path=path)]
        assert _chat(proxy.url, messages=saved).status_code == status
    assert proxy.state()["triggered"] is True
    # A later title request without the write is unrelated to the outage.
    assert _chat(proxy.url).status_code == 200
    proxy.arm({"status": status, "after_save": "one.txt"})
    assert proxy.state()["triggered"] is False


@pytest.mark.parametrize("reverse", [False, True])
def test_two_files_already_saved_missed_the_outage(proxy, monkeypatch, reverse):
    monkeypatch.setenv(PROVIDER_FAULT_URL_ENV, proxy.url)
    scenario = _scenario_data(provider_fault={"status": 401, "after_save": "one.txt"})
    assert _apply_provider_fault(scenario) is None
    writes = [_save_result(), _save_result(path="two.txt")]
    writes[1]["tool_call_id"] = "call_2"
    if reverse:
        writes.reverse()
    assert _chat(proxy.url, messages=writes).status_code == 200
    result = {"status": "PASS"}
    runner_mod._stamp_provider_fault(result, scenario)
    assert result["status"] == "FAIL"
    assert result["provider_fault_triggered"] is False
    assert "one.txt" in result["error"]


def test_gaiacpp_retry_keeps_the_same_outage(proxy):
    proxy.arm({"status": 401, "after_save": "one.txt"})
    result = _save_result()
    assert _chat(proxy.url, messages=[result]).status_code == 401
    result["content"] += "\n\u200b"  # gaiacpp's lengthened retry
    assert _chat(proxy.url, messages=[result]).status_code == 401
    result["content"] += "more text"
    assert _chat(proxy.url, messages=[result]).status_code == 200


def test_stall_waits_for_the_saved_file(proxy):
    proxy.arm({"stall": True, "after_save": "one.txt", "stall_seconds": _STALL})
    assert _chat(proxy.url, stream=True).status_code == 200
    assert proxy.state()["stall_faults"] == 0
    with pytest.raises(requests.RequestException):
        _chat(proxy.url, messages=[_save_result()])
    assert proxy.state()["triggered"] is True
    assert proxy.state()["stall_faults"] == 1


def test_already_failed_upstream_does_not_count_as_a_stall(proxy, upstream):
    upstream.before_headers = lambda: False
    proxy.arm({"stall": True, "after_save": "one.txt", "stall_seconds": _STALL})
    response = _chat(proxy.url, stream=True, messages=[_save_result()])
    assert response.status_code == 502
    assert proxy.state()["triggered"] is False


def test_save_trigger_handles_the_ui_write_result(proxy):
    proxy.arm({"status": 403, "after_save": "one.txt"})
    result = {
        "role": "tool",
        "name": "write_file",
        "content": json.dumps({"status": "success", "file_path": "one.txt"}),
    }
    assert _chat(proxy.url, messages=[result]).status_code == 403


def test_unexercised_fault_cannot_pass(proxy, monkeypatch):
    monkeypatch.setenv(PROVIDER_FAULT_URL_ENV, proxy.url)
    scenario = _scenario_data(provider_fault={"status": 401, "after_save": "one.txt"})
    assert _apply_provider_fault(scenario) is None
    assert _chat(proxy.url).status_code == 200
    result = {"status": "PASS"}
    runner_mod._stamp_provider_fault(result, scenario)
    assert result["status"] == "FAIL"
    assert result["provider_fault_triggered"] is False
    assert "one.txt" in result["error"]
    result = {"status": "FAIL", "error": "earlier failure"}
    runner_mod._stamp_provider_fault(result, scenario)
    assert result["status"] == "FAIL"
    assert "earlier failure" in result["error"]
    assert _chat(proxy.url, messages=[_save_result()]).status_code == 401
    result = {"status": "PASS"}
    runner_mod._stamp_provider_fault(result, scenario)
    assert result == {"status": "PASS", "provider_fault_triggered": True}
    assert _clear_provider_fault(scenario) is None
    result = {"status": "PASS"}
    runner_mod._stamp_provider_fault(result, scenario)
    assert result["status"] == "INFRA_ERROR"


def test_disarm_forwards_again(proxy):
    proxy.arm({"status": 403, "after_requests": 0})
    assert _chat(proxy.url).status_code == 403
    proxy.disarm()
    assert _chat(proxy.url).status_code == 200


def test_only_chat_completions_are_faulted(proxy):
    proxy.arm({"status": 401, "after_requests": 0})
    models = requests.get(f"{proxy.url}/api/v1/models", timeout=10)
    assert models.status_code == 200


def test_streaming_completion_forwards_when_not_faulted(proxy):
    proxy.arm({"status": 401, "after_requests": 1})
    first = _chat(proxy.url, stream=True)
    assert first.status_code == 200
    assert "Hel" in first.text and "[DONE]" in first.text


def test_head_and_no_content_responses_carry_no_chunked_body(proxy):
    import http.client

    host, port = proxy.url.removeprefix("http://").rsplit(":", 1)
    conn = http.client.HTTPConnection(host, int(port), timeout=10)
    try:
        conn.request("HEAD", "/api/v1/models")
        head = conn.getresponse()
        assert head.status == 200
        assert head.read() == b""
        assert head.getheader("Transfer-Encoding") is None

        conn.request("GET", "/api/v1/no-content")
        empty = conn.getresponse()
        assert empty.status == 204
        assert empty.read() == b""

        # The same connection still parses: no stray chunked terminator was
        # left in the stream by either bodiless response.
        conn.request("GET", "/api/v1/models")
        models = conn.getresponse()
        assert models.status == 200
        assert b"Fake-Model-GGUF" in models.read()
    finally:
        conn.close()


# --- stall --------------------------------------------------------------------


_STALL = 0.3
# Windows' monotonic clock moves in ~16 ms steps, so a full stall can read short.
_CLOCK_TICK = 0.02


@pytest.mark.parametrize("coalesce", [False, True])
def test_stall_forwards_first_chunk_then_drops_bounded(proxy, upstream, coalesce):
    upstream.coalesce = coalesce
    proxy.arm({"stall": True, "after_requests": 0, "stall_seconds": _STALL})
    started = time.monotonic()
    received = b""
    try:
        with requests.post(
            f"{proxy.url}/api/v1/chat/completions",
            json={
                "model": "Fake-Model-GGUF",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
            },
            timeout=10,
            stream=True,
        ) as response:
            for chunk in response.iter_content(chunk_size=64):
                received += chunk
    except requests.RequestException:
        pass  # the proxy drops the connection mid-stream
    elapsed = time.monotonic() - started
    assert b"chatcmpl-fake" in received  # the first chunk reached the client
    assert b"[DONE]" not in received  # then the proxy went silent and dropped
    assert _STALL - _CLOCK_TICK <= elapsed < 10


def test_stall_non_streaming_drops_bounded(proxy):
    proxy.arm({"stall": True, "after_requests": 0, "stall_seconds": _STALL})
    started = time.monotonic()
    with pytest.raises(requests.RequestException):
        _chat(proxy.url)
    elapsed = time.monotonic() - started
    assert _STALL - _CLOCK_TICK <= elapsed < 10


def test_https_upstream_is_refused():
    with pytest.raises(ValueError, match="http"):
        ProviderFaultProxy("https://127.0.0.1:13305")


# --- control endpoints ----------------------------------------------------------


def test_control_endpoints_arm_disarm_and_report(proxy):
    base = proxy.url
    state = requests.get(f"{base}/__provider_fault__/state", timeout=10)
    assert state.status_code == 200
    assert state.json()["armed"] is False

    armed = requests.post(
        f"{base}/__provider_fault__/arm",
        json={"status": 401, "after_requests": 1},
        timeout=10,
    )
    assert armed.status_code == 200
    assert armed.json()["armed"] is True
    assert armed.json()["spec"]["status"] == 401
    assert _chat(base).status_code == 200
    assert _chat(base).status_code == 401

    cleared = requests.post(f"{base}/__provider_fault__/disarm", timeout=10)
    assert cleared.status_code == 200
    assert cleared.json()["armed"] is False


def test_control_arm_rejects_a_bad_spec(proxy):
    bad = requests.post(
        f"{proxy.url}/__provider_fault__/arm",
        json={"status": 500},
        timeout=10,
    )
    assert bad.status_code == 400
    assert "status" in bad.json()["error"]


# --- scenario validation --------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        {"status": 401, "after_requests": 1},
        {"status": 403},
        {"status": 404, "after_requests": 0},
        {"stall": True, "stall_seconds": 150},
        {"stall": True},
        None,
    ],
)
def test_validate_provider_fault_accepts_good_specs(value):
    assert validate_provider_fault(value) is None


@pytest.mark.parametrize(
    "value",
    [
        {"status": 500},
        {"status": "401"},
        {"status": True},
        {"status": 401, "stall": True},
        {"stall": True, "stall_seconds": 5},
        {"stall": True, "stall_seconds": 5000},
        {"status": 401, "after_requests": -1},
        {"status": 401, "after_requests": 1.5},
        {"status": 401, "after_requests": 0, "after_save": "one.txt"},
        {"status": 401, "after_save": 1},
        {"status": 401, "after_save": " "},
        {"status": 401, "after_save": "../one.txt"},
        {"stall": True, "after_save": r"work\one.txt"},
        {"status": 401, "surprise": 1},
        {"after_requests": 1},
        "401",
    ],
)
def test_validate_provider_fault_rejects_bad_specs(value):
    error = validate_provider_fault(value)
    assert error is not None
    assert "provider_fault" in error


def _scenario_data(**setup_extra):
    setup = {"index_documents": []}
    setup.update(setup_extra)
    return {
        "id": "faulty",
        "category": "gaia_resilience",
        "persona": "casual_user",
        "setup": setup,
        "turns": [
            {
                "turn": 1,
                "objective": "fault the provider",
                "success_criteria": "the turn fails",
            }
        ],
    }


def test_validate_scenario_rejects_a_bad_provider_fault(tmp_path):
    data = _scenario_data(provider_fault={"status": 500})
    with pytest.raises(ValueError, match="provider_fault"):
        validate_scenario(tmp_path / "faulty.yaml", data)


def test_validate_scenario_rejects_a_bad_expected_run_status(tmp_path):
    data = _scenario_data(expect_last_run_status="exploded")
    with pytest.raises(ValueError, match="expect_last_run_status"):
        validate_scenario(tmp_path / "faulty.yaml", data)


def test_validate_scenario_accepts_fault_and_expected_status(tmp_path):
    data = _scenario_data(
        provider_fault={"status": 401, "after_requests": 1},
        expect_last_run_status="failed",
    )
    validate_scenario(tmp_path / "faulty.yaml", data)


# --- the shipped scenarios -------------------------------------------------------


def test_the_four_provider_fault_scenarios_load_and_validate():
    found = {
        path.name: data for path, data in find_scenarios(category="gaia_resilience")
    }
    for scenario_id, expected in NEW_SCENARIOS.items():
        path = RESILIENCE_DIR / f"{scenario_id}.yaml"
        assert path.name in found, scenario_id
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        validate_scenario(path, data)
        fault = data["setup"]["provider_fault"]
        assert fault["after_save"] == "one.txt"
        assert "after_requests" not in fault
        assert data["setup"]["approve_prompts"] == ["write_file"]
        assert "Check the result of the first save" in data["turns"][0]["user_message"]
        if expected["kind"] == "status":
            assert fault["status"] == expected["status"]
        else:
            assert fault["stall"] is True
            assert fault["stall_seconds"] == expected["stall_seconds"]
        assert data["setup"]["expect_last_run_status"] == "failed"
        assert data["category"] == "gaia_resilience"


# --- runner arming -----------------------------------------------------------------


def test_apply_and_clear_arm_the_proxy(proxy, monkeypatch):
    monkeypatch.setenv(PROVIDER_FAULT_URL_ENV, proxy.url)
    scenario = _scenario_data(provider_fault={"status": 401, "after_requests": 1})
    assert _apply_provider_fault(scenario) is None
    assert proxy.state()["armed"] is True
    assert _chat(proxy.url).status_code == 200
    assert _chat(proxy.url).status_code == 401
    assert _clear_provider_fault(scenario) is None
    assert proxy.state()["armed"] is False


def test_apply_without_a_fault_proxy_url_fails_loudly(monkeypatch):
    monkeypatch.delenv(PROVIDER_FAULT_URL_ENV, raising=False)
    scenario = _scenario_data(provider_fault={"status": 401})
    error = _apply_provider_fault(scenario)
    assert error is not None
    assert PROVIDER_FAULT_URL_ENV in error


def test_apply_to_an_unreachable_proxy_names_the_url(monkeypatch):
    monkeypatch.setenv(PROVIDER_FAULT_URL_ENV, "http://127.0.0.1:9")
    scenario = _scenario_data(provider_fault={"status": 403})
    error = _apply_provider_fault(scenario)
    assert error is not None
    assert "127.0.0.1:9" in error


def test_no_provider_fault_is_a_noop(monkeypatch):
    monkeypatch.delenv(PROVIDER_FAULT_URL_ENV, raising=False)
    scenario = _scenario_data()
    assert _apply_provider_fault(scenario) is None
    assert _clear_provider_fault(scenario) is None


# --- persisted last run status stamp -------------------------------------------------


def _passing_result(session_id="sess-1"):
    return {
        "scenario_id": "res_provider_401_after_save",
        "status": "PASS",
        "overall_score": 9.0,
        "turns": [{"turn": 1}],
        "session_id": session_id,
    }


def _stamp(result, scenario_data, observed, backend_url="http://x"):
    def fake_read(_backend_url, _session_id):
        if isinstance(observed, Exception):
            raise observed
        return observed

    _stamp_last_run_status(
        result,
        scenario_data,
        backend_url,
        read_session_run_status=fake_read,
    )
    return result


def _expecting_failed():
    return _scenario_data(expect_last_run_status="failed")


def test_failed_status_matches_and_preserves_the_pass():
    result = _stamp(_passing_result(), _expecting_failed(), observed="failed")
    assert result["status"] == "PASS"
    assert result["last_run_status_expected"] == "failed"
    assert result["last_run_status_observed"] == "failed"
    assert "error" not in result


def test_done_status_fails_the_scenario():
    result = _stamp(_passing_result(), _expecting_failed(), observed="done")
    assert result["status"] == "FAIL"
    assert result["last_run_status_observed"] == "done"
    assert "failed" in result["error"] and "done" in result["error"]


def test_stopped_status_fails_the_scenario():
    result = _stamp(_passing_result(), _expecting_failed(), observed="stopped")
    assert result["status"] == "FAIL"


def test_unreadable_status_discards_the_score():
    result = _stamp(
        _passing_result(),
        _expecting_failed(),
        observed=RuntimeError("connection refused"),
        backend_url="http://127.0.0.1:4200",
    )
    assert result["status"] == "INFRA_ERROR"
    assert "127.0.0.1:4200" in result["error"]


def test_missing_session_id_discards_the_score():
    result = _passing_result()
    del result["session_id"]
    _stamp(result, _expecting_failed(), observed="failed")
    assert result["status"] == "INFRA_ERROR"
    assert "session_id" in result["error"]


def test_no_expectation_checks_nothing():
    calls = []

    def fake_read(_backend_url, _session_id):
        calls.append(True)
        return "done"

    result = _passing_result()
    _stamp_last_run_status(
        result, _scenario_data(), "http://x", read_session_run_status=fake_read
    )
    assert result["status"] == "PASS"
    assert result["last_run_status_expected"] is None
    assert result["last_run_status_observed"] is None
    assert calls == []


@pytest.mark.parametrize(
    "status", ["TIMEOUT", "SETUP_ERROR", "ERRORED", "INFRA_ERROR", "BUDGET_EXCEEDED"]
)
def test_a_scenario_that_never_measured_keeps_its_own_status(status):
    result = {"scenario_id": "s", "status": status, "turns": [], "session_id": "x"}
    _stamp(result, _expecting_failed(), observed="done")
    assert result["status"] == status
    assert "error" not in result


def test_read_back_parses_last_run_status_from_the_session_endpoint(monkeypatch):
    calls = {}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"id": "sess-1", "last_run_status": "failed"}

    def fake_get(url, timeout=None, headers=None, proxies=None):
        calls["url"] = url
        calls["headers"] = headers
        return _Resp()

    monkeypatch.setattr("requests.get", fake_get)
    assert _read_session_run_status("http://x/", "sess-1") == "failed"
    assert calls["url"] == "http://x/api/sessions/sess-1"
    assert calls["headers"]["Authorization"] == "Bearer test-agent-ui-token"


@pytest.mark.parametrize("observed, status", [("done", "FAIL"), ("failed", "PASS")])
def test_a_well_scored_reply_cannot_undo_the_recorded_outcome(
    tmp_path, monkeypatch, observed, status
):
    """The runner's FAIL->PASS correction must not see this check's FAIL."""
    scores = dict.fromkeys(runner_mod._SCORE_WEIGHTS, 9)
    verdict = {
        "scenario_id": "s1",
        "status": "PASS",
        "overall_score": 9.0,
        "session_id": "sess-1",
        "turns": [{"turn": 1, "scores": scores, "overall_score": 9.0, "pass": True}],
    }
    monkeypatch.setattr(runner_mod, "_driver_auth", lambda: ([], {}))
    monkeypatch.setattr(runner_mod, "_stamp_agent_provenance", lambda *a, **k: None)
    monkeypatch.setattr(runner_mod, "_stamp_agent_model", lambda *a, **k: None)
    monkeypatch.setattr(
        runner_mod,
        "_run_driver",
        lambda *a, **k: SimpleNamespace(
            returncode=0, stdout=json.dumps(verdict), stderr=""
        ),
    )
    stamp = runner_mod._stamp_last_run_status
    monkeypatch.setattr(
        runner_mod,
        "_stamp_last_run_status",
        lambda *a: stamp(*a, read_session_run_status=lambda *_: observed),
    )
    result = runner_mod.run_scenario_subprocess(
        tmp_path / "s1.yaml",
        {
            "id": "s1",
            "category": "rag_quality",
            "setup": {"index_documents": [], "expect_last_run_status": "failed"},
            "turns": [{"turn": 1, "objective": "x", "success_criteria": "ok"}],
        },
        tmp_path,
        "http://127.0.0.1:9",
        "m",
        "1.00",
        30,
    )
    assert result["overall_score"] == 9.0
    assert result["status"] == status, result.get("error")


def test_runner_module_has_no_stale_import_damage():
    # The new hook must not disturb the existing stamp entry points.
    assert hasattr(runner_mod, "_stamp_agent_provenance")
    assert hasattr(runner_mod, "_stamp_agent_model")


@pytest.fixture
def recording(upstream, monkeypatch):
    with ProviderFaultProxy(upstream.url, recording_id="synthetic") as proxy:
        monkeypatch.setenv(PROVIDER_FAULT_URL_ENV, proxy.url)
        monkeypatch.setenv("LEMONADE_BASE_URL", proxy.url)
        monkeypatch.setenv("EVAL_LANE", "retrieval")
        yield proxy


def test_model_evidence_is_opt_in(proxy, upstream, monkeypatch):
    _chat(proxy.url)
    assert "requests" not in proxy.state()
    monkeypatch.setenv(PROVIDER_FAULT_URL_ENV, proxy.url)
    monkeypatch.setenv("LEMONADE_BASE_URL", proxy.url)
    monkeypatch.delenv("EVAL_LANE", raising=False)
    assert model_log.begin() is None
    monkeypatch.setenv("EVAL_LANE", "retrieval")
    assert model_log.begin() is None  # Local fault injection without recording.
    monkeypatch.setenv(PROVIDER_FAULT_URL_ENV, "http://example.com")
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://example.com")
    assert model_log.begin() is None
    assert len(upstream.requests) == 1


def test_live_tag_disables_comparison_even_in_scored_lane(recording, upstream):
    cursor = model_log.begin(["live"])
    assert cursor is None
    result = {"status": "PASS", "model_log": {"driver": {"forged": True}}}
    model_log.record_driver(cursor, _scenario_data(), result)
    model_log.finish(cursor, result)
    assert "model_log" not in result
    assert upstream.requests == []


def test_delayed_headers_do_not_move_a_request_to_the_next_scenario(
    recording, upstream
):
    dispatched = threading.Event()
    release = threading.Event()

    def delay():
        dispatched.set()
        release.wait(timeout=10)

    upstream.before_headers = delay
    first = model_log.begin()
    with ThreadPoolExecutor(max_workers=1) as pool:
        request = pool.submit(_chat, recording.url)
        try:
            assert dispatched.wait(timeout=5)
            before = recording.state()
            result = {"turns": [{"user_message": "hi"}]}
            model_log.finish(first, result)
            second = model_log.begin()
        finally:
            release.set()
        assert request.result(timeout=5).status_code == 200
    seen = result["model_log"]["requests"]
    assert len(seen) == 1 and seen[0]["pending"] is True
    assert seen[0]["matching_turns"] == [1]
    assert "status" not in before["requests"][0]
    assert recording.state()["requests"][0]["status"] == 200
    following = {}
    model_log.finish(second, following)
    assert following["model_log"]["requests"] == []


def test_upstream_disconnect_gets_a_request_record(recording, upstream):
    upstream.before_headers = lambda: False
    cursor = model_log.begin()
    assert _chat(recording.url).status_code == 502
    result = {}
    model_log.finish(cursor, result)
    record = result["model_log"]["requests"][0]
    assert record["upstream_error"] is True
    assert "pending" not in record and "status" not in record


def test_saved_trace_matches_only_latest_user_and_current_run(
    recording, upstream, tmp_path, monkeypatch
):
    upstream.health = {"websocket_port": 1234}
    _chat(recording.url)  # a previous scenario
    calls = []

    async def snapshot(url, port, key, *, after):
        calls.append((url, port, key, after))
        rows = [{"seq": 8, "line": "other scenario"}]
        if after:
            rows.append(
                {"seq": 9, "line": "chat/completions: private", "severity": "private"}
            )
        return rows

    monkeypatch.setattr(model_log, "read_log_stream", snapshot)
    monkeypatch.setattr(runner_mod, "_driver_auth", lambda: ([], {}))
    monkeypatch.setattr(runner_mod, "_stamp_agent_provenance", lambda *a, **k: None)
    monkeypatch.setattr(runner_mod, "_stamp_agent_model", lambda *a, **k: None)
    messages = ["old", "repeat", "revenue projections?", "repeat"]
    scores = dict.fromkeys(runner_mod._SCORE_WEIGHTS, 9)
    verdict = {
        "scenario_id": "s1",
        "status": "PASS",
        "overall_score": 9,
        "model_log": {"forged": "private"},
        "turns": [
            {"turn": i, "user_message": msg, "scores": scores, "overall_score": 9}
            for i, msg in enumerate(messages, 1)
        ],
    }

    def run_driver(*args, **kwargs):
        memory = (
            "\n\n[GAIA Memory Context — added by GAIA, not by the user, "
            "whose message ends above]\nprivate\n[End GAIA Memory Context]"
        )
        for content in (
            "repeat",
            [
                {"type": "text", "text": "revenue projections?"},
                {"type": "text", "text": memory},
            ],
            "private wrong turn",
        ):
            raw = json.dumps(
                {
                    "messages": [
                        {"role": "system", "content": "private instructions"},
                        {"role": "user", "content": "old"},
                        {"role": "user", "content": content},
                        {"role": "tool", "content": "private result"},
                    ],
                    "stream": True,
                }
            ).encode()
            response = requests.post(
                recording.url + "/api/v1/chat/completions",
                data=raw,
                headers={"Authorization": "Bearer private"},
                timeout=5,
            )
            assert "[DONE]" in response.text
            assert upstream.requests[-1][2] == raw
        recording.arm({"after_requests": 0, "status": 403})
        assert _chat(recording.url).status_code == 403  # never reached Lemonade
        return SimpleNamespace(returncode=0, stdout=json.dumps(verdict), stderr="")

    monkeypatch.setattr(runner_mod, "_run_driver", run_driver)
    data = dict(_scenario_data(), id="s1", category="rag_quality")
    data["turns"] = [dict(data["turns"][0], turn=i) for i in range(1, 5)]
    result = runner_mod.run_scenario_subprocess(
        tmp_path / "s1.yaml",
        data,
        tmp_path,
        "http://127.0.0.1:9",
        "m",
        "1.00",
        30,
    )
    assert result["status"] == "PASS"
    saved = json.loads((tmp_path / "traces/s1.json").read_text(encoding="utf-8"))
    log = saved["model_log"]
    assert log["driver"] == {
        "scenario_id_matches": True,
        "expected_turns": 4,
        "reported_turns": 4,
    }
    assert [r["matching_turns"] for r in log["requests"]] == [[2, 4], [3], []]
    assert log["requests"][1]["memory_context"] is True
    assert log["requests_dropped"] == log["server_dropped"] == 0
    assert log["server"] == [
        {"seq": 9, "event": "chat/completions", "severity": "other"}
    ]
    assert calls == [(recording.url, 1234, None, seq) for seq in (0, 8)]
    for secret in ("private", "Bearer", "revenue", user_key("repeat")):
        assert secret not in json.dumps(log)
    assert "private" not in json.dumps(recording.state())


@pytest.mark.parametrize("status", ["PASS", "BLOCKED_BY_ARCHITECTURE"])
@pytest.mark.parametrize(
    "numbers, first_mismatch",
    [
        ([1, 2, 3], None),
        ([3, 1, 2], 1),
        ([1, 2], 3),
        ([1, 2, 2], 3),
        ([1, 2, 3, 4], 4),
        ([True, 2, 3], 1),
        ([1, "private number", 3], 2),
    ],
)
def test_trace_checks_driver_turns_before_replacing_its_scenario_id(
    tmp_path, monkeypatch, status, numbers, first_mismatch
):
    url = "http://127.0.0.1:1"
    monkeypatch.setenv(PROVIDER_FAULT_URL_ENV, url)
    monkeypatch.setenv("LEMONADE_BASE_URL", url)
    monkeypatch.setenv("EVAL_LANE", "synthetic")
    state = {"recording_id": "test", "request_seq": 0, "requests": []}
    monkeypatch.setattr(model_log, "_get", lambda _: state)
    monkeypatch.setattr(runner_mod, "_driver_auth", lambda: ([], {}))
    data = dict(_scenario_data(), category="rag_quality")
    data["turns"] = [dict(data["turns"][0], turn=i) for i in (1, 2, 3)]
    scores = dict.fromkeys(runner_mod._SCORE_WEIGHTS, 9)
    verdict = {
        "scenario_id": "private wrong scenario",
        "status": status,
        "overall_score": 9,
        "turns": [
            {"turn": i, "scores": scores, "user_message": "private repeat"}
            for i in numbers
        ],
    }

    def run_driver(*args, **kwargs):
        state["request_seq"] = 1
        state["requests"] = [{"seq": 1, "user_key": user_key("private repeat")}]
        return SimpleNamespace(returncode=0, stdout=json.dumps(verdict), stderr="")

    monkeypatch.setattr(runner_mod, "_run_driver", run_driver)
    result = runner_mod.run_scenario_subprocess(
        tmp_path / "s.yaml", data, tmp_path, url, "m", "1.00", 30
    )
    assert result["scenario_id"] == data["id"]
    assert result["status"] == status and result["overall_score"] == 9
    saved = json.loads((tmp_path / "traces/faulty.json").read_text(encoding="utf-8"))
    log = saved["model_log"]
    expected = {
        "scenario_id_matches": False,
        "expected_turns": 3,
        "reported_turns": len(numbers),
    }
    if first_mismatch is not None:
        expected["first_turn_mismatch"] = first_mismatch
    assert log["driver"] == expected
    assert log["requests"][0]["matching_turns"] == list(range(1, len(numbers) + 1))
    assert "private" not in json.dumps(log)


def test_early_failure_is_a_count_difference_not_a_change_to_the_score():
    data = _scenario_data()
    data["turns"].append(dict(data["turns"][0], turn=2))
    result = {"status": "FAIL", "overall_score": 2, "turns": [{"turn": 1}]}
    cursor = {}
    model_log.record_driver(cursor, data, result)
    assert cursor["driver"]["first_turn_mismatch"] == 2
    assert cursor["driver"]["scenario_id_matches"] is False
    assert result == {"status": "FAIL", "overall_score": 2, "turns": [{"turn": 1}]}


@pytest.mark.parametrize("status", ["TIMEOUT", "INFRA_ERROR", "SETUP_ERROR", "ERRORED"])
def test_a_partial_or_recovered_trace_is_not_a_completed_driver_report(status):
    cursor = {}
    model_log.record_driver(cursor, _scenario_data(), {"status": status, "turns": []})
    assert "driver" not in cursor


@pytest.mark.parametrize("stream", [True, False])
def test_missing_server_evidence_keeps_comparison_and_score(
    recording, upstream, monkeypatch, capsys, stream
):
    async def unavailable(*args, **kwargs):
        raise ValueError("private server error")

    if stream:
        upstream.health = {"websocket_port": 1234}
    monkeypatch.setattr(model_log, "read_log_stream", unavailable)
    cursor = model_log.begin()
    _chat(recording.url)
    result = {"turns": [{"user_message": "hi"}], "status": "FAIL"}
    model_log.finish(cursor, result)
    assert result["status"] == "FAIL"
    assert result["model_log"]["requests"][0]["matching_turns"] == [1]
    assert result["model_log"]["server_error"] == (
        "ValueError" if stream else "no_stream"
    )
    warning = capsys.readouterr().err
    assert "unavailable" in warning
    assert "private" not in warning + json.dumps(result)


def test_overflow_and_proxy_restart_are_visible(monkeypatch):
    cursor = {
        "url": "http://127.0.0.1:1",
        "request_seq": 10,
        "recording_id": "first",
        "port": 1234,
        "after": 10,
    }
    state = {
        "recording_id": "first",
        "request_seq": 13,
        "requests": [{"seq": 13, "user_key": "private", "status": "private"}],
    }
    monkeypatch.setattr(model_log, "_get", lambda url: state)

    async def rotated(*args, **kwargs):
        return [{"seq": i, "line": "private"} for i in range(15, 315)]

    monkeypatch.setattr(model_log, "read_log_stream", rotated)
    result = {}
    model_log.finish(cursor, result)
    log = result["model_log"]
    assert log["requests_dropped"] == 2
    assert log["requests"] == [{"seq": 13, "matching_turns": []}]
    assert len(log["server"]) == 256
    assert log["server_dropped"] == 48
    assert "private" not in json.dumps(log)
    state["recording_id"] = "replacement"
    model_log.finish(cursor, result)
    assert "request_error" in result["model_log"]
    assert "requests" not in result["model_log"]


@pytest.mark.parametrize("workflow", ["eval_flagship", "eval_scenario_lane"])
def test_recording_covers_non_fixture_categories_and_stops_with_lane(workflow):
    source = (REPO_ROOT / ".github/workflows" / f"{workflow}.yml").read_text(
        encoding="utf-8"
    )
    start = source.index("start_eval_proxy.ps1")
    assert source.index("$extraArgs = @('--exclude-tag', 'live')") < start
    assert start < source.index('Start-Isolated @("-m","gaia.ui.server"')
    assert source.index("Stop-Process -Id $providerFault.Id") > source.index(
        "finally {", start
    )
    assert "lemonade-task-*.log" not in source
