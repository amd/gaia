# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The sidecar's readiness probe reaches GAIA's own Lemonade with its key.

GAIA's embedded Lemonade binds a port chosen at start and rejects keyless
requests, so a probe that guessed the port or skipped the key reported a
healthy server as "not reachable".
"""

from __future__ import annotations

import json
import os

import pytest

pytest.importorskip("gaiapy")

from gaia_reference import server as server_mod  # noqa: E402


class _Resp:
    def __init__(self, payload):
        self._payload = payload
        self.ok = True

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


@pytest.fixture
def own_server(monkeypatch, tmp_path):
    (tmp_path / "lemonade").mkdir()
    (tmp_path / "lemonade" / "state.json").write_text(
        json.dumps({"pid": os.getpid(), "port": 51234, "api_key": "own-key"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    for name in ("LEMONADE_BASE_URL", "LEMONADE_API_KEY", "GAIA_LEMONADE_EMBEDDED"):
        monkeypatch.delenv(name, raising=False)
    return "http://localhost:51234/api/v1"


def test_probe_sends_every_request_to_gaias_server_with_its_key(
    own_server, monkeypatch
):
    calls = []

    def fake_get(url, timeout=None, headers=None, proxies=None):
        calls.append((url, headers))
        if url.endswith("/models"):
            return _Resp({"data": [{"id": "Gemma-4-E4B-it-GGUF", "ctx_size": 65536}]})
        return _Resp({"version": "10.3.0"})

    monkeypatch.setattr("requests.get", fake_get)

    probe = server_mod._probe_lemonade()

    assert calls == [
        (f"{own_server}/models", {"Authorization": "Bearer own-key"}),
        (f"{own_server}/health", {"Authorization": "Bearer own-key"}),
    ]
    assert probe["reachable"] is True
    assert probe["present"] is True
    assert probe["version"] == "10.3.0"


_MODELS_OK = {"data": [{"id": "Gemma-4-E4B-it-GGUF"}]}


@pytest.mark.parametrize(
    "models_body, health_body, present",
    [
        ([], {"version": "10.3.0"}, False),
        ({"data": ["not-a-dict"]}, {"version": "10.3.0"}, False),
        (_MODELS_OK, ["not-a-dict"], True),
    ],
    ids=["models-is-a-list", "model-entry-not-a-dict", "health-is-a-list"],
)
def test_an_odd_body_is_reported_instead_of_crashing_init(
    own_server, monkeypatch, models_body, health_body, present
):
    def fake_get(url, timeout=None, headers=None, proxies=None):
        return _Resp(models_body if url.endswith("/models") else health_body)

    monkeypatch.setattr("requests.get", fake_get)

    probe = server_mod._probe_lemonade()

    assert probe["present"] is present
    assert probe["version"] is None


class _Refused:
    def __init__(self, status):
        self.ok = False
        self.status_code = status

    def json(self):
        raise AssertionError("a refused model list must not be parsed")


@pytest.mark.parametrize("status", [401, 403, 500])
def test_a_server_that_refuses_the_model_list_is_reachable(
    own_server, monkeypatch, status
):
    """It answered, so it is running: a key mismatch is not "unreachable"."""
    calls = []

    def fake_get(url, timeout=None, headers=None, proxies=None):
        calls.append(url)
        return _Refused(status)

    monkeypatch.setattr("requests.get", fake_get)

    probe = server_mod._probe_lemonade()

    assert probe["reachable"] is True
    assert probe["list_error"] == status
    assert probe["present"] is False
    assert calls == [f"{own_server}/models"]


def _init_with(monkeypatch, **probe):
    from fastapi.testclient import TestClient
    from gaiapy import caller_auth

    base = {
        "base_url": "http://127.0.0.1:13405/api/v1",
        "reachable": True,
        "version": None,
        "present": False,
        "ctx_size": None,
        "model_id": "Gemma-4-E4B-it-GGUF",
        "list_error": None,
    }
    base.update(probe)
    monkeypatch.setattr(server_mod, "_probe_lemonade", lambda: base)
    caller_auth.reset()
    monkeypatch.delenv(caller_auth.TOKEN_FILE_ENV_VAR, raising=False)
    monkeypatch.delenv(caller_auth.TOKEN_ENV_VAR, raising=False)
    monkeypatch.setenv(caller_auth.ALLOW_NO_TOKEN_ENV_VAR, "1")
    try:
        client = TestClient(server_mod.build_app(), base_url="http://127.0.0.1:8141")
        return client.get("/v1/gaia/init")
    finally:
        caller_auth.reset()


def test_init_names_the_key_when_the_server_refuses_it(monkeypatch):
    response = _init_with(monkeypatch, list_error=401)
    body = response.json()

    assert response.status_code == 503
    assert body["ready"] is False
    assert body["lemonade"]["reachable"] is True
    assert "not reachable" not in body["hint"]
    assert "not downloaded" not in body["hint"]
    assert "HTTP 401" in body["hint"]
    assert "LEMONADE_API_KEY" in body["hint"]


def test_init_reports_a_server_error_without_blaming_the_key(monkeypatch):
    body = _init_with(monkeypatch, list_error=500).json()

    assert body["ready"] is False
    assert "HTTP 500" in body["hint"]
    assert "LEMONADE_API_KEY" not in body["hint"]


def test_init_still_says_unreachable_when_nothing_answers(monkeypatch):
    monkeypatch.setattr(server_mod, "start_advice", lambda: "Start it.")
    body = _init_with(monkeypatch, reachable=False).json()

    assert body["lemonade"]["reachable"] is False
    assert "not reachable" in body["hint"]
