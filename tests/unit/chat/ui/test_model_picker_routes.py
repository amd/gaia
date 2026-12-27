# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Routes behind the Agent UI's model picker and the sidebar's live model status.

Covers the active model a new chat starts on (#4823), the local model list's
state, device, fit and speed (#5209, #5214), the context-size choice (#5213),
and the status popover with its Restart button. Lemonade answers from recorded
``/health``, ``/system-info`` and ``/models`` bodies.
"""

import json
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia import config as config_mod
from gaia.llm import lemonade_choice
from gaia.llm.gpu_memory import GB_PER_GIB
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME, LARGE_DEFAULT_MODEL_NAME
from gaia.ui import warmup
from gaia.ui.database import ChatDatabase
from gaia.ui.routers import providers

BASE = "http://127.0.0.1:13305/api/v1"

HALO_INFO = {
    "Physical Memory": "128.00 GB",
    "devices": {
        "amd_igpu": {
            "name": "AMD Radeon 8060S",
            "available": True,
            "vram_gb": 96,
            "virtual_mem_gb": 16,
        }
    },
    "recipes": {
        "llamacpp": {
            "default_backend": "vulkan",
            "backends": {"vulkan": {"state": "installed"}},
        },
        "flm": {"backends": {"npu": {"state": "unsupported", "message": "No NPU"}}},
    },
}


def _entry(name, ctx=131072, device="gpu", status="ready"):
    return {
        "model_name": name,
        "recipe": "llamacpp",
        "device": device,
        "type": "llm",
        "status": status,
        "recipe_options": {"ctx_size": ctx, "llamacpp_backend": "vulkan"},
    }


class Lemonade:
    """Answers the three reads the routes make; ``down`` refuses every call."""

    def __init__(self):
        self.down = False
        self.owner = "gaia"
        #: Saved "Use mine": the one test GAIA's chat path uses to leave a server alone.
        self.users_server = False
        self.loaded = []
        self.models = [
            {
                "id": DEFAULT_MODEL_NAME,
                "recipe": "llamacpp",
                "downloaded": True,
                "size": 5.56,
                "labels": ["chat"],
            },
            {
                "id": LARGE_DEFAULT_MODEL_NAME,
                "recipe": "llamacpp",
                "downloaded": False,
                "size": 34.59,
                "labels": ["chat"],
            },
            {
                "id": "gemma4-it-e2b-FLM",
                "recipe": "flm",
                "downloaded": True,
                "size": 3.0,
                "labels": ["chat", "audio"],
            },
        ]

    def __call__(self, method, path, payload=None, **_kwargs):
        if self.down:
            raise providers.ProviderError(
                "The local model server is not reachable.", 503
            )
        if path == "health":
            return 200, {"all_models_loaded": self.loaded}
        if path == "system-info":
            return 200, HALO_INFO
        if path == "models?show_all=true":
            return 200, {"data": self.models}
        raise AssertionError(f"unexpected Lemonade call {method} {path}")


@pytest.fixture
def lemonade(monkeypatch):
    fake = Lemonade()
    monkeypatch.setattr(providers, "_lemonade", fake)
    monkeypatch.setattr(providers, "_base_url", lambda: BASE)
    monkeypatch.setattr(providers, "_server_owner", lambda base: fake.owner)
    monkeypatch.setattr(
        lemonade_choice, "is_users_server", lambda url: fake.users_server
    )
    return fake


@pytest.fixture(autouse=True)
def _fresh_restore():
    providers.reset_restore_state()
    yield
    providers.reset_restore_state()


@pytest.fixture
def db():
    database = ChatDatabase(":memory:")
    yield database
    database.close()


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(providers.router)
    app.state.db = db
    return TestClient(app, headers={"X-Gaia-UI": "1"})


def _write_config(data):
    config_mod.GAIA_CONFIG_FILE.write_text(json.dumps(data), encoding="utf-8")


# ── #4823: the active model is the one a new chat starts on ───────────────


def test_active_names_the_configured_default_not_gemma(client, lemonade):
    _write_config({"default_model": "Qwen3-4B-GGUF"})
    body = client.get("/api/providers/active").json()
    assert body["model"] == "Qwen3-4B-GGUF"
    assert body["is_default"] is True
    assert body["display_name"] == "Qwen3 4B"


@pytest.mark.parametrize(
    "default,expected",
    [
        # `gaia init` on a 64 GB+ Strix Halo records the large default.
        (LARGE_DEFAULT_MODEL_NAME, LARGE_DEFAULT_MODEL_NAME),
        # Smaller PCs leave default_model unset and run Gemma.
        (None, DEFAULT_MODEL_NAME),
    ],
)
def test_new_chat_model_per_hardware_tier(client, lemonade, default, expected):
    _write_config({"default_model": default} if default else {})
    body = client.get("/api/providers/active").json()
    assert body["model"] == expected


def test_active_default_not_downloaded_is_offered_for_download(client, lemonade):
    _write_config({"default_model": LARGE_DEFAULT_MODEL_NAME})
    body = client.get("/api/providers/active").json()
    assert body["model"] == LARGE_DEFAULT_MODEL_NAME
    assert body["downloaded"] is False


def test_active_downloaded_is_unknown_while_the_server_starts(client, lemonade):
    lemonade.down = True
    assert client.get("/api/providers/active").json()["downloaded"] is None


def test_active_with_a_corrupt_config_names_no_model(client, lemonade):
    config_mod.GAIA_CONFIG_FILE.write_text("{nope", encoding="utf-8")
    body = client.get("/api/providers/active").json()
    assert body["model"] is None
    assert "not valid JSON" in body["config_error"]


# ── #5209 / #5214: the local model list ───────────────────────────────────


def test_local_list_reports_state_device_fit_and_speed(client, lemonade, db):
    lemonade.loaded = [_entry(DEFAULT_MODEL_NAME, ctx=65536)]
    session = db.create_session(title="t")
    db.upsert_message(
        session["id"],
        None,
        "assistant",
        "hi",
        inference_stats={
            "tokens_per_second": 38.0,
            "measured_model": DEFAULT_MODEL_NAME,
        },
    )
    body = client.get("/api/providers/local/models").json()
    by_id = {m["id"]: m for m in body["models"]}
    gemma = by_id[DEFAULT_MODEL_NAME]
    assert gemma["state"] == "loaded"
    assert gemma["placement"]["label"] == "GPU · Vulkan"
    assert gemma["placement"]["source"] == "reported"
    assert gemma["fits"] is True
    assert gemma["size_gb"] == 6.0
    assert gemma["tokens_per_second"] == 38.0
    assert gemma["display_name"] == "Gemma 4 E4B"
    # The large default is offered even before it is downloaded.
    assert by_id[LARGE_DEFAULT_MODEL_NAME]["state"] == "not_downloaded"
    assert by_id[LARGE_DEFAULT_MODEL_NAME]["available"] is True
    assert body["memory_source"] == "AMD iGPU"
    # 96 + 16 GiB from Lemonade, in the decimal GB the GPU memory pane uses.
    assert body["memory_gb"] == round(112 * GB_PER_GIB, 1)


def test_a_model_shows_the_size_setup_shows(client, lemonade):
    """Lemonade lists Qwen4 at 34.59 (GiB); setup says 37.1 GB, and so must the picker."""
    lemonade.models[1]["downloaded"] = True
    lemonade.models.append(
        {
            "id": "Unknown-To-Gaia-GGUF",
            "recipe": "llamacpp",
            "downloaded": True,
            "size": 4.2,
            "labels": ["chat"],
        }
    )
    by_id = {m["id"]: m for m in providers._list_models(providers.LOCAL)}
    assert by_id[LARGE_DEFAULT_MODEL_NAME]["size_gb"] == 37.1
    assert by_id["Unknown-To-Gaia-GGUF"]["size_gb"] == 4.2
    body = client.get("/api/providers/local/models").json()
    shown = {m["id"]: m["size_gb"] for m in body["models"]}
    assert shown[LARGE_DEFAULT_MODEL_NAME] == 37.1
    assert shown["Unknown-To-Gaia-GGUF"] == 4.2


def test_cloud_list_is_unchanged(client, lemonade):
    lemonade.models.append(
        {"id": "fireworks.glm", "recipe": "cloud", "labels": ["chat"]}
    )
    models = client.get("/api/providers/fireworks/models").json()["models"]
    assert [m["id"] for m in models] == ["fireworks.glm"]
    assert "placement" not in models[0]


# ── #5213: context size ───────────────────────────────────────────────────


def test_context_options_and_automatic(client, lemonade):
    body = client.get(
        "/api/providers/local/context", params={"model": LARGE_DEFAULT_MODEL_NAME}
    ).json()
    assert body["options"][-1] == body["max_fit"]
    assert body["chosen"] is None
    assert body["automatic"] == body["max_fit"]


def _join_restart():
    for t in threading.enumerate():
        if t.name == "gaia-model-restart":
            t.join(5)


@pytest.fixture
def jobs(monkeypatch):
    """Record reloads instead of loading; release the lock as the real job does."""
    calls = []

    def job(model, up):
        calls.append((model, up))
        providers._restart_lock.release()  # pylint: disable=protected-access

    monkeypatch.setattr(providers, "_restart_job", job)
    return calls


def test_choosing_a_size_persists_and_reloads_through_gaia(client, lemonade, jobs):
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=262144)]
    resp = client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": 131072},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["chosen"] == 131072
    assert body["reload"] == {"started": True, "reason": None}
    _join_restart()
    # The checked load path resolves the saved size; nothing posts /load directly.
    assert jobs == [(LARGE_DEFAULT_MODEL_NAME, True)]
    saved = json.loads(config_mod.GAIA_CONFIG_FILE.read_text(encoding="utf-8"))
    assert saved["context_sizes"] == {LARGE_DEFAULT_MODEL_NAME: 131072}


@pytest.fixture
def loads(monkeypatch):
    """Record the real restart job's load call instead of loading."""
    from gaia.llm import lemonade_client

    calls = []
    monkeypatch.setattr(
        lemonade_client.LemonadeClient, "__init__", lambda self, **k: None
    )
    monkeypatch.setattr(
        lemonade_client.LemonadeClient,
        "_ensure_model_loaded",
        lambda self, model, auto_download=True, **kw: calls.append((model, kw)),
    )
    return calls


@pytest.mark.parametrize("ctx_size", [None, 131072])
def test_a_settings_pick_reloads_past_the_window_already_loaded(
    client, lemonade, loads, ctx_size
):
    """Automatic or a size chosen over a smaller loaded window must grow it (#10271)."""
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=65536)]
    body = client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": ctx_size},
    ).json()
    assert body["reload"] == {"started": True, "reason": None}
    _join_restart()
    assert loads == [(LARGE_DEFAULT_MODEL_NAME, {"force": True, "resize": True})]


def test_the_automatic_size_shown_is_the_size_a_settings_reload_loads(
    client, lemonade, monkeypatch
):
    from gaia.llm import lemonade_client as lc

    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=65536)]
    monkeypatch.setattr(
        lc.LemonadeClient,
        "get_system_info",
        lambda self, verbose=False, timeout=None: HALO_INFO,
    )
    monkeypatch.setattr(
        lc.LemonadeClient,
        "health_check",
        lambda self, timeout=None: {"all_models_loaded": lemonade.loaded},
    )
    monkeypatch.setattr(lc, "_CAPACITY_CACHE", {})
    shown = client.get(
        "/api/providers/local/context", params={"model": LARGE_DEFAULT_MODEL_NAME}
    ).json()["automatic"]
    assert shown > 65536
    loaded = lc.resolve_ctx_size(
        LARGE_DEFAULT_MODEL_NAME, base_url=BASE, keep_resident=False
    )
    assert loaded == shown


def test_a_size_change_never_reloads_mid_reply(client, lemonade, jobs):
    lemonade.loaded = [
        {**_entry(LARGE_DEFAULT_MODEL_NAME, ctx=262144), "is_busy": True}
    ]
    body = client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": 131072},
    ).json()
    assert body["reload"] == {"started": False, "reason": "busy"}
    assert jobs == []


def test_a_size_chosen_mid_reply_applies_once_the_reply_ends(client, lemonade, jobs):
    """A smaller window was otherwise never applied: turns only reload to grow."""
    lemonade.loaded = [
        {**_entry(LARGE_DEFAULT_MODEL_NAME, ctx=262144), "is_busy": True}
    ]
    client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": 131072},
    )
    assert providers.apply_pending_context_reload() == [], "still answering"

    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=262144)]
    assert providers.apply_pending_context_reload() == [LARGE_DEFAULT_MODEL_NAME]
    _join_restart()
    assert jobs == [(LARGE_DEFAULT_MODEL_NAME, True)]
    assert providers.apply_pending_context_reload() == [], "applied once"


def test_a_queued_size_is_dropped_once_gaia_uses_the_users_server(
    client, lemonade, jobs
):
    lemonade.loaded = [
        {**_entry(LARGE_DEFAULT_MODEL_NAME, ctx=262144), "is_busy": True}
    ]
    client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": 131072},
    )
    lemonade.users_server = True
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=262144)]
    assert providers.apply_pending_context_reload() == []
    lemonade.users_server = False
    assert providers.apply_pending_context_reload() == [], "dropped, not kept"
    assert jobs == []


def test_a_size_change_waits_for_the_new_chat_warm_up(
    client, lemonade, jobs, monkeypatch
):
    """Restart and a size change agree: neither reloads under a warm-up."""
    monkeypatch.setattr(warmup, "warm_up_status", lambda: {"state": warmup.WARMING})
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=262144)]
    body = client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": 131072},
    ).json()
    assert body["reload"] == {"started": False, "reason": "warm_up"}
    assert jobs == []


def test_a_size_chosen_while_the_warm_up_loads_the_model_applies_after_it(
    client, lemonade, jobs, monkeypatch
):
    """The first load lists no model yet; the size used to be saved and never applied."""
    monkeypatch.setattr(warmup, "warm_up_status", lambda: {"state": warmup.WARMING})
    lemonade.loaded = []
    body = client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": 131072},
    ).json()
    assert body["reload"] == {"started": False, "reason": "warm_up"}
    assert jobs == []

    monkeypatch.setattr(warmup, "warm_up_status", lambda: {"state": warmup.READY})
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=262144)]
    assert providers.apply_pending_context_reload() == [LARGE_DEFAULT_MODEL_NAME]
    _join_restart()
    assert jobs == [(LARGE_DEFAULT_MODEL_NAME, True)]


def test_a_size_chosen_during_the_boot_preload_applies_after_it(
    client, lemonade, jobs, monkeypatch
):
    """The boot preload runs before the warm-up, holding the load lock."""
    from gaia.ui import _chat_helpers

    lemonade.loaded = []
    with _chat_helpers.model_load_lock:
        body = client.put(
            "/api/providers/local/context",
            json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": 131072},
        ).json()
    assert body["reload"] == {"started": False, "reason": "warm_up"}

    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=262144)]
    assert providers.apply_pending_context_reload() == [LARGE_DEFAULT_MODEL_NAME]
    _join_restart()
    assert jobs == [(LARGE_DEFAULT_MODEL_NAME, True)]


def test_a_size_chosen_while_a_turn_loads_the_model_applies_after_it(
    client, lemonade, jobs, monkeypatch
):
    from gaia.ui import _chat_helpers

    monkeypatch.setitem(_chat_helpers._active_sse_handlers, "s1", object())
    lemonade.loaded = []
    body = client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": 131072},
    ).json()
    assert body["reload"] == {"started": False, "reason": "busy"}

    _chat_helpers._active_sse_handlers.pop("s1")
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=262144)]
    assert providers.apply_pending_context_reload() == [LARGE_DEFAULT_MODEL_NAME]
    _join_restart()
    assert jobs == [(LARGE_DEFAULT_MODEL_NAME, True)]


@pytest.mark.parametrize("ctx_size", [131072, None])
def test_no_reload_when_the_model_is_already_at_that_size(
    client, lemonade, jobs, ctx_size
):
    """Picking the size already loaded, including Automatic, never stalls chat."""
    span = client.get(
        "/api/providers/local/context", params={"model": LARGE_DEFAULT_MODEL_NAME}
    ).json()
    loaded = ctx_size or span["automatic"]
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=loaded)]
    body = client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": ctx_size},
    ).json()
    assert body["reload"] == {"started": False, "reason": "already_loaded"}
    assert jobs == []


def test_automatic_clears_the_choice(client, lemonade):
    _write_config({"context_sizes": {LARGE_DEFAULT_MODEL_NAME: 131072}})
    body = client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": None},
    ).json()
    assert body["chosen"] is None
    assert body["reload"] is None  # not loaded


def test_a_size_above_the_fit_is_refused(client, lemonade):
    resp = client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": 2097152},
    )
    assert resp.status_code == 422
    assert "not offered" in resp.json()["detail"]


@pytest.mark.parametrize(
    "model,automatic",
    [("Qwen3-30B-A3B-Instruct-2507-GGUF", 65536), ("Llama-3B-FLM", 32768)],
)
def test_an_unsized_model_offers_only_automatic_at_its_flat_window(
    client, lemonade, model, automatic
):
    body = client.get("/api/providers/local/context", params={"model": model}).json()
    assert body["options"] == []
    assert body["automatic"] == automatic
    assert "keeps the automatic size" in body["note"]


UNREGISTERED = "Unlisted-Dense-30B-GGUF"


@pytest.fixture
def unregistered(lemonade):
    lemonade.models.append(
        {
            "id": UNREGISTERED,
            "recipe": "llamacpp",
            "downloaded": True,
            "size": 19.9,
            "labels": ["chat"],
            "max_context_window": 131072,
        }
    )
    return lemonade


def test_an_unregistered_model_offers_32k_up_to_its_trained_window(
    client, unregistered
):
    body = client.get(
        "/api/providers/local/context", params={"model": UNREGISTERED}
    ).json()
    assert body["options"] == [32768, 65536, 131072]
    assert body["automatic"] == 65536
    assert "can't check these fit" in body["note"]


def test_an_unregistered_model_saves_a_chosen_size(client, unregistered):
    resp = client.put(
        "/api/providers/local/context",
        json={"model": UNREGISTERED, "ctx_size": 131072},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["chosen"] == 131072
    saved = json.loads(config_mod.GAIA_CONFIG_FILE.read_text(encoding="utf-8"))
    assert saved["context_sizes"] == {UNREGISTERED: 131072}


@pytest.mark.parametrize("ctx_size", [16384, 262144])
def test_an_unregistered_model_refuses_sizes_outside_its_range(
    client, unregistered, ctx_size
):
    resp = client.put(
        "/api/providers/local/context",
        json={"model": UNREGISTERED, "ctx_size": ctx_size},
    )
    assert resp.status_code == 422
    assert "not offered" in resp.json()["detail"]


@pytest.mark.parametrize("window", [None, 0, -1, True, "131072", 131072.0])
def test_an_unregistered_model_with_no_usable_trained_window_keeps_automatic(
    client, unregistered, window
):
    unregistered.models[-1]["max_context_window"] = window
    body = client.get(
        "/api/providers/local/context", params={"model": UNREGISTERED}
    ).json()
    assert body["options"] == []
    assert "keeps the automatic size" in body["note"]


def test_an_unregistered_model_trained_below_32k_keeps_automatic(client, unregistered):
    unregistered.models[-1]["max_context_window"] = 16384
    body = client.get(
        "/api/providers/local/context", params={"model": UNREGISTERED}
    ).json()
    assert body["options"] == []


@pytest.mark.parametrize("method", ["get", "put"])
def test_a_catalog_error_fails_the_context_view_loudly(
    client, unregistered, monkeypatch, method
):
    def failing(m, path, payload=None, **_kwargs):
        if path == "models?show_all=true":
            return 500, {}
        return unregistered(m, path, payload)

    monkeypatch.setattr(providers, "_lemonade", failing)
    if method == "get":
        resp = client.get(
            "/api/providers/local/context", params={"model": UNREGISTERED}
        )
    else:
        resp = client.put(
            "/api/providers/local/context",
            json={"model": UNREGISTERED, "ctx_size": 65536},
        )
    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert "HTTP 500" in detail and UNREGISTERED in detail
    if config_mod.GAIA_CONFIG_FILE.exists():
        assert UNREGISTERED not in config_mod.GAIA_CONFIG_FILE.read_text(
            encoding="utf-8"
        )


def test_a_registered_model_never_reads_the_catalog_for_its_window(
    client, lemonade, monkeypatch
):
    def no_catalog(m, path, payload=None, **_kwargs):
        assert path != "models?show_all=true", "a registered model needs no catalog"
        return lemonade(m, path, payload)

    monkeypatch.setattr(providers, "_lemonade", no_catalog)
    resp = client.get(
        "/api/providers/local/context", params={"model": DEFAULT_MODEL_NAME}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["options"]


def test_cloud_models_have_no_context_choice(client, lemonade):
    resp = client.get("/api/providers/local/context", params={"model": "fireworks.glm"})
    assert resp.status_code == 422


# ── The sidebar popover's live status ─────────────────────────────────────


def test_status_loaded(client, lemonade):
    lemonade.loaded = [_entry(DEFAULT_MODEL_NAME, ctx=65536)]
    body = client.get("/api/providers/local/status").json()
    assert body["state"] == "loaded"
    assert body["display_name"] == "Gemma 4 E4B"
    assert body["placement"]["label"] == "GPU · Vulkan"
    assert body["ctx_size"] == 65536
    assert body["memory"]["total_gb"] == 112.0
    assert body["memory"]["model_gb"] > 5
    assert body["error_cause"] is None


def test_status_stopped(client, lemonade):
    lemonade.down = True
    body = client.get("/api/providers/local/status").json()
    assert body["state"] == "stopped"
    assert body["error"].startswith(f"The model server isn't answering at {BASE}.")
    assert "not reachable" in body["error_detail"]
    assert body["error_cause"] == "model_server_down"


def test_status_names_no_cause_for_another_failure(client, lemonade, monkeypatch):
    """Only the server not answering is worded by the UI; the rest keep their text."""

    def refuse(method, path, payload=None, **_kwargs):
        raise providers.ProviderError("Lemonade answered /health with HTTP 404.", 502)

    monkeypatch.setattr(providers, "_lemonade", refuse)
    body = client.get("/api/providers/local/status").json()
    assert body["state"] == "stopped"
    assert body["error"] == "Lemonade answered /health with HTTP 404."
    assert body["error_cause"] is None


def test_status_idle_and_warming(client, lemonade, monkeypatch):
    assert client.get("/api/providers/local/status").json()["state"] == "idle"
    monkeypatch.setattr(warmup, "warm_up_status", lambda: {"state": warmup.WARMING})
    assert client.get("/api/providers/local/status").json()["state"] == "warming"
    lemonade.loaded = [_entry(DEFAULT_MODEL_NAME, status="loading")]
    monkeypatch.setattr(warmup, "warm_up_status", lambda: {"state": warmup.IDLE})
    assert client.get("/api/providers/local/status").json()["state"] == "warming"


def test_status_answering_model_is_loaded_and_busy(client, lemonade):
    """Lemonade reports "in_use" while the loaded model answers another request."""
    entry = {
        **_entry("Qwen3-30B-A3B-Instruct-2507-GGUF", status="in_use"),
        "is_busy": True,
    }
    lemonade.loaded = [entry]
    lemonade.models.append(
        {
            "id": entry["model_name"],
            "recipe": "llamacpp",
            "downloaded": True,
            "size": 16.2,
            "labels": ["chat"],
        }
    )
    body = client.get("/api/providers/local/status").json()
    assert (body["state"], body["busy"]) == ("loaded", True)
    # Not in GAIA's model table: estimated from Lemonade's size.
    assert body["memory"]["model_gb"] == pytest.approx(16.2 * 1.05 + 1.0, abs=0.1)


def test_status_sizes_a_custom_model_listed_without_its_namespace(client, lemonade):
    """Lemonade lists a registered ``user.X`` as ``X``; the size must still match."""
    lemonade.loaded = [_entry("user.Custom-Chat-GGUF")]
    lemonade.models.append(
        {
            "id": "Custom-Chat-GGUF",
            "recipe": "llamacpp",
            "downloaded": True,
            "size": 16.2,
            "labels": ["chat"],
        }
    )
    body = client.get("/api/providers/local/status").json()
    assert body["memory"]["model_gb"] == pytest.approx(16.2 * 1.05 + 1.0, abs=0.1)


def test_status_needs_the_ui_header(client, lemonade):
    resp = client.get("/api/providers/local/status", headers={"X-Gaia-UI": ""})
    assert resp.status_code == 403


def test_restart_reloads_the_loaded_model(client, lemonade, jobs):
    lemonade.loaded = [_entry(DEFAULT_MODEL_NAME)]
    resp = client.post("/api/providers/local/restart")
    assert resp.status_code == 202
    assert resp.json()["starting_server"] is False
    _join_restart()
    assert jobs == [(DEFAULT_MODEL_NAME, True)]


def test_restart_starts_a_stopped_server_with_the_active_model(client, lemonade, jobs):
    lemonade.down = True
    resp = client.post("/api/providers/local/restart")
    assert resp.status_code == 202
    _join_restart()
    assert jobs == [(DEFAULT_MODEL_NAME, False)]


def test_restart_starts_a_stopped_server_for_a_cloud_model(client, db, lemonade, jobs):
    """Cloud models go through the local server, so a stopped one needs starting."""
    db.set_setting("custom_model", "fireworks.glm")
    lemonade.down = True
    resp = client.post("/api/providers/local/restart")
    assert resp.status_code == 202
    assert resp.json()["starting_server"] is True
    _join_restart()
    assert jobs == [("fireworks.glm", False)]


def test_restart_of_a_running_server_for_a_cloud_model_is_refused(
    client, db, lemonade, jobs
):
    db.set_setting("custom_model", "fireworks.glm")
    resp = client.post("/api/providers/local/restart")
    assert resp.status_code == 422
    assert jobs == []


def test_restart_refuses_while_the_model_answers(client, lemonade, jobs):
    lemonade.loaded = [{**_entry(DEFAULT_MODEL_NAME), "is_busy": True}]
    resp = client.post("/api/providers/local/restart")
    assert resp.status_code == 409
    assert resp.json()["detail"] == (
        "The model is answering a request. Restart it once that finishes."
    )
    assert jobs == []
    status = client.get("/api/providers/local/status").json()
    assert (status["busy"], status["busy_reason"]) == (True, "request")


def test_warm_up_is_reported_as_getting_ready_not_answering(
    client, lemonade, jobs, monkeypatch
):
    """The new-chat warm-up keeps the model busy while no chat is running."""
    monkeypatch.setattr(warmup, "warm_up_status", lambda: {"state": warmup.WARMING})
    lemonade.loaded = [{**_entry(DEFAULT_MODEL_NAME), "is_busy": True}]
    status = client.get("/api/providers/local/status").json()
    assert (status["state"], status["busy_reason"]) == ("warming", "warm_up")
    resp = client.post("/api/providers/local/restart")
    assert resp.status_code == 409
    assert "getting the model ready" in resp.json()["detail"]
    assert "answering" not in resp.json()["detail"]
    assert jobs == []


def test_restart_waits_for_a_warm_up_that_has_not_loaded_a_model_yet(
    client, lemonade, jobs, monkeypatch
):
    """The warm-up's first load lists nothing yet; a forced reload would race it."""
    monkeypatch.setattr(warmup, "warm_up_status", lambda: {"state": warmup.WARMING})
    lemonade.loaded = []
    status = client.get("/api/providers/local/status").json()
    assert (status["state"], status["busy"], status["busy_reason"]) == (
        "warming",
        True,
        "warm_up",
    )
    resp = client.post("/api/providers/local/restart")
    assert resp.status_code == 409
    assert "getting the model ready" in resp.json()["detail"]
    assert jobs == []


def test_restart_with_nothing_loaded_and_no_warm_up_goes_ahead(
    client, lemonade, jobs, monkeypatch
):
    monkeypatch.setattr(warmup, "warm_up_status", lambda: {"state": warmup.READY})
    lemonade.loaded = []
    status = client.get("/api/providers/local/status").json()
    assert (status["state"], status["busy"], status["busy_reason"]) == (
        "idle",
        False,
        None,
    )
    resp = client.post("/api/providers/local/restart")
    assert resp.status_code == 202
    _join_restart()
    assert jobs == [(DEFAULT_MODEL_NAME, True)]


def test_users_server_reloads_after_confirm_once_the_warm_up_ends(
    client, lemonade, jobs, monkeypatch
):
    lemonade.owner = "user"
    lemonade.loaded = [_entry(DEFAULT_MODEL_NAME)]
    monkeypatch.setattr(warmup, "warm_up_status", lambda: {"state": warmup.READY})
    assert client.post("/api/providers/local/restart").status_code == 409
    resp = client.post("/api/providers/local/restart", json={"confirm": True})
    assert resp.status_code == 202
    _join_restart()
    assert jobs == [(DEFAULT_MODEL_NAME, True)]


def test_a_second_restart_while_one_runs_is_409(client, lemonade):
    lemonade.loaded = [_entry(DEFAULT_MODEL_NAME)]
    assert providers._restart_lock.acquire(
        blocking=False
    )  # pylint: disable=protected-access
    try:
        assert client.post("/api/providers/local/restart").status_code == 409
    finally:
        providers._restart_lock.release()  # pylint: disable=protected-access


def test_restart_failure_is_shown_in_status(client, lemonade, monkeypatch):
    from gaia.llm import lemonade_client

    def boom(self, model, auto_download=True, *, force=False, resize=False):
        raise lemonade_client.LemonadeClientError("out of memory")

    monkeypatch.setattr(lemonade_client.LemonadeClient, "_ensure_model_loaded", boom)
    monkeypatch.setattr(
        lemonade_client.LemonadeClient, "__init__", lambda self, **k: None
    )
    # pylint: disable=protected-access
    assert providers._restart_lock.acquire(blocking=False)
    providers._restart_job(DEFAULT_MODEL_NAME, True)
    assert not providers._restart_lock.locked()
    body = client.get("/api/providers/local/status").json()
    assert "out of memory" in body["restart_error"]


@pytest.mark.parametrize("started", [False, True])
def test_a_server_that_does_not_start_is_a_restart_error(
    client, lemonade, monkeypatch, started
):
    from gaia.llm.lemonade_manager import LemonadeManager

    monkeypatch.setattr(
        LemonadeManager, "ensure_ready", classmethod(lambda cls, **k: started)
    )
    monkeypatch.setattr(providers, "_restart_error", None)
    # pylint: disable=protected-access
    assert providers._restart_lock.acquire(blocking=False)
    providers._restart_job(DEFAULT_MODEL_NAME, False)
    assert not providers._restart_lock.locked()
    if started:
        assert providers._restart_error is None
    else:
        assert "did not start" in providers._restart_error
        assert "gaia.log" in providers._restart_error
        lemonade.down = True
        body = client.get("/api/providers/local/status").json()
        assert "did not start" in body["restart_error"]


def test_a_restart_of_a_stopped_server_re_measures_the_window(
    client, lemonade, monkeypatch
):
    from gaia.llm import lemonade_client
    from gaia.llm.lemonade_manager import LemonadeManager

    url = lemonade_client.resolve_lemonade_base_url().rstrip("/")
    model_id = lemonade_client.find_model_requirement(DEFAULT_MODEL_NAME).model_id
    monkeypatch.setitem(
        lemonade_client._FITTED_CTX_CACHE,  # pylint: disable=protected-access
        (url, model_id, 131072),
        65536,
    )
    seen = []

    def ensure_ready(cls, **_):
        seen.append(dict(lemonade_client._FITTED_CTX_CACHE))
        return True

    # pylint: disable=protected-access
    monkeypatch.setattr(LemonadeManager, "ensure_ready", classmethod(ensure_ready))
    assert providers._restart_lock.acquire(blocking=False)
    providers._restart_job(DEFAULT_MODEL_NAME, False)
    assert seen == [{}]


def test_a_cloud_model_size_change_is_refused_before_anything_is_saved(
    client, lemonade
):
    lemonade.models.append(
        {"id": "fireworks.glm", "recipe": "cloud", "labels": ["chat"]}
    )
    _write_config({"context_sizes": {LARGE_DEFAULT_MODEL_NAME: 131072}})
    before = config_mod.GAIA_CONFIG_FILE.read_text(encoding="utf-8")
    for ctx in (None, 65536):
        resp = client.put(
            "/api/providers/local/context",
            json={"model": "fireworks.glm", "ctx_size": ctx},
        )
        assert resp.status_code == 422
        assert "provider's context size" in resp.json()["detail"]
    assert config_mod.GAIA_CONFIG_FILE.read_text(encoding="utf-8") == before


def test_a_cloud_entry_is_never_the_local_model(client, lemonade):
    lemonade.loaded = [{**_entry("fireworks.glm"), "recipe": "cloud"}]
    assert client.get("/api/providers/local/status").json()["state"] == "idle"


def test_corrupt_config_is_reported_not_a_500(client, lemonade):
    lemonade.loaded = [_entry(DEFAULT_MODEL_NAME)]
    config_mod.GAIA_CONFIG_FILE.write_text("{nope", encoding="utf-8")
    status = client.get("/api/providers/local/status")
    assert status.status_code == 200
    assert "not valid JSON" in status.json()["error"]
    models = client.get("/api/providers/local/models")
    assert models.status_code == 500
    assert "not valid JSON" in models.json()["detail"]


def test_active_survives_a_lemonade_error(client, lemonade, monkeypatch):
    def broken(*_a, **_k):
        raise providers.ProviderError("Lemonade answered /models with HTTP 500.", 502)

    monkeypatch.setattr(providers, "_list_models", broken)
    resp = client.get("/api/providers/active")
    assert resp.status_code == 200
    assert resp.json()["downloaded"] is None


# ── #5253: the user's own Lemonade, and figures that add up ───────────────


def test_restart_on_the_users_server_asks_first(client, lemonade, jobs):
    lemonade.owner = "user"
    lemonade.loaded = [_entry(DEFAULT_MODEL_NAME)]
    resp = client.post("/api/providers/local/restart")
    assert resp.status_code == 409
    assert "on your Lemonade" in resp.json()["detail"]
    assert "Other apps using it are interrupted" in resp.json()["detail"]
    assert jobs == []
    resp = client.post("/api/providers/local/restart", json={"confirm": True})
    assert resp.status_code == 202
    _join_restart()
    assert jobs == [(DEFAULT_MODEL_NAME, True)]


@pytest.mark.parametrize("owner", ["user", "remote"])
def test_gaia_never_starts_a_server_it_does_not_run(client, lemonade, jobs, owner):
    lemonade.owner = owner
    lemonade.down = True
    resp = client.post("/api/providers/local/restart", json={"confirm": True})
    assert resp.status_code == 409
    assert "doesn't start" in resp.json()["detail"]
    assert jobs == []
    status = client.get("/api/providers/local/status").json()
    assert status["owner"] == owner
    assert "start it yourself" in status["error"]


def test_a_size_change_never_reloads_the_users_server(client, lemonade, jobs):
    lemonade.owner = "user"
    lemonade.users_server = True
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=262144)]
    body = client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": 131072},
    ).json()
    assert body["reload"] == {"started": False, "reason": "not_gaias_server"}
    assert body["chosen"] == 131072
    assert jobs == []


def test_free_memory_never_exceeds_the_total(client, lemonade, monkeypatch):
    from gaia.llm import model_fit

    lemonade.loaded = [_entry(DEFAULT_MODEL_NAME, ctx=65536)]
    # Windows iGPU: the carve-out plus all free RAM, more than the GPU pool.
    monkeypatch.setattr(
        model_fit,
        "free_memory",
        lambda info, os_mem: model_fit.FreeMemory(197.5, 210.0),
    )
    memory = client.get("/api/providers/local/status").json()["memory"]
    assert memory["total_gb"] == 112.0
    assert memory["free_gb"] <= memory["total_gb"]
    # Used plus free adds up to the pool, as setup describes it.
    assert memory["free_gb"] == pytest.approx(
        memory["total_gb"] - memory["model_gb"], abs=0.11
    )


def test_active_says_where_a_new_chat_runs_before_any_chat(client, lemonade):
    body = client.get("/api/providers/active").json()
    assert body["inference_remote"] is False


@pytest.mark.parametrize("models", ["x", ["Unlisted-Dense-30B-GGUF"], None])
def test_a_malformed_model_list_names_itself_for_an_unregistered_model(
    client, lemonade, models
):
    lemonade.models = models
    get = client.get("/api/providers/local/context", params={"model": UNREGISTERED})
    put = client.put(
        "/api/providers/local/context",
        json={"model": UNREGISTERED, "ctx_size": 131072},
    )
    for resp in (get, put):
        assert resp.status_code == 502, resp.text
        assert "model list came back in an unexpected shape" in resp.json()["detail"]


@pytest.mark.parametrize("owner", ["user", "remote"])
def test_automatic_is_the_window_loaded_on_the_users_server(client, lemonade, owner):
    """#10221: Settings said Automatic (64K) while the user's server ran it at 1M."""
    lemonade.owner = owner
    lemonade.users_server = True
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=1048576)]
    body = client.get(
        "/api/providers/local/context", params={"model": LARGE_DEFAULT_MODEL_NAME}
    ).json()
    assert body["automatic"] == 1048576 == body["loaded_ctx"]


@pytest.mark.parametrize("owner", ["user", "remote"])
def test_automatic_is_gaias_window_where_gaia_reloads_anyway(client, lemonade, owner):
    """#10282: without "Use mine", chat reloads to GAIA's window on any server."""
    lemonade.owner = owner
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=32768)]
    body = client.get(
        "/api/providers/local/context", params={"model": LARGE_DEFAULT_MODEL_NAME}
    ).json()
    assert body["automatic"] == body["max_fit"] != 32768


def test_a_size_change_reloads_a_server_gaia_does_not_run_without_use_mine(
    client, lemonade, jobs, monkeypatch
):
    monkeypatch.setattr(warmup, "warm_up_status", lambda: {"state": warmup.READY})
    lemonade.owner = "remote"
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=262144)]
    body = client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": 131072},
    ).json()
    assert body["reload"] == {"started": True, "reason": None}
    _join_restart()
    assert jobs == [(LARGE_DEFAULT_MODEL_NAME, True)]


def test_automatic_on_gaias_own_server_stays_what_gaia_loads(client, lemonade):
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=32768)]
    body = client.get(
        "/api/providers/local/context", params={"model": LARGE_DEFAULT_MODEL_NAME}
    ).json()
    assert body["automatic"] == body["max_fit"] != 32768


def test_a_size_the_user_chose_is_not_replaced_by_the_loaded_one(client, lemonade):
    lemonade.owner = "user"
    lemonade.users_server = True
    lemonade.loaded = [_entry(LARGE_DEFAULT_MODEL_NAME, ctx=1048576)]
    client.put(
        "/api/providers/local/context",
        json={"model": LARGE_DEFAULT_MODEL_NAME, "ctx_size": 131072},
    )
    body = client.get(
        "/api/providers/local/context", params={"model": LARGE_DEFAULT_MODEL_NAME}
    ).json()
    assert body["chosen"] == 131072 and body["loaded_ctx"] == 1048576
