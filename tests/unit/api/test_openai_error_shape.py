# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""OpenAI clients read ``error.message``; every failure must carry it."""

import openai
import pytest
from fastapi.testclient import TestClient

from gaia.api import openai_server
from gaia.api.openai_server import app

_USER = [{"role": "user", "content": "hi"}]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("GAIA_API_KEY", raising=False)
    return TestClient(app, raise_server_exceptions=False)


def _post(client, headers=None, **body):
    return client.post("/v1/chat/completions", json=body, headers=headers)


@pytest.mark.parametrize(
    "body, status, code, text",
    [
        ({"model": "nope", "messages": _USER}, 404, "model_not_found", "'nope'"),
        (
            {"model": "gaia", "messages": [{"role": "system", "content": "x"}]},
            400,
            None,
            "No user message",
        ),
        ({"model": "gaia"}, 422, None, "messages: Field required"),
        (
            {"model": "gaia", "messages": _USER, "temperature": 9},
            422,
            None,
            "temperature: ",
        ),
    ],
)
def test_bad_requests_carry_an_openai_error(client, body, status, code, text):
    response = _post(client, **body)

    assert response.status_code == status
    error = response.json()["error"]
    assert text in error["message"]
    assert error["type"] == "invalid_request_error"
    assert error["code"] == code
    assert response.json()["detail"]


def test_missing_key_keeps_its_challenge_header(client, monkeypatch):
    monkeypatch.setenv("GAIA_API_KEY", "s3cret")

    response = _post(client, model="gaia", messages=_USER)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["error"]["type"] == "authentication_error"
    assert response.json()["error"]["code"] == "invalid_api_key"


def test_foreign_origin_is_a_permission_error(client):
    response = _post(
        client, {"Origin": "http://evil.example"}, model="gaia", messages=_USER
    )

    assert response.status_code == 403
    assert response.json()["error"]["type"] == "permission_error"


def test_agent_failure_is_a_json_server_error(client, mocker):
    mocker.patch.object(
        openai_server.registry,
        "get_agent",
        side_effect=RuntimeError("cannot read /home/me/.gaia/settings.json"),
    )

    response = _post(client, model="gaia", messages=_USER)

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["type"] == "server_error"
    assert error["code"] is None
    assert "server log" in error["message"]
    assert "/home/me" not in response.text


def test_openai_sdk_reads_the_error(monkeypatch):
    monkeypatch.delenv("GAIA_API_KEY", raising=False)
    sdk = openai.OpenAI(
        base_url="http://testserver/v1",
        api_key="unused",
        max_retries=0,
        http_client=TestClient(app),
    )

    with pytest.raises(openai.NotFoundError) as caught:
        sdk.chat.completions.create(model="nope", messages=_USER)

    assert caught.value.code == "model_not_found"
    assert caught.value.type == "invalid_request_error"


def test_other_routes_keep_the_fastapi_body(client):
    response = client.get("/no-such-route")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
