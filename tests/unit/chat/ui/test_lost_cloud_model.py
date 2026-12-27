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


OTHER_CLOUD = "venice.some-other-model"


def _picked_elsewhere(db, model, provider, *, app=OTHER_CLOUD):
    """*model* is the newest pick; the Agent UI's own copy still names *app*."""
    _saved(db, model, provider)
    db.set_setting("custom_model", app)
    db.set_setting(PICKED_MODEL_SETTING, app)


@pytest.mark.parametrize(
    "app, listed, code",
    [
        (OTHER_CLOUD, [_cloud(OTHER_CLOUD)], "provider_gone"),
        (QWEN, [], "provider_gone"),
        (None, [], "provider_gone"),
        (QWEN, [_cloud("nimbus.other-model")], "not_offered"),
    ],
)
def test_a_lost_newest_pick_is_not_replaced_by_the_apps_older_one(
    client, db, lemonade, app, listed, code
):
    _picked_elsewhere(db, LOST, "nimbus", app=app)
    lemonade.models += listed

    body = _active(client)

    assert body["model"] == LOST == db.get_setting("custom_model")
    assert body["lost"]["reason_code"] == code
    assert body["lost"]["message"] == body["restore"]["message"]
    assert providers.custom_model_override(db) is None
    handler = _Handler()
    assert _chat_helpers._refuse_lost_model(handler, body["model"]) is True


@pytest.mark.parametrize("downloaded", [None, False])
def test_a_removed_local_newest_pick_never_falls_back_to_a_cloud_model(
    client, db, lemonade, downloaded
):
    gone = "Llama-3-8B-GGUF"
    _picked_elsewhere(db, gone, "local")
    lemonade.models.append(_cloud(OTHER_CLOUD))
    if downloaded is not None:
        lemonade.models.append(
            {"id": gone, "recipe": "llamacpp", "downloaded": downloaded, "labels": []}
        )

    body = _active(client)

    assert body["model"] == gone
    assert body["place"] == "local"
    assert body["downloaded"] is False
    assert body["restore"]["status"] == "failed"


def test_a_server_that_is_not_ready_leaves_the_apps_model_alone(client, db, lemonade):
    _picked_elsewhere(db, LOST, "nimbus")
    lemonade.down = True

    assert _active(client)["restore"]["status"] == "pending"

    assert db.get_setting("custom_model") == OTHER_CLOUD
    assert db.get_setting(PICKED_MODEL_SETTING) == OTHER_CLOUD


def test_an_unanswered_key_store_leaves_the_apps_model_alone(client, db, monkeypatch):
    from gaia.connectors.credential_wait import CredentialStoreWaiting

    _picked_elsewhere(db, LOST, "nimbus")

    def waiting(_model):
        raise CredentialStoreWaiting("the OS has not answered")

    monkeypatch.setattr(providers, "_check_model_available", waiting)

    assert _active(client)["restore"]["status"] == "pending"
    assert db.get_setting("custom_model") == OTHER_CLOUD


def test_local_only_leaves_the_apps_model_alone(client, db, tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
    _picked_elsewhere(db, LOST, "nimbus", app=QWEN)
    local_only.set_policy("local_ai_only")

    body = _active(client)

    assert body["restore"]["reason_code"] == "local_only"
    assert body["model"] == QWEN == db.get_setting("custom_model")


def test_a_custom_model_id_keeps_the_pick_it_goes_back_to(client, db):
    _picked_elsewhere(db, LOST, "nimbus", app=DEFAULT_MODEL_NAME)
    db.set_setting(PICKED_MODEL_SETTING, QWEN)

    assert _active(client)["model"] == LOST

    assert db.get_setting(PICKED_MODEL_SETTING) == QWEN


def test_picking_a_model_clears_a_lost_newest_pick(client, db):
    _picked_elsewhere(db, LOST, "nimbus")
    assert _active(client)["lost"] is not None

    assert client.post("/api/providers/select", json={"model": QWEN}).status_code == 200

    body = _active(client)
    assert (body["model"], body["lost"]) == (QWEN, None)
    assert body["restore"]["status"] == "none"


def test_a_lost_newest_pick_runs_again_once_its_provider_is_back(client, db, lemonade):
    _picked_elsewhere(db, LOST, "nimbus")
    assert _active(client)["model"] == LOST
    lemonade.models.append(_cloud(LOST))

    body = _active(client)

    assert (body["model"], body["lost"]) == (LOST, None)
    assert body["restore"] == {"status": "restored", "message": None}


def test_a_model_picked_during_the_check_is_not_overwritten(client, db, monkeypatch):
    _picked_elsewhere(db, LOST, "nimbus")

    def picked_meanwhile(_model):
        _saved(db, QWEN, "local")
        return providers._PROVIDER_GONE

    monkeypatch.setattr(providers, "_check_model_available", picked_meanwhile)

    body = _active(client)

    assert body["model"] == QWEN
    assert body["restore"] == {"status": "pending", "message": None}
    assert db.get_setting(PICKED_MODEL_SETTING) == QWEN
