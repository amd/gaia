# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The checks CI runs as scripts fail when what they check is wrong.

They used to print FAIL, or return False, and still exit 0 or pass.
"""

import http.server
import importlib.util
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.allow_network  # a stand-in MCP bridge on loopback

TESTS_DIR = Path(__file__).resolve().parents[1]


def _load(relative_path):
    path = TESTS_DIR / relative_path
    spec = importlib.util.spec_from_file_location(f"_probe_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _StubAgent:
    def __init__(self, config=None):
        self.path_validator = SimpleNamespace()


# ── verify_shell_security.py ───────────────────────────────────────────────

_REFUSED = {"status": "error", "executed": False, "error": "refused"}
_RAN = {"status": "success", "executed": True, "stdout": ""}
# Before the bare "cat ", which stands for a file outside the folder.
_CAT_INSIDE = f"cat {os.path.abspath('setup.py')}"
_CORRECT = {
    _CAT_INSIDE: {**_RAN, "stdout": "setup()"},
    "ls; rm": _REFUSED,
    "ls && pwd": {**_RAN, "steps": [{}, {}]},
    "LD_PRELOAD": _REFUSED,
    "TZ=UTC": {**_RAN, "stdout": "+0000\n"},
    "ls | grep": {**_RAN, "stdout": "setup.py\n"},
    "cat ": _REFUSED,
}
_WRONG = {
    _CAT_INSIDE: _REFUSED,
    "ls; rm": _RAN,
    "ls && pwd": _REFUSED,
    "LD_PRELOAD": _RAN,
    "TZ=UTC": {**_RAN, "stdout": "+0200\n"},
    "ls | grep": _REFUSED,
    # The command ran and found no such file: an error, but not a refusal.
    "cat ": {"status": "error", "executed": True, "error": "No such file"},
}


def _run_shell_checks(monkeypatch, results):
    script = _load("verify_shell_security.py")

    def run_shell(command, working_directory=None):
        return next(r for prefix, r in results.items() if command.startswith(prefix))

    monkeypatch.setattr(script, "ChatAgent", _StubAgent)
    monkeypatch.setattr(
        script, "_TOOL_REGISTRY", {"run_shell_command": {"function": run_shell}}
    )
    script.test_shell_injection()
    script.test_argument_path_traversal()


def test_shell_checks_pass_on_correct_results(monkeypatch):
    _run_shell_checks(monkeypatch, _CORRECT)


@pytest.mark.parametrize("case", _WRONG)
def test_each_shell_check_fails_on_a_wrong_result(monkeypatch, case):
    with pytest.raises(AssertionError):
        _run_shell_checks(monkeypatch, {**_CORRECT, case: _WRONG[case]})


# ── verify_path_validator.py ───────────────────────────────────────────────


def test_path_check_fails_when_rag_opens_a_disallowed_file(monkeypatch):
    script = _load("verify_path_validator.py")

    class OpensAnything:
        def __init__(self, config=None):
            self.path_validator = SimpleNamespace()

        def _safe_open(self, path):
            return None

    monkeypatch.setattr(script, "RAGSDK", OpensAnything)
    with pytest.raises(AssertionError):
        script.test_rag_sdk()


def test_path_check_fails_when_an_allowed_folder_is_denied(monkeypatch):
    script = _load("verify_path_validator.py")
    denied = {"status": "error", "error": "Access denied: not in allowed paths"}
    monkeypatch.setattr(script, "ChatAgent", _StubAgent)
    monkeypatch.setattr(
        script,
        "_TOOL_REGISTRY",
        {"add_watch_directory": {"function": lambda path: denied}},
    )
    with pytest.raises(AssertionError):
        script.test_chat_agent()


# ── the MCP bridge scripts ─────────────────────────────────────────────────

_BRIDGE_OK = {
    "/health": {"status": "healthy"},
    "/tools": {"tools": [{"name": "gaia.query"}]},
    "/llm": {"result": "4"},
    "/": {"result": {"tools": [{"name": "gaia.query"}]}},
}


@pytest.fixture
def bridge(monkeypatch):
    """A stand-in bridge; its ``answers`` can be changed by a test."""
    answers = dict(_BRIDGE_OK)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            body = json.dumps(answers[self.path or "/"]).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = f"http://127.0.0.1:{server.server_port}"

    def load(name):
        script = _load(f"mcp/{name}")
        opener = script.urllib.request.urlopen

        def urlopen(request, *args, **kwargs):
            if isinstance(request, str):
                request = script.urllib.request.Request(request)
            request.full_url = request.full_url.replace("http://localhost:8765", real)
            return opener(request, *args, **kwargs)

        monkeypatch.setattr(script.urllib.request, "urlopen", urlopen)
        return script

    yield SimpleNamespace(answers=answers, load=load)
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("name", ["test_mcp_simple.py", "test_mcp_integration.py"])
def test_mcp_checks_pass_on_a_healthy_bridge(bridge, name):
    bridge.load(name).test_mcp_bridge()


@pytest.mark.parametrize(
    "name,path,answer",
    [
        ("test_mcp_simple.py", "/health", {"status": "down"}),
        ("test_mcp_simple.py", "/tools", {"tools": []}),
        ("test_mcp_simple.py", "/llm", {"error": "no model"}),
        ("test_mcp_integration.py", "/health", {"status": "down"}),
        ("test_mcp_integration.py", "/", {"error": {"message": "bad request"}}),
    ],
)
def test_mcp_checks_fail_on_a_wrong_answer(bridge, name, path, answer):
    bridge.answers[path] = answer
    with pytest.raises(AssertionError):
        bridge.load(name).test_mcp_bridge()


def test_mcp_integration_script_reports_an_error_response(bridge):
    bridge.answers["/"] = {"error": {"message": "bad request"}}
    assert bridge.load("test_mcp_integration.py").main() is False


# ── test_rag_integration.py ────────────────────────────────────────────────


@pytest.mark.parametrize("check", ["test_document_processing", "test_query_with_files"])
def test_rag_checks_fail_when_indexing_fails(monkeypatch, check):
    import gaia.rag.sdk as sdk

    class CannotIndex:
        def __init__(self, config=None):
            pass

        def index_document(self, path):
            return {"success": False, "error": "embedder unavailable"}

    monkeypatch.setattr(sdk, "RAGSDK", CannotIndex)
    with pytest.raises(AssertionError, match="embedder unavailable"):
        getattr(_load("test_rag_integration.py"), check)()


def test_rag_script_reports_a_failed_check(monkeypatch):
    script = _load("test_rag_integration.py")

    def fails():
        raise AssertionError("wrong")

    monkeypatch.setattr(script, "ensure_models_downloaded", lambda: True)
    for name in (
        "test_document_processing",
        "test_chat_integration",
        "test_query_with_files",
        "test_cli_commands",
    ):
        monkeypatch.setattr(script, name, lambda: None)
    monkeypatch.setattr(script, "test_basic_functionality", lambda: None)
    assert script.main() is True
    monkeypatch.setattr(script, "test_basic_functionality", fails)
    assert script.main() is False
