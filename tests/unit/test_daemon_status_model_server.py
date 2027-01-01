# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia daemon status` says whether the model server answers."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from gaia import cli
from gaia.daemon import client as daemon_client
from gaia.daemon.instance import DaemonInstance


@pytest.fixture(autouse=True)
def _running_daemon(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / ".gaia"))
    monkeypatch.delenv("GAIA_LEMONADE_EMBEDDED", raising=False)
    inst = DaemonInstance(pid=4242, port=1, token="t")
    monkeypatch.setattr(
        daemon_client,
        "status_report",
        lambda on_slow=None: {
            "state": "running",
            "instance": inst,
            "status": {"uptime_seconds": 5, "api_version": "1.1"},
        },
    )
    monkeypatch.setattr(
        cli, "_fetch_daemon_agents", lambda _inst: [{"agent_id": "gaia"}]
    )


@pytest.fixture
def lemonade():
    """A loopback server answering only Lemonade's health route."""

    class _Health(BaseHTTPRequestHandler):
        def do_GET(self):
            ok = self.path == "/api/v1/health"
            self.send_response(200 if ok else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status": "ok"}' if ok else b"{}")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), _Health)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.mark.allow_network
def test_a_running_model_server_is_reported_with_its_address(
    lemonade, monkeypatch, capsys
):
    port = lemonade.server_address[1]
    monkeypatch.setenv("LEMONADE_BASE_URL", f"http://127.0.0.1:{port}")

    cli._handle_daemon_status()

    out = capsys.readouterr().out
    assert f"Model server: running at http://127.0.0.1:{port}/api/v1" in out
    assert "gaia: stopped" in out


@pytest.mark.allow_network
def test_a_chosen_server_that_is_down_is_named(lemonade, monkeypatch, capsys):
    port = lemonade.server_address[1]
    lemonade.shutdown()
    lemonade.server_close()
    monkeypatch.setenv("LEMONADE_BASE_URL", f"http://user:pw@127.0.0.1:{port}")

    cli._handle_daemon_status()

    out = capsys.readouterr().out
    assert "Model server: not answering at http://***@127.0.0.1" in out
    assert "pw@" not in out
    assert "gaia daemon logs" not in out
    assert "gaia: stopped" in out


def test_gaias_own_stopped_server_gets_its_start_command(monkeypatch, capsys):
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.gaia_runs_lemonade", lambda base_url=None: True
    )

    cli._handle_daemon_status()

    out = capsys.readouterr().out
    assert "Model server: not answering\n" in out
    assert "gaia lemonade embedded start" in out
    assert "Where to look: `gaia daemon logs --lines 100`." in out


@pytest.mark.parametrize(
    "address",
    [
        "http://localhost:abc",
        "http://user:hunter2@localhost:99999",
        # An unescaped "/" makes the parser read the password as the port.
        "http://user:hunter2/x@localhost:13305",
    ],
)
def test_a_malformed_address_does_not_hide_the_agents(address, monkeypatch, capsys):
    monkeypatch.setenv("LEMONADE_BASE_URL", address)

    cli._handle_daemon_status()

    captured = capsys.readouterr()
    assert "Model server: unknown (the Lemonade address isn't valid." in captured.out
    assert "LEMONADE_BASE_URL" in captured.out
    assert "gaia lemonade status" in captured.out
    assert "gaia: stopped" in captured.out
    assert "hunter2" not in captured.out + captured.err


def test_an_unreadable_choice_does_not_hide_the_daemon(monkeypatch, capsys):
    from gaia.llm.lemonade_choice import LemonadeChoiceError

    def _bad_choice(base_url=None):
        raise LemonadeChoiceError("lemonade_base_url is not a URL")

    monkeypatch.setattr(cli, "_lemonade_answers", _bad_choice)

    cli._handle_daemon_status()

    out = capsys.readouterr().out
    assert "GAIA daemon: running" in out
    assert "Model server: unknown (lemonade_base_url is not a URL)" in out
    assert "gaia: stopped" in out
