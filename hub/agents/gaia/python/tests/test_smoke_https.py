# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The frozen Linux binary's smoke test makes a real, verified HTTPS request.

It runs on every distro the binary supports, so a broken OpenSSL, a missing CA
store or a dropped ``_ssl`` fails the release build instead of a user's script.
These tests run the request script offline and pin how failures are told apart.
"""

from __future__ import annotations

import importlib.util
import socket
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"

_spec = importlib.util.spec_from_file_location(
    "gaia_smoke_https", PACKAGING / "smoke_test.py"
)
assert _spec and _spec.loader
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)


def _run_against(port: int) -> subprocess.CompletedProcess:
    body = smoke.HTTPS_SCRIPT.replace(
        f'"{smoke.HTTPS_HOST}",', f'"127.0.0.1", {port},', 1
    )
    assert body != smoke.HTTPS_SCRIPT
    return subprocess.run(
        [sys.executable, "-I", "-c", body],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_an_unreachable_host_is_reported_as_network_not_tls():
    result = _run_against(_closed_port())
    assert result.returncode == smoke.HTTPS_UNREACHABLE, result
    assert "HTTPS_NETWORK_ERROR" in result.stdout


def test_a_server_that_does_not_speak_tls_is_a_tls_failure():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    server.settimeout(30)

    def plaintext_reply():
        conn, _ = server.accept()
        with conn:
            conn.settimeout(10)
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            conn.shutdown(socket.SHUT_WR)
            try:
                while conn.recv(4096):
                    pass
            except OSError:
                pass

    thread = threading.Thread(target=plaintext_reply, daemon=True)
    thread.start()
    try:
        result = _run_against(server.getsockname()[1])
    finally:
        thread.join(timeout=30)
        server.close()
    assert result.returncode == smoke.HTTPS_TLS_FAILED, result
    assert "HTTPS_TLS_ERROR" in result.stdout


def _scripted(monkeypatch, *codes: int) -> list[int]:
    calls: list[int] = []
    queue = list(codes)

    def fake_run_script(binary, workdir, body, *args, env=None):
        assert body == smoke.HTTPS_SCRIPT
        code = queue.pop(0)
        calls.append(code)
        return SimpleNamespace(returncode=code, stdout=f"HTTPS {code}", stderr="")

    monkeypatch.setattr(smoke, "_run_script", fake_run_script)
    return calls


def test_a_network_blip_is_retried_once(monkeypatch):
    calls = _scripted(monkeypatch, smoke.HTTPS_UNREACHABLE, 0)
    assert smoke.check_https(Path("gaia-agent")) is True
    assert calls == [smoke.HTTPS_UNREACHABLE, 0]


def test_a_second_network_failure_fails(monkeypatch, capsys):
    calls = _scripted(monkeypatch, smoke.HTTPS_UNREACHABLE, smoke.HTTPS_UNREACHABLE)
    assert smoke.check_https(Path("gaia-agent")) is False
    assert len(calls) == 2
    assert "network unreachable" in capsys.readouterr().out


def test_a_tls_failure_is_never_retried(monkeypatch, capsys):
    calls = _scripted(monkeypatch, smoke.HTTPS_TLS_FAILED)
    assert smoke.check_https(Path("gaia-agent")) is False
    assert calls == [smoke.HTTPS_TLS_FAILED]
    assert "FAIL" in capsys.readouterr().out


def test_the_linux_smoke_run_includes_the_https_check():
    source = (PACKAGING / "smoke_test.py").read_text(encoding="utf-8")
    linux_block = source[source.index('if sys.platform.startswith("linux"):') :]
    assert 'results["https"] = check_https(binary)' in linux_block
    assert "expected += 2" in linux_block
