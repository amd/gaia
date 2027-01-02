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
    monkeypatch.setattr(providers, "_lemonade", lambda *args, **kwargs: (200, {}))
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
    assert "sampling" not in client.get(route, params={"model": model}).json()
    response = client.put(route, json={"model": model, "sampling": {"top_k": 0}})
    assert response.status_code == 422
    assert saved_thinking_level(model) == "none"
    assert saved_thinking_level("fireworks.unrelated") is None
    assert client.put(route, json={"model": model, "level": None}).status_code == 200
    assert saved_thinking_level(model) is None


def test_resetting_loom_sampling_and_thinking_preserves_its_reply_limit(
    client, monkeypatch
):
    from gaia.llm.per_model_config import per_model_value

    monkeypatch.delenv("GAIA_MAX_TOKENS", raising=False)
    model = "Qwen4-35B-A3B-UD-Q4_K_XL-Loom"
    route = "/api/providers/local/thinking"
    limit = client.put(
        "/api/providers/reply-limit", json={"model": model, "reply_limit": 32768}
    )
    assert limit.status_code == 200
    sampling = {"top_k": 0, "temperature": 0}
    assert client.put(route, json={"model": model, "sampling": sampling}).is_success
    chosen = client.put(route, json={"model": model, "level": "xhigh"}).json()
    assert chosen["chosen"] == "xhigh" and chosen["sampling"] == sampling
    reset = client.put(route, json={"model": model, "reset": True}).json()
    assert reset["chosen"] is None and reset["sampling"] == {}
    assert per_model_value("reply_token_limits", model) == 32768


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


def test_ungraded_models_offer_the_lemonade_binary_switch(client):
    seen = client.get("/api/providers/local/thinking", params={"model": "Mystery-GGUF"})
    assert seen.json()["options"] == ["on", "off"]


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


GUFO = "Qwen4-35B-A3B-Gufo"
URL = "/api/providers/local/thinking"


def test_gufo_uses_only_the_loaded_models_levels(client, monkeypatch):
    def health(method, path, **kwargs):
        assert (method, path) == ("GET", "health")
        return 200, {
            "all_models_loaded": [
                {"model_name": GRADED, "reasoning_effort_levels": ["high"]},
                {
                    "model_name": "user." + GUFO.lower(),
                    "reasoning_effort_levels": [
                        "none",
                        "low",
                        "medium",
                        "xhigh",
                        "none",
                        "bad level",
                        3,
                        "auto",
                    ],
                },
            ]
        }

    monkeypatch.setattr(providers, "_lemonade", health)
    assert thinking_levels(GUFO) == ()
    view = client.get(URL, params={"model": GUFO}).json()
    assert view["options"] == ["none", "low", "medium", "xhigh"]
    assert client.put(URL, json={"model": GUFO, "level": "high"}).status_code == 422
    saved = client.put(URL, json={"model": GUFO, "level": "medium"}).json()
    assert saved["chosen"] == "medium"
    values = {
        "temperature": 0,
        "top_p": 0.95,
        "top_k": 0,
        "min_p": 0.1,
        "repeat_penalty": 1.15,
    }
    changed = client.put(URL, json={"model": GUFO, "sampling": values}).json()
    assert changed["sampling"] == values and changed["chosen"] == "medium"
    assert client.get(URL, params={"model": GRADED}).json()["sampling"] == {}
    cleared = client.put(URL, json={"model": "user." + GUFO, "sampling": {}}).json()
    assert cleared["chosen"] == "medium" and cleared["sampling"] == {}
    client.put(URL, json={"model": GUFO, "level": None}).raise_for_status()
    assert "chat_sampling" not in _on_disk()


@pytest.mark.parametrize(
    "sampling",
    [
        {"temperature": -1},
        {"temperature": True},
        {"top_k": 1.5},
        {"top_k": 2147483648},
        {"top_p": 1.1},
        {"min_p": "0.4"},
        {"repeat_penalty": -1},
        {"model": "x"},
        {"reasoning_effort": "high"},
        {"enable_thinking": False},
        None,
    ],
)
def test_sampling_rejects_bad_values_without_losing_saved_settings(client, sampling):
    client.put(
        URL, json={"model": GUFO, "sampling": {"temperature": 0.3}}
    ).raise_for_status()
    assert (
        client.put(URL, json={"model": GUFO, "sampling": sampling}).status_code == 422
    )
    assert _on_disk()["chat_sampling"][GUFO] == {"temperature": 0.3}


def test_binary_switch_preserves_sampling_and_resets_independently(client):
    client.put(URL, json={"model": GUFO, "sampling": {"top_k": 7}}).raise_for_status()
    assert (
        client.put(URL, json={"model": GUFO, "level": "off"}).json()["chosen"] == "off"
    )
    assert _on_disk()["chat_sampling"][GUFO] == {"top_k": 7, "enable_thinking": False}
    assert client.put(URL, json={"model": GUFO, "level": None}).json()["sampling"] == {
        "top_k": 7
    }
    assert _on_disk()["chat_sampling"][GUFO] == {"top_k": 7}


def test_reset_clears_one_models_sampling_and_effort_only(client):
    for model in (GUFO, GRADED):
        client.put(
            URL, json={"model": model, "sampling": {"top_k": 12}}
        ).raise_for_status()
    client.put(URL, json={"model": GRADED, "level": "low"}).raise_for_status()
    config_mod.GaiaConfig.edit_doc(
        lambda doc: doc.update(context_sizes={GRADED: 32768})
    )
    view = client.put(URL, json={"model": GRADED, "reset": True}).json()
    assert view["chosen"] is None and view["sampling"] == {}
    assert _on_disk()["context_sizes"] == {GRADED: 32768}
    assert _on_disk()["chat_sampling"] == {GUFO: {"top_k": 12}}
    assert "thinking_levels" not in _on_disk()


@pytest.mark.parametrize(
    "bad",
    [
        {"sampling": {"top_k": 20}, "reset": True},
        {"sampling": {}, "level": None},
        {"reset": "yes"},
        {"reset": False},
        {"samplng": {}},
    ],
)
def test_conflicting_and_misspelled_requests_do_not_reset_thinking(client, bad):
    client.put(URL, json={"model": GRADED, "level": "low"}).raise_for_status()
    assert client.put(URL, json={"model": GRADED, **bad}).status_code == 422
    assert _on_disk()["thinking_levels"] == {GRADED: "low"}


def test_bad_sampling_file_is_not_silently_applied(tmp_path):
    path = tmp_path / "bad.json"
    for values in [
        {"temperature": float("nan")},
        {"repeat_penalty": float("inf")},
        {"top_p": True},
        {"top_k": 2**50},
        {"enable_thinking": True, "reasoning_effort": "medium"},
    ]:
        path.write_text(json.dumps({"chat_sampling": {GUFO: values}}), encoding="utf8")
        with pytest.raises(config_mod.GaiaConfigError, match="chat_sampling"):
            config_mod.GaiaConfig.load(path)


def test_saved_native_effort_survives_an_unloaded_model(client, monkeypatch):
    monkeypatch.setattr(providers, "_reported_levels", lambda _: ["medium", "xhigh"])
    client.put(URL, json={"model": GUFO, "level": "medium"}).raise_for_status()
    monkeypatch.setattr(providers, "_reported_levels", lambda _: [])
    restored = client.get(URL, params={"model": GUFO}).json()
    assert restored["chosen"] == "medium" and restored["stale"] is None
    monkeypatch.setattr(providers, "_reported_levels", lambda _: ["low", "high"])
    assert client.get(URL, params={"model": GUFO}).json()["stale"] == "medium"


def test_unloading_a_graded_model_preserves_its_native_only_choice(client, monkeypatch):
    monkeypatch.setattr(providers, "_reported_levels", lambda _: ["low", "medium"])
    client.put(URL, json={"model": GRADED, "level": "medium"}).raise_for_status()
    monkeypatch.setattr(providers, "_reported_levels", lambda _: [])
    restored = client.get(URL, params={"model": GRADED}).json()
    assert restored["chosen"] == "medium" and restored["stale"] is None
    assert "medium" in restored["options"]


def test_loading_a_model_preserves_an_explicit_switch(client, monkeypatch):
    client.put(URL, json={"model": GUFO, "level": "off"}).raise_for_status()
    monkeypatch.setattr(providers, "_reported_levels", lambda _: ["none", "medium"])
    restored = client.get(URL, params={"model": GUFO}).json()
    assert restored["chosen"] == "off" and restored["stale"] is None
    assert "off" in restored["options"]
    client.put(URL, json={"model": GUFO, "level": "none"}).raise_for_status()
    assert _on_disk()["chat_sampling"][GUFO] == {"reasoning_effort": "none"}


def test_automatic_shows_the_mode_gaia_actually_requests(client):
    model = lemonade_client.SMALL_DEFAULT_MODEL_NAME
    automatic = client.get(URL, params={"model": model}).json()["defaults"]
    assert automatic["temperature"] == 0.7 and automatic["top_p"] == 0.8
    off = client.put(URL, json={"model": model, "level": "off"}).json()["defaults"]
    assert off == automatic
    assert (
        client.put(URL, json={"model": model, "reset": True}).json()["defaults"]
        == automatic
    )


@pytest.mark.parametrize(
    "model",
    [
        lemonade_client.SMALL_DEFAULT_MODEL_NAME,
        lemonade_client.TINY_DEFAULT_MODEL_NAME,
        lemonade_client.SMALL_TEXT_MODEL_NAME,
        lemonade_client.TINY_TEXT_MODEL_NAME,
    ],
)
def test_small_models_do_not_offer_looping_thinking_modes(client, model, monkeypatch):
    monkeypatch.setattr(providers, "_reported_levels", lambda _: ["low", "high"])
    assert client.get(URL, params={"model": model}).json()["options"] == ["off"]
    for level in ("on", "high"):
        assert client.put(URL, json={"model": model, "level": level}).status_code == 422
    client.put(URL, json={"model": model, "level": "off"}).raise_for_status()
    client.put(URL, json={"model": model, "reset": True}).raise_for_status()
    assert "chat_sampling" not in _on_disk()
