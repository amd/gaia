# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Setup messages stress-testing found raw or misleading."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests

from gaia.installer.init_command import InitCommand
from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia"))
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)


# ── the Lemonade address ───────────────────────────────────────────────────


@pytest.mark.parametrize("url", ["localhost:13305", "127.0.0.1:13305"])
def test_an_address_without_a_scheme_says_to_add_one(url):
    client = LemonadeClient(base_url=url, verbose=False)
    with pytest.raises(LemonadeClientError) as raised:
        client.health_check()
    said = str(raised.value)
    assert "has no http:// or https://" in said
    assert "http://localhost:13305" in said
    assert "No connection adapters" not in said


def _answering(monkeypatch, status, body, content_type="text/html"):
    response = SimpleNamespace(
        status_code=status,
        content=body.encode(),
        text=body,
        headers={"Content-Type": content_type},
        json=lambda: (_ for _ in ()).throw(ValueError("not json")),
    )
    monkeypatch.setattr(requests, "get", lambda *a, **k: response)


@pytest.mark.parametrize(
    "page",
    [
        "<!DOCTYPE html><html><body><h1>404 Not Found</h1>nginx</body></html>",
        "  <html><head><title>404</title></head></html>",
    ],
)
def test_a_web_page_answering_is_named_not_dumped(monkeypatch, page):
    _answering(monkeypatch, 404, page)
    client = LemonadeClient(base_url="http://127.0.0.1:8080", verbose=False)
    with pytest.raises(LemonadeClientError) as raised:
        client.health_check()
    said = str(raised.value)
    assert "answered with a web page, not Lemonade's API" in said
    assert "<html" not in said.lower() and "nginx" not in said


def test_a_json_error_body_is_still_shown_as_it_is(monkeypatch):
    _answering(monkeypatch, 400, '{"error": "model not found"}', "application/json")
    client = LemonadeClient(base_url="http://127.0.0.1:8080", verbose=False)
    with pytest.raises(LemonadeClientError) as raised:
        client.health_check()
    assert '{"error": "model not found"}' in str(raised.value)


# ── a default_model nobody knows ───────────────────────────────────────────


def _cmd_with_choice(model_id, user_set=True):
    cmd = InitCommand(profile="minimal", yes=True)
    cmd._chat_choice = MagicMock(model_id=model_id, user_set=user_set)
    return cmd


def _catalog(*ids):
    client = MagicMock()
    client.list_models.return_value = {"data": [{"id": i} for i in ids]}
    return client


def test_a_default_model_nobody_knows_says_how_to_pick_another():
    cmd = _cmd_with_choice("no-such-model-GGUF")
    said = cmd._unknown_default_model(
        _catalog("Gemma-4-E4B-it-GGUF"), "no-such-model-GGUF"
    )
    assert "no-such-model-GGUF" in said
    assert "gaia init --use-model <id>" in said
    assert 'gaia config set default_model ""' in said


@pytest.mark.parametrize(
    "model_id, user_set, catalog",
    [
        # Lemonade lists it.
        ("someones-model-GGUF", True, ("someones-model-GGUF",)),
        # GAIA knows it, so its pull registers it.
        ("Gemma-4-E4B-it-GGUF", True, ()),
        # Not the user's choice.
        ("no-such-model-GGUF", False, ()),
    ],
)
def test_a_default_model_someone_knows_is_left_to_download(model_id, user_set, catalog):
    cmd = _cmd_with_choice(model_id, user_set)
    assert cmd._unknown_default_model(_catalog(*catalog), model_id) is None


def test_an_unreadable_catalog_leaves_the_pull_to_report_it():
    cmd = _cmd_with_choice("no-such-model-GGUF")
    client = MagicMock()
    client.list_models.side_effect = LemonadeClientError("down")
    assert cmd._unknown_default_model(client, "no-such-model-GGUF") is None
