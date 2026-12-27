# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Clearing Settings > Advanced > Custom model ID goes back to the picked model.

The field says "Leave empty to use the model chosen under Model", but clearing
it dropped a cloud-only user onto the local default they never downloaded and
forgot their pick, so a restart did not bring it back either.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from gaia.config import GaiaConfig
from gaia.ui.routers import providers
from gaia.ui.server import create_app

_PICKED = "fireworks.deepseek-v4p1-flash-1214"
_CUSTOM = "fireworks.glm-5p3-flash"
_LOCAL = "Gemma-4-E4B-it-GGUF"


@pytest.fixture(autouse=True)
def _private_home(monkeypatch, tmp_path):
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
    providers.reset_restore_state()


@pytest.fixture
def app():
    return create_app(db_path=":memory:")


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def db(app):
    return app.state.db


def _local_models(*downloaded):
    """Stand in for the model server's local list."""

    def listing(provider, offer_optional=True):
        return [{"id": _LOCAL, "downloaded": _LOCAL in downloaded}]

    return patch.object(providers, "_list_models", side_effect=listing)


def _pick(client, model):
    with patch.object(providers, "_check_model_available", return_value=None):
        resp = client.post(
            "/api/providers/select", json={"model": model}, headers=_UI_HEADERS
        )
    assert resp.status_code == 200, resp.text


_UI_HEADERS = {"X-Gaia-UI": "1"}


def test_clearing_goes_back_to_the_model_picked_under_model(client, db):
    _pick(client, _PICKED)
    assert client.put("/api/settings", json={"custom_model": _CUSTOM}).json()[
        "custom_model"
    ] == (_CUSTOM)

    with _local_models():
        resp = client.put("/api/settings", json={"custom_model": ""})

    assert resp.status_code == 200
    assert db.get_setting("custom_model") == _PICKED
    cfg = GaiaConfig.load()
    assert (cfg.last_model, cfg.last_provider) == (_PICKED, "fireworks")
    # The field is empty again: the picked model is not a custom ID.
    assert resp.json()["custom_model"] is None
    assert client.get("/api/settings").json()["custom_model"] is None


def test_failed_turn_can_clear_only_the_exact_custom_id(client, db):
    _pick(client, _PICKED)

    def active():
        return client.get("/api/providers/active", headers=_UI_HEADERS).json()

    assert active()["is_custom"] is False
    assert client.put("/api/settings", json={"custom_model": _CUSTOM}).is_success
    assert active()["is_custom"] is True
    request = {"custom_model": "", "expected_custom_model": _CUSTOM}
    saved = client.put("/api/settings", json={**request, "network_policy": None})
    assert saved.status_code == 200
    assert saved.json()["custom_model"] is None
    assert active()["is_custom"] is False
    assert db.get_setting("custom_model") == _PICKED
    assert client.put("/api/settings", json=request).status_code == 409


@pytest.mark.parametrize("current", [_CUSTOM.upper(), _PICKED, None])
def test_stale_failed_turn_keeps_a_new_override_or_pick(client, db, current):
    _pick(client, _PICKED)
    if current != _PICKED:
        db.set_setting("custom_model", current)
    expected = _PICKED if current == _PICKED else _CUSTOM
    before = GaiaConfig.load().last_model
    with patch.object(providers, "_save_pick") as save:
        response = client.put(
            "/api/settings",
            json={"custom_model": "", "expected_custom_model": expected},
        )
    assert response.status_code == 409
    assert response.json()["detail"]["status"] == "custom_model_changed"
    assert db.get_setting("custom_model") == current
    assert db.get_setting(providers.PICKED_MODEL_SETTING) == _PICKED
    assert GaiaConfig.load().last_model == before
    save.assert_not_called()


@pytest.mark.parametrize("value", [None, "replacement"])
def test_guard_only_applies_to_an_explicit_clear(client, db, value):
    db.set_setting("custom_model", _CUSTOM)
    response = client.put(
        "/api/settings", json={"custom_model": value, "expected_custom_model": _CUSTOM}
    )
    assert response.status_code == 422
    assert providers.custom_model_override(db) == _CUSTOM


def test_failed_cloud_model_without_an_alternative_needs_a_pick(client, db):
    assert client.put("/api/settings", json={"custom_model": _CUSTOM}).is_success
    with _local_models(), patch.object(providers, "_save_pick") as save:
        response = client.put(
            "/api/settings", json={"custom_model": "", "expected_custom_model": _CUSTOM}
        )
    assert response.status_code == 409
    assert response.json()["detail"]["status"] == "custom_model_needs_pick"
    assert providers.custom_model_override(db) == _CUSTOM
    assert db.get_setting(providers.PICKED_MODEL_SETTING) is None
    assert GaiaConfig.load().last_model == _CUSTOM
    save.assert_not_called()


def test_guarded_clear_cannot_reselect_the_failed_id_as_the_default(client, db):
    db.set_setting("custom_model", _LOCAL)
    with patch("gaia.ui.database.resolved_default_model", return_value=_LOCAL):
        response = client.put(
            "/api/settings", json={"custom_model": "", "expected_custom_model": _LOCAL}
        )
    assert response.status_code == 409
    assert response.json()["detail"]["status"] == "custom_model_needs_pick"
    assert providers.custom_model_override(db) == _LOCAL


@pytest.mark.parametrize(
    "extra",
    [
        {"network_policy": "local_ai_only"},
        {"agent_mode": "autonomous"},
        {"dynamic_tools": False},
        {"unknown_setting": True},
    ],
)
def test_guarded_clear_rejects_mixed_updates_before_writing(client, db, extra):
    _pick(client, _PICKED)
    assert client.put("/api/settings", json={"custom_model": _CUSTOM}).is_success
    with patch.object(providers, "_save_pick") as save:
        response = client.put(
            "/api/settings",
            json={"custom_model": "", "expected_custom_model": _CUSTOM, **extra},
        )
    assert response.status_code == 422
    assert providers.custom_model_override(db) == _CUSTOM
    assert db.get_setting(providers.PICKED_MODEL_SETTING) == _PICKED
    assert GaiaConfig.load().last_model == _CUSTOM
    save.assert_not_called()


def test_failed_save_keeps_the_override_and_prior_pick(client, db):
    _pick(client, _PICKED)
    db.set_setting("custom_model", _CUSTOM)
    with patch.object(
        providers, "_save_pick", side_effect=providers.ProviderError("Cannot save", 500)
    ):
        response = client.put(
            "/api/settings", json={"custom_model": "", "expected_custom_model": _CUSTOM}
        )
    assert response.status_code == 500
    assert providers.custom_model_override(db) == _CUSTOM
    assert db.get_setting(providers.PICKED_MODEL_SETTING) == _PICKED


@pytest.mark.parametrize(
    ("change", "picked"),
    [
        ("local_only", _PICKED),
        ("provider", "fixture.model"),
        ("model", "user.Tiny-GGUF"),
    ],
)
def test_a_clear_cannot_restore_a_pick_after_policy_or_removal(
    client, db, change, picked
):
    """Pause a clear after it resolves the old pick and start a competing change."""
    from gaia.llm import cloud_providers, custom_models

    failed = "Qwen3-4B-GGUF"
    if change == "provider":
        cloud_providers.save(
            cloud_providers.new_entry("Fixture", "https://fixture.invalid/v1")
        )
    elif change == "model":
        custom_models.add_custom_model(
            {
                "ok": True,
                "model_id": picked,
                "display_name": "Tiny",
                "checkpoint": "fixture/Tiny:tiny.gguf",
                "recipe": "llamacpp",
                "url": "https://fixture.invalid/model",
            }
        )
    db.set_setting(providers.PICKED_MODEL_SETTING, picked)
    db.set_setting("custom_model", failed)
    resolved, competing = threading.Event(), threading.Event()
    lock, save = providers.model_choice_lock, providers._save_pick

    class ObserveContention:
        def __enter__(self):
            if not lock.acquire(blocking=False):
                competing.set()
                lock.acquire()

        def __exit__(self, *_):
            lock.release()

    def pause_save(model, previous):
        if model == picked:
            resolved.set()
            assert competing.wait(10)
        save(model, previous)

    def change_settings():
        try:
            if change == "local_only":
                return client.put(
                    "/api/settings", json={"network_policy": "local_ai_only"}
                )
            path = "fixture" if change == "provider" else f"local/custom/{picked}"
            return client.delete(f"/api/providers/{path}", headers=_UI_HEADERS)
        finally:
            # If the other write bypasses the lock, let the clear finish and
            # check what it put back instead of waiting for a timeout.
            competing.set()

    with (
        patch.object(providers, "model_choice_lock", ObserveContention()),
        patch.object(providers, "_save_pick", side_effect=pause_save),
        patch.object(providers, "_check_model_available", return_value=None),
        patch.object(providers, "_lemonade_catalog", return_value=[]),
        patch.object(providers, "_unregister"),
        patch.object(providers, "_forget_saved_key"),
        patch.object(providers, "_forget_consent"),
        patch.object(providers, "_delete_from_lemonade"),
        patch("gaia.ui.warmup.request_warm_up"),
        patch("gaia.ui.security.require_local_pc"),
        patch("gaia.llm.cloud_keys.users_lemonade_url", return_value=None),
        patch("gaia.llm.cloud_keys.drop_runtime_keys", return_value=[]),
        patch("gaia.ui.database.resolved_default_model", return_value=_LOCAL),
        ThreadPoolExecutor(max_workers=1) as worker,
    ):
        clear = worker.submit(
            client.put,
            "/api/settings",
            json={"custom_model": "", "expected_custom_model": failed},
        )
        clear.add_done_callback(lambda _: resolved.set())
        assert resolved.wait(10)
        if clear.done():
            pytest.fail(f"Clear did not save the pick: {clear.result().text}")
        response = change_settings()
        assert response.status_code == 200, response.text
        assert clear.result().status_code == 200

    assert db.get_setting("custom_model") != picked
    assert db.get_setting(providers.PICKED_MODEL_SETTING) != picked
    assert GaiaConfig.load().last_model != picked
    if change == "local_only":
        assert db.get_setting("custom_model") == _LOCAL


def test_clearing_the_picked_model_out_of_the_field_keeps_it(client, db):
    """The field used to list the picked model as if it were a custom ID."""
    _pick(client, _PICKED)

    with _local_models():
        client.put("/api/settings", json={"custom_model": ""})

    assert db.get_setting("custom_model") == _PICKED
    assert GaiaConfig.load().last_model == _PICKED


def test_a_cloud_user_with_no_recorded_pick_is_not_dropped_on_an_undownloaded_model(
    client, db
):
    """A pick made before GAIA recorded picks: the local default is not on disk."""
    client.put("/api/settings", json={"custom_model": _PICKED})

    with _local_models():
        resp = client.put("/api/settings", json={"custom_model": ""})

    assert db.get_setting("custom_model") == _PICKED
    assert GaiaConfig.load().last_model == _PICKED
    assert resp.json()["custom_model"] is None


def test_a_cloud_user_whose_local_default_is_on_disk_goes_back_to_it(client, db):
    client.put("/api/settings", json={"custom_model": _PICKED})

    with (
        _local_models(_LOCAL),
        patch("gaia.ui.database.resolved_default_model", return_value=_LOCAL),
    ):
        client.put("/api/settings", json={"custom_model": ""})

    assert db.get_setting("custom_model") is None
    assert GaiaConfig.load().last_model is None


def test_a_local_custom_model_clears_to_the_default(client, db):
    client.put("/api/settings", json={"custom_model": "Qwen3-4B-GGUF"})

    with _local_models():
        client.put("/api/settings", json={"custom_model": ""})

    assert db.get_setting("custom_model") is None
    assert GaiaConfig.load().last_model is None


def test_a_picked_cloud_model_is_not_restored_while_local_only_is_on(client, db):
    from gaia.llm import local_only

    _pick(client, _PICKED)
    client.put("/api/settings", json={"custom_model": "Qwen3-4B-GGUF"})
    local_only.set_policy("local_ai_only")

    with _local_models():
        resp = client.put("/api/settings", json={"custom_model": ""})

    assert resp.status_code == 200
    assert db.get_setting("custom_model") is None
    assert GaiaConfig.load().last_model is None
