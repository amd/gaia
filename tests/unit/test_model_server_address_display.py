# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A model-server address with a ``user:password@`` part is shown without it."""

import http.server
import threading

import pytest

from gaia.credential_shapes import redact_url_userinfo
from gaia.llm import lemonade_choice
from gaia.llm.lemonade_client import LemonadeClient, describe_version_refusal
from gaia.llm.model_server_info import describe_model_server

SIGN_IN = "user:pw-example"
# "user:pw-example" in Base64.
BASIC = "Basic dXNlcjpwdy1leGFtcGxl"
ADDRESS = f"http://{SIGN_IN}@127.0.0.1:13305/api/v1"


@pytest.mark.parametrize(
    "url, shown",
    [
        (ADDRESS, "http://***@127.0.0.1:13305/api/v1"),
        ("https://user@host/v1?q=1", "https://***@host/v1?q=1"),
        ("http://localhost:13305/api/v1", "http://localhost:13305/api/v1"),
        ("http://host/models/name@1.0", "http://host/models/name@1.0"),
        ("http://a:b@c@host:1", "http://***@host:1"),
        ("http://host?who=a@b", "http://host?who=a@b"),
        ("not a url", "not a url"),
        ("", ""),
        (None, None),
    ],
)
def test_redact_url_userinfo(url, shown):
    assert redact_url_userinfo(url) == shown


def test_redact_url_userinfo_stays_linear_on_a_long_address():
    long = "http://" + "!" * 200_000
    assert redact_url_userinfo(long) == long
    assert redact_url_userinfo(long + "@host") == "http://***@host"


@pytest.mark.parametrize(
    "status",
    [
        lemonade_choice.OK,
        lemonade_choice.NEEDS_KEY,
        lemonade_choice.BAD_KEY,
        lemonade_choice.TOO_OLD,
        lemonade_choice.NOT_LEMONADE,
        lemonade_choice.UNREACHABLE,
    ],
)
def test_probe_result_shows_the_address_without_its_sign_in_part(status):
    result = lemonade_choice.ProbeResult(
        url=ADDRESS, status=status, version="1.0.0", minimum="2.0.0", detail="x"
    )
    assert "pw-example" not in result.message()
    assert "pw-example" not in str(result.to_dict())
    assert result.to_dict()["url"] == "http://***@127.0.0.1:13305/api/v1"


def test_messages_name_the_server_without_its_sign_in_part():
    for text in (
        lemonade_choice.external_down_message(ADDRESS),
        describe_version_refusal(None, "2.0.0", ADDRESS),
        describe_version_refusal("1.0.0", "2.0.0", ADDRESS),
    ):
        assert "127.0.0.1:13305" in text
        assert "pw-example" not in text


def test_model_server_panel_shows_the_address_without_its_sign_in_part():
    info = describe_model_server(
        base_url=ADDRESS,
        owner="user",
        health={"status": "ok", "version": "10.0.0", "all_models_loaded": []},
        system_info=None,
        preferred_backend=None,
    )
    assert info["base_url"] == "http://***@127.0.0.1:13305/api/v1"
    assert info["port"] == 13305


@pytest.fixture
def recording_server():
    """A local HTTP server that answers /api/v1/health and records Authorization."""
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's name
            seen.append(self.headers.get("Authorization", ""))
            body = b'{"status": "ok", "version": "10.0.0"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], seen
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.allow_network
def test_requests_still_sign_in_with_the_address_sign_in_part(recording_server):
    port, seen = recording_server
    client = LemonadeClient(
        base_url=f"http://{SIGN_IN}@127.0.0.1:{port}/api/v1", api_key=""
    )
    assert client.health_check()["status"] == "ok"
    assert seen == [BASIC]


@pytest.fixture
def signed_in_env(monkeypatch, tmp_path):
    """LEMONADE_BASE_URL with a sign-in part, an empty GAIA home, no OS credential store."""
    from gaia.connectors import store as store_mod

    monkeypatch.setattr(store_mod, "peek_secret", lambda _name: None)
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    for name in ("LEMONADE_API_KEY", "GAIA_LEMONADE_EMBEDDED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LEMONADE_BASE_URL", f"http://{SIGN_IN}@127.0.0.1:9/api/v1")


@pytest.mark.parametrize("as_json", [False, True])
def test_gaia_lemonade_status_hides_the_sign_in_part(signed_in_env, capsys, as_json):
    from types import SimpleNamespace

    from gaia.cli import handle_lemonade_choice_command

    handle_lemonade_choice_command(
        SimpleNamespace(lemonade_action="status", json=as_json)
    )
    out = capsys.readouterr().out
    assert "127.0.0.1:9" in out
    assert "pw-example" not in out


def test_status_lemonade_origin_hides_the_sign_in_part(signed_in_env):
    from gaia.ui.models import _lemonade_web_origin

    assert _lemonade_web_origin() == "http://***@127.0.0.1:9"


def test_model_server_panel_unreachable_hides_the_sign_in_part(signed_in_env, caplog):
    from gaia.ui.routers.system import _read_model_server

    with caplog.at_level("INFO"):
        info = _read_model_server(None)
    assert info.reachable is False
    assert info.base_url == "http://***@127.0.0.1:9/api/v1"
    assert "127.0.0.1:9" in info.error
    assert "pw-example" not in info.error
    assert "pw-example" not in caplog.text


def test_audio_service_messages_hide_the_sign_in_part(monkeypatch):
    from gaia.audio.lemonade_service import LemonadeAudioService

    service = LemonadeAudioService(ADDRESS, "no-such-model", api_key="", timeout=1)
    unreachable = str(service._unreachable(OSError("refused")))
    assert "127.0.0.1:13305" in unreachable
    assert "pw-example" not in unreachable

    monkeypatch.setattr(service, "catalog", lambda: [])
    with pytest.raises(RuntimeError) as missing:
        service.ensure_model_pulled("tts")
    assert "127.0.0.1:13305" in str(missing.value)
    assert "pw-example" not in str(missing.value)


def test_model_switch_unreachable_hides_the_sign_in_part(monkeypatch):
    from gaia.agents.base import model_switch
    from gaia.llm.lemonade_client import LemonadeClientError

    def refuse(self, **_kwargs):
        raise LemonadeClientError("refused")

    monkeypatch.setattr(LemonadeClient, "list_models", refuse)
    with pytest.raises(RuntimeError) as err:
        model_switch._lemonade_models(ADDRESS)
    assert "127.0.0.1:13305" in str(err.value)
    assert "pw-example" not in str(err.value)
