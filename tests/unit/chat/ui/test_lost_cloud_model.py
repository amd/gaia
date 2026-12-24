# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A saved model that is gone: a cloud model must never read as a local one."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia import config as config_mod
from gaia.llm import lemonade_client, local_only, model_origin
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME
from gaia.ui import _chat_helpers
from gaia.ui.routers import providers, run_modes
from gaia.ui.routers.providers import PICKED_MODEL_SETTING

from . import test_providers_router as _providers_tests

_fresh_restore = _providers_tests._fresh_restore
_no_fireworks_env = _providers_tests._no_fireworks_env
db = _providers_tests.db
keys = _providers_tests.keys
lemonade = _providers_tests.lemonade
reach = _providers_tests.reach

LOST = "nimbus.deepseek-v4-1-flash"
QWEN = "Qwen3-4B-GGUF"
_LOCAL_MODELS = [
    {"id": QWEN, "recipe": "llamacpp", "downloaded": True, "labels": []},
    {"id": DEFAULT_MODEL_NAME, "recipe": "llamacpp", "downloaded": True, "labels": []},
]


def _cloud(model):
    return {"id": model, "recipe": "cloud", "labels": []}


@pytest.fixture(autouse=True)
def _fresh_process(monkeypatch):
    """What a just-started GAIA knows: nothing."""
    monkeypatch.setattr(lemonade_client, "_CLOUD_MODELS", {})
    monkeypatch.setattr(lemonade_client, "_CLOUD_PROVIDERS", frozenset())
    monkeypatch.setattr(lemonade_client, "_LISTED_LOCAL", frozenset())
    monkeypatch.setattr(model_origin, "_answered", frozenset())
    config_mod.GAIA_CONFIG_FILE.unlink(missing_ok=True)
    yield
    config_mod.GAIA_CONFIG_FILE.unlink(missing_ok=True)


@pytest.fixture
def client(db, lemonade, keys):
    lemonade.models = list(_LOCAL_MODELS)
    app = FastAPI()
    app.include_router(providers.router)
    app.include_router(run_modes.router)
    app.state.db = db
    return TestClient(app, headers={"X-Gaia-UI": "1"})


def _config():
    return json.loads(config_mod.GAIA_CONFIG_FILE.read_text(encoding="utf-8"))


def _saved(db, model, provider):
    config_mod.GAIA_CONFIG_FILE.write_text(
        json.dumps({"last_model": model, "last_provider": provider}), encoding="utf-8"
    )
    db.set_setting("custom_model", model)
    db.set_setting(PICKED_MODEL_SETTING, model)


def _answered(db, model, provider):
    """The row a cloud turn leaves in the chat database."""
    with db._transaction():
        db._conn.execute(
            "INSERT INTO cloud_spend (month, model, provider) VALUES ('2026-12', ?, ?)",
            (model, provider),
        )


def _active(client):
    return client.get("/api/providers/active").json()


def _assert_not_called_local(body):
    assert body["place"] != "local"
    assert body["inference_remote"] is not False
    assert body["downloaded"] is None
    assert "local" not in body["label"].lower()


def test_a_removed_provider_is_named_with_the_way_back(client, db):
    _saved(db, LOST, "nimbus")

    body = _active(client)

    text = (
        "Nimbus isn't connected any more, so deepseek-v4-1-flash can't run. "
        "Reconnect Nimbus, or pick another model."
    )
    _assert_not_called_local(body)
    assert body["place"] == "cloud"
    assert body["lost"] == {
        "reason_code": "provider_gone",
        "message": text,
        "name": "deepseek-v4-1-flash",
        "provider_name": "Nimbus",
    }
    assert body["restore"]["status"] == "failed"
    assert body["restore"]["reason_code"] == "provider_gone"
    assert body["restore"]["message"] == text
    # Nothing else was switched to.
    assert body["model"] == LOST == db.get_setting("custom_model")


def test_a_model_its_provider_withdrew_says_so(client, db, lemonade):
    _saved(db, LOST, "nimbus")
    lemonade.models.append(_cloud("nimbus.other-model"))

    body = _active(client)

    _assert_not_called_local(body)
    assert body["lost"]["reason_code"] == "not_offered"
    assert body["lost"]["message"] == (
        "Nimbus no longer offers deepseek-v4-1-flash. Pick another model."
    )


def test_a_model_the_provider_still_offers_is_not_lost(client, db, lemonade):
    _saved(db, LOST, "nimbus")
    lemonade.models.append(_cloud(LOST))

    body = _active(client)

    assert body["restore"]["status"] == "restored"
    assert body["lost"] is None
    assert body["place"] == "cloud"


@pytest.mark.parametrize("model", ["Llama-3-8B-GGUF", "Qwen3.5-2B-GGUF", "user.my.org"])
def test_a_deleted_local_model_is_still_local_and_not_downloaded(client, db, model):
    _saved(db, model, "local")

    body = _active(client)

    assert body["place"] == "local"
    assert body["inference_remote"] is False
    assert body["downloaded"] is False
    assert body["lost"] is None
    assert body["restore"]["reason_code"] == "not_listed"


def test_a_local_model_with_a_providers_look_is_local_once_listed(client, db, lemonade):
    model = "phi4.1-mini-gguf"
    _saved(db, model, "local")
    lemonade.models.append(
        {"id": model, "recipe": "llamacpp", "downloaded": True, "labels": []}
    )

    body = _active(client)

    assert body["restore"]["status"] == "restored"
    assert (body["place"], body["downloaded"]) == ("local", True)
    assert body["lost"] is None


def test_an_old_config_that_says_local_is_put_right_from_the_chat_history(client, db):
    _saved(db, LOST, "local")
    _answered(db, LOST, "nimbus")

    body = _active(client)

    _assert_not_called_local(body)
    assert body["lost"]["reason_code"] == "provider_gone"
    assert _config()["last_provider"] == "nimbus"


def test_an_old_config_with_no_evidence_claims_neither_place(client, db):
    _saved(db, LOST, "local")

    body = _active(client)

    _assert_not_called_local(body)
    assert body["place"] is None
    assert body["inference_remote"] is None
    assert body["lost"]["reason_code"] == "not_found"
    assert body["lost"]["provider_name"] is None
    assert _config()["last_provider"] == "local"  # not proven wrong, so left alone


def test_a_lost_model_only_the_chat_database_holds_is_reported_too(client, db):
    db.set_setting("custom_model", LOST)
    _answered(db, LOST, "nimbus")

    body = _active(client)

    _assert_not_called_local(body)
    assert body["lost"]["reason_code"] == "provider_gone"


def test_the_provider_coming_back_clears_it(client, db, lemonade):
    _saved(db, LOST, "nimbus")
    assert _active(client)["lost"] is not None
    lemonade.models.append(_cloud(LOST))

    body = _active(client)

    assert body["lost"] is None
    assert body["restore"]["status"] == "restored"


def test_picking_a_cloud_model_gaia_has_no_tab_for_saves_its_provider(
    client, db, lemonade
):
    lemonade.models.append(_cloud(LOST))

    assert client.post("/api/providers/select", json={"model": LOST}).status_code == 200

    assert _config()["last_provider"] == "nimbus"
    assert _config()["last_model"] == LOST


def test_local_only_never_offers_to_reconnect(client, db, tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
    _saved(db, LOST, "nimbus")
    local_only.set_policy("local_ai_only")

    body = _active(client)

    assert body["restore"]["reason_code"] == "local_only"
    assert body["lost"]["reason_code"] == "provider_gone_local_only"
    assert "Reconnect" not in body["lost"]["message"]
    assert body["model"] == LOST  # never swapped quietly


@pytest.mark.parametrize("answered", [True, False])
def test_a_lost_model_is_not_the_model_local_runs(client, db, answered):
    _saved(db, LOST, "local")
    if answered:
        _answered(db, LOST, "nimbus")
    _active(client)

    view = client.get("/api/run-modes").json()

    local = next(m for m in view["modes"] if m["id"] == "local")
    assert local["active"] is False
    assert local["chat"]["model"] != LOST
    assert view["active"] == ("cloud" if answered else None)


def test_leaving_an_unplaced_model_works_and_is_not_filed_under_local(client, db):
    _saved(db, LOST, "local")

    resp = client.post("/api/run-modes/select", json={"mode": "local"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["active"] == "local"
    assert LOST not in json.dumps(_config().get("run_profiles", {}))


class _Handler:
    def __init__(self):
        self.events = []

    def _emit(self, event):
        self.events.append(event)


def test_a_message_to_a_lost_model_is_refused_with_the_same_words(client, db):
    _saved(db, LOST, "nimbus")
    handler = _Handler()

    assert _chat_helpers._refuse_lost_model(handler, LOST) is True

    (event,) = handler.events
    assert event["content"] == _active(client)["lost"]["message"]
    assert event["failure"] == _chat_helpers.MODEL_UNAVAILABLE
    assert event["fatal"] is True


@pytest.mark.parametrize("model", [QWEN, DEFAULT_MODEL_NAME, "hybrid", None])
def test_a_message_to_any_other_model_goes_through(client, model):
    assert _chat_helpers._refuse_lost_model(_Handler(), model) is False


def test_a_model_server_that_cannot_answer_refuses_nothing(client, db, lemonade):
    _saved(db, LOST, "nimbus")
    lemonade.down = True

    assert _chat_helpers._refuse_lost_model(_Handler(), LOST) is False
