# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The thinking level a user chose for a local model is saved, offered and sent.

A level is offered only for a model that lists it, is kept per model in
``config.json`` and rides on every chat request to that model. A level the
model does not list is refused, never sent and never quietly dropped.
"""

from __future__ import annotations

import dataclasses
import json
from unittest.mock import patch

import pytest
import responses
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia import config as config_mod
from gaia.llm import lemonade_client
from gaia.llm.lemonade_client import (
    DEFAULT_MODEL_NAME,
    LemonadeClient,
    LemonadeClientError,
    find_model_requirement,
)
from gaia.llm.thinking_choice import (
    ThinkingChoiceError,
    save_thinking_level,
    saved_thinking_level,
    thinking_levels,
)
from gaia.ui.routers import providers

GRADED = "Graded-Test-GGUF"
HOST, PORT = "localhost", 13305
API_BASE = f"http://{HOST}:{PORT}/api/v1"


@pytest.fixture(autouse=True)
def graded_model(monkeypatch):
    """One model that takes two levels, beside the real registry."""
    real = find_model_requirement
    graded = dataclasses.replace(
        real(DEFAULT_MODEL_NAME),
        model_id=GRADED,
        thinking_levels=("low", "xhigh"),
        thinking=None,
    )

    def find(model_id):
        if lemonade_client._model_ids_match(model_id, GRADED):
            return graded
        return real(model_id)

    monkeypatch.setattr(lemonade_client, "find_model_requirement", find)


def _on_disk():
    return json.loads(config_mod.GAIA_CONFIG_FILE.read_text(encoding="utf-8"))


def test_a_model_lists_only_its_own_levels():
    assert thinking_levels(GRADED) == ("low", "xhigh")
    assert thinking_levels("Mystery-GGUF") == ()
    assert thinking_levels(None) == ()


def test_a_chosen_level_persists_and_automatic_clears_it():
    config_mod.GAIA_CONFIG_FILE.write_text(
        json.dumps({"last_model": "x", "thinking_levels": {"Other-GGUF": "low"}}),
        encoding="utf-8",
    )
    save_thinking_level(GRADED, "xhigh")
    assert saved_thinking_level(GRADED) == "xhigh"
    assert saved_thinking_level("user." + GRADED) == "xhigh"
    assert _on_disk() == {
        "last_model": "x",
        "thinking_levels": {"Other-GGUF": "low", GRADED: "xhigh"},
    }
    save_thinking_level(GRADED, None)
    assert saved_thinking_level(GRADED) is None
    assert _on_disk()["thinking_levels"] == {"Other-GGUF": "low"}


def test_a_level_the_model_does_not_take_is_refused():
    with pytest.raises(ThinkingChoiceError, match="Choose one of: low, xhigh"):
        save_thinking_level(GRADED, "medium")
    with pytest.raises(ThinkingChoiceError, match="no thinking levels"):
        save_thinking_level("Mystery-GGUF", "low")
    assert not config_mod.GAIA_CONFIG_FILE.exists() or "thinking_levels" not in (
        _on_disk()
    )


def test_a_saved_level_the_model_no_longer_takes_is_named_not_dropped():
    config_mod.GAIA_CONFIG_FILE.write_text(
        json.dumps({"thinking_levels": {GRADED: "medium"}}), encoding="utf-8"
    )
    with pytest.raises(ThinkingChoiceError, match="Settings › Models"):
        saved_thinking_level(GRADED)


def test_malformed_levels_in_the_config_are_refused_at_load():
    config_mod.GAIA_CONFIG_FILE.write_text(
        json.dumps({"thinking_levels": {GRADED: 3}}), encoding="utf-8"
    )
    with pytest.raises(config_mod.GaiaConfigError, match="thinking_levels"):
        config_mod.GaiaConfig.load()


def test_config_set_points_at_settings_instead_of_taking_a_level():
    cfg = config_mod.GaiaConfig.load()
    with pytest.raises(config_mod.GaiaConfigError, match="Settings › Models"):
        cfg.set("thinking_levels", "low")


def _chat_body(model, **kwargs):
    responses.add(
        responses.POST,
        f"{API_BASE}/chat/completions",
        json={"id": "0", "choices": [{"message": {"content": "hi"}}]},
        status=200,
    )
    client = LemonadeClient(host=HOST, port=PORT, verbose=False)
    with patch.object(LemonadeClient, "_ensure_model_loaded"):
        client.chat_completions(
            model=model, messages=[{"role": "user", "content": "hi"}], **kwargs
        )
    return json.loads(responses.calls[-1].request.body)


@responses.activate
def test_the_saved_level_rides_on_the_chat_request():
    assert "reasoning_effort" not in _chat_body(GRADED)
    save_thinking_level(GRADED, "low")
    assert _chat_body(GRADED)["reasoning_effort"] == "low"
    # Another model is untouched, and a caller's own level wins.
    assert "reasoning_effort" not in _chat_body(DEFAULT_MODEL_NAME)
    assert _chat_body(GRADED, reasoning_effort="xhigh")["reasoning_effort"] == "xhigh"


@responses.activate
def test_a_call_that_turns_thinking_off_carries_no_saved_level(monkeypatch):
    """Titles, query rewriting and memory extraction switch thinking off."""
    real = lemonade_client.find_model_requirement
    switchable = dataclasses.replace(real(GRADED), thinking=True)
    monkeypatch.setattr(
        lemonade_client,
        "find_model_requirement",
        lambda m: (
            switchable if lemonade_client._model_ids_match(m, GRADED) else real(m)
        ),
    )
    save_thinking_level(GRADED, "low")
    assert _chat_body(GRADED)["reasoning_effort"] == "low"
    quiet = _chat_body(GRADED, **lemonade_client.no_thinking_kwargs(GRADED))
    assert quiet["chat_template_kwargs"]["enable_thinking"] is False
    assert "reasoning_effort" not in quiet


@responses.activate
def test_a_stale_saved_level_stops_the_request_with_the_fix():
    config_mod.GAIA_CONFIG_FILE.write_text(
        json.dumps({"thinking_levels": {GRADED: "medium"}}), encoding="utf-8"
    )
    with pytest.raises(LemonadeClientError, match="choose another level"):
        _chat_body(GRADED)
    assert not responses.calls


def test_the_saved_level_rides_on_a_streamed_request():
    save_thinking_level(GRADED, "low")
    client = LemonadeClient(host=HOST, port=PORT, verbose=False)
    with (
        patch.object(LemonadeClient, "_ensure_model_loaded"),
        patch("gaia.llm.lemonade_client.OpenAI") as openai,
    ):
        openai.return_value.chat.completions.create.return_value = iter([])
        list(
            client.chat_completions(
                model=GRADED, messages=[{"role": "user", "content": "hi"}], stream=True
            )
        )
        sent = openai.return_value.chat.completions.create.call_args.kwargs
    assert sent["extra_body"]["reasoning_effort"] == "low"


def test_no_model_grades_reasoning_two_ways_at_once():
    """A level in the template and one beside it could disagree in one request."""
    both = [
        m.model_id
        for m in lemonade_client.MODELS.values()
        if m.reasoning_effort and m.thinking_levels
    ]
    assert both == []


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(providers, "_is_cloud", lambda m: m.startswith("cloud."))
    app = FastAPI()
    app.include_router(providers.router)
    return TestClient(app, headers={"X-Gaia-UI": "1"})


@pytest.mark.parametrize(
    "model",
    (
        "fireworks.deepseek-v4p1-flash-1214",
        "fireworks.accounts/fireworks/models/deepseek-v4p1-flash-1214",
        "fireworks.accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast",
    ),
)
def test_cloud_thinking_is_scoped_and_none_is_an_explicit_level(
    client, model, monkeypatch
):
    monkeypatch.setattr(providers, "_is_cloud", lambda _: True)
    route = "/api/providers/local/thinking"
    assert client.get(route, params={"model": model}).json()["options"] == [
        "none",
        "low",
        "high",
    ]
    for level in ("low", "high", "none"):
        r = client.put(route, json={"model": model, "level": level})
        assert r.status_code == 200 and r.json()["chosen"] == level
        assert saved_thinking_level("user." + model.upper()) == level
    assert client.put(route, json={"model": model, "level": "off"}).status_code == 422
    assert (
        client.put(route, json={"model": model + "-other", "level": "low"}).status_code
        == 422
    )
    assert saved_thinking_level(model) == "none"
    assert saved_thinking_level("fireworks.unrelated") is None
    assert client.put(route, json={"model": model, "level": None}).status_code == 200
    assert saved_thinking_level(model) is None


def test_quantized_loom_offers_explicit_levels_without_changing_its_defaults(client):
    model = "Qwen4-35B-A3B-UD-Q4_K_XL-Loom"
    route = "/api/providers/local/thinking"
    seen = client.get(route, params={"model": model})
    assert seen.status_code == 200
    assert seen.json()["options"] == ["low", "high", "xhigh"]
    assert seen.json()["chosen"] is None
    for level in ("low", "high", "xhigh"):
        assert (
            client.put(route, json={"model": model, "level": level}).status_code == 200
        )
        assert saved_thinking_level("user." + model.upper()) == level
    assert saved_thinking_level("Qwen4-35B-A3B-Loom") is None
    assert client.put(route, json={"model": model, "level": "none"}).status_code == 422
    other = model.replace("UD-Q4_K_XL", "Other")
    assert client.put(route, json={"model": other, "level": "low"}).status_code == 422
    assert client.put(route, json={"model": model, "level": None}).status_code == 200
    assert saved_thinking_level(model) is None


def test_the_endpoint_lists_levels_and_saves_a_choice(client):
    seen = client.get("/api/providers/local/thinking", params={"model": GRADED})
    assert seen.status_code == 200
    assert seen.json()["options"] == ["low", "xhigh"] and seen.json()["chosen"] is None
    put = client.put(
        "/api/providers/local/thinking", json={"model": GRADED, "level": "low"}
    )
    assert put.status_code == 200 and put.json()["chosen"] == "low"
    assert _on_disk()["thinking_levels"] == {GRADED: "low"}
    cleared = client.put("/api/providers/local/thinking", json={"model": GRADED})
    assert cleared.json()["chosen"] is None
    assert "thinking_levels" not in _on_disk()


def test_the_endpoint_offers_nothing_for_a_model_with_no_levels(client):
    seen = client.get("/api/providers/local/thinking", params={"model": "Mystery-GGUF"})
    assert seen.json()["options"] == []


def test_the_endpoint_refuses_an_untested_level_and_a_cloud_model(client):
    bad = client.put(
        "/api/providers/local/thinking", json={"model": GRADED, "level": "medium"}
    )
    assert (
        bad.status_code == 422 and "Choose one of: low, xhigh" in bad.json()["detail"]
    )
    for call in (
        lambda: client.get(
            "/api/providers/local/thinking", params={"model": "cloud.x"}
        ),
        lambda: client.put(
            "/api/providers/local/thinking", json={"model": "cloud.x", "level": "low"}
        ),
    ):
        resp = call()
        assert resp.status_code == 422
        assert resp.json()["detail"] == providers._CLOUD_THINKING_DETAIL


def test_the_endpoint_reports_a_level_the_model_dropped_and_resets_it(client):
    config_mod.GAIA_CONFIG_FILE.write_text(
        json.dumps({"thinking_levels": {GRADED: "medium"}}), encoding="utf-8"
    )
    seen = client.get("/api/providers/local/thinking", params={"model": GRADED}).json()
    assert seen["chosen"] is None and seen["stale"] == "medium"
    reset = client.put("/api/providers/local/thinking", json={"model": GRADED}).json()
    assert reset["stale"] is None and "thinking_levels" not in _on_disk()


def test_qwen4_offers_the_levels_it_was_tested_at_and_not_medium():
    from gaia.llm.lemonade_client import LARGE_DEFAULT_MODEL_NAME

    assert thinking_levels(LARGE_DEFAULT_MODEL_NAME) == ("low", "high", "xhigh")
    with pytest.raises(ThinkingChoiceError, match="Choose one of"):
        save_thinking_level(LARGE_DEFAULT_MODEL_NAME, "medium")
