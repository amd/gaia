# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Settings › Abilities end to end on the Python side: API, daemon, model server, agent."""

import json
import sys

import pytest
from fastapi.testclient import TestClient

import gaia.config as config_mod
from gaia import harness_modes as hm
from gaia.config import GaiaConfig
from gaia.daemon.sidecars import fetch
from gaia.daemon.sidecars import manager as mgr
from gaia.daemon.sidecars.spec import builtin_specs
from gaia.llm import lemonade_client as lc
from gaia.ui.routers import harness as router
from gaia.ui.server import create_app


@pytest.fixture(autouse=True)
def _own_config_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
    # Each test is a fresh server process: nothing has recorded a launch yet.
    monkeypatch.setattr(router, "_launch_due", None)


def _relaunch(monkeypatch):
    """Stand in for a new server process: the launch is worked out again."""
    monkeypatch.setattr(router, "_launch_due", None)


@pytest.fixture
def stopped(monkeypatch):
    """Records sidecar stops and model unloads instead of doing them."""
    from gaia.ui.sidecar import daemon_client

    calls = {"stopped": [], "freed": []}
    monkeypatch.setattr(
        daemon_client, "stop_sidecar", lambda a: calls["stopped"].append(a)
    )
    monkeypatch.setattr(
        router, "_free", lambda kind, why, only=None: calls["freed"].append(kind) or []
    )
    # The model server has every text-only build registered.
    monkeypatch.setattr(router, "can_use_twin", lambda twin: None)
    return calls


#: The desktop app's own peer, so the local-PC guard on PUT lets it through.
LOCAL_PEER = ("127.0.0.1", 50000)


@pytest.fixture
def client(stopped):
    app = create_app(db_path=":memory:")
    return TestClient(app, client=LOCAL_PEER, headers={"X-Gaia-UI": "1"})


@pytest.mark.parametrize(
    "peer,extra",
    [
        (LOCAL_PEER, {"X-Forwarded-For": "203.0.113.7"}),
        (LOCAL_PEER, {"X-Forwarded-Host": "abc.ngrok-free.app"}),
        (LOCAL_PEER, {"X-Forwarded-Proto": "https"}),
        (LOCAL_PEER, {"X-Forwarded-For": "127.0.0.1"}),
        (("192.168.1.20", 50000), {}),
    ],
)
def test_features_change_only_from_this_pc(stopped, peer, extra):
    app = create_app(db_path=":memory:")
    before = hm.current()
    c = TestClient(app, client=peer, headers={"X-Gaia-UI": "1", **extra})
    r = c.put("/api/harness", json={"mode": "full", "overrides": {"web": True}})
    assert r.status_code == 403
    assert "PC running GAIA" in r.json()["detail"]
    after = hm.current()
    assert (after.mode, after.overrides) == (before.mode, before.overrides)
    assert stopped == {"stopped": [], "freed": []}
    # Reading what is on stays open, so a phone can still see it.
    assert c.get("/api/harness").status_code == 200


def _mode(client, mode, overrides=None):
    return client.put("/api/harness", json={"mode": mode, "overrides": overrides or {}})


# ---------------------------------------------------------------- the API


def test_a_new_install_on_a_large_pc_runs_everything(client):
    body = client.get("/api/harness").json()
    assert body["mode"] == "full" and all(body["parts"].values())
    assert body["auto"] is True and body["auto_reason"] == "ram"
    assert body["recommended"] == "full" and body["ram_gb"] == 64.0
    assert body["embedder_mb"] == hm.EMBEDDER_MB
    # No saved model: the agent runs the default one, and the page names it.
    assert body["chat_model"] == "Gemma 4 E4B (Multimodal)"
    assert body["image_reading_available"] is False
    assert body["overrides"] == {} and body["saved_mb"] == 0
    assert body["part_ids"] == list(hm.PARTS)
    assert body["harness"] == "gaiacpp"
    assert body["mode_saved_mb"]["light"] > body["mode_saved_mb"]["balanced"] > 0


def test_choosing_light_saves_it_and_restarts_the_agent(client, stopped):
    body = _mode(client, "light").json()
    assert body["mode"] == "light" and not body["parts"]["memory"]
    saved = json.loads(GaiaConfig.config_path().read_text(encoding="utf-8"))
    assert saved["harness_mode"] == "light" and saved["harness_parts"] == {}
    assert stopped["stopped"] == ["gaia"]
    # Light drops the embedder (memory and documents off) and the full server.
    assert sorted(stopped["freed"]) == ["embedding", "llm"]
    assert body["not_freed"] == [] and body["chat_model_changed"] is None
    assert body["auto"] is False and body["recommended"] == "full"


def test_a_customized_part_is_kept_and_reported(client):
    body = _mode(client, "light", {"memory": True, "web": True}).json()
    assert body["overrides"] == {"memory": True}
    assert body["parts"]["memory"] and body["parts"]["web"]


def test_saving_the_same_features_restarts_nothing(client, stopped):
    _mode(client, "light")
    stopped["stopped"].clear()
    _mode(client, "light")
    assert stopped["stopped"] == []


def test_an_unknown_mode_is_refused_with_the_choices(client):
    r = _mode(client, "turbo")
    assert r.status_code == 422
    assert r.json()["detail"]["status"] == "features_invalid"
    assert "light" in r.json()["detail"]["message"]


def test_a_change_while_a_chat_answers_is_refused(client, monkeypatch):
    from gaia.ui.run_manager import run_manager

    monkeypatch.setattr(run_manager, "active_sessions", lambda: ["s1"])
    assert client.get("/api/harness").json()["busy"] is True
    r = _mode(client, "light")
    assert r.status_code == 409
    assert r.json()["detail"]["status"] == "features_chat_busy"
    assert GaiaConfig.load().harness_mode is None


def test_the_change_needs_the_ui_header():
    from gaia.ui.routers import harness as router
    from gaia.ui.security import require_ui_header

    put = next(r for r in router.router.routes if "PUT" in r.methods)
    assert any(d.call is require_ui_header for d in put.dependant.dependencies)


def test_what_could_not_be_freed_is_reported(client, monkeypatch):
    from gaia.ui.routers import harness as router

    monkeypatch.setattr(
        router, "_free", lambda kind, why, only=None: [f"Could not unload {kind}"]
    )
    body = _mode(client, "light").json()
    assert body["not_freed"] == ["Could not unload embedding", "Could not unload llm"]


# ---------------------------------------------------------------- the daemon starts gaiacpp with the flags


@pytest.fixture
def fake_gaiacpp(tmp_path, monkeypatch):
    binary = tmp_path / fetch.native_flagship_executable_name()
    binary.write_bytes(b"not a real program")
    # POSIX only takes a file it may run as the agent.
    binary.chmod(0o755)
    monkeypatch.setattr(fetch, "native_flagship_candidates", lambda: [binary])
    monkeypatch.setattr(fetch, "native_flagship_version", lambda b: "0.1.0")
    # A gaiacpp as new as this code: its --help lists every flag in the table.
    monkeypatch.setattr(
        fetch,
        "native_flagship_flags",
        lambda b: frozenset(hm.gaiacpp_flags(hm.resolve("light", {"web": False}))),
    )
    GaiaConfig.save_key("flagship_agent", "gaiacpp")
    return binary


def test_gaiacpp_starts_with_the_light_flags(fake_gaiacpp):
    GaiaConfig.save_keys({"harness_mode": "light"})
    m = mgr.AgentSidecarManager(builtin_specs()["gaia"])
    argv, _ = m.build_spawn_command(port=45123)
    assert argv[:5] == [str(fake_gaiacpp), "--host", m.host, "--port", "45123"]
    assert argv[5:] == list(hm.gaiacpp_flags(hm.resolve("light", {})))


def test_gaiacpp_starts_as_before_when_every_part_is_on(fake_gaiacpp):
    m = mgr.AgentSidecarManager(builtin_specs()["gaia"])
    argv, _ = m.build_spawn_command(port=45123)
    assert argv == [str(fake_gaiacpp), "--host", m.host, "--port", "45123"]


def test_gaiacpp_gets_computer_use_only_when_the_switch_is_on(
    fake_gaiacpp, monkeypatch
):
    asked = []
    monkeypatch.setattr(
        fetch,
        "native_flagship_flags",
        lambda b: asked.append(b) or frozenset({"--computer-use"}),
    )
    m = mgr.AgentSidecarManager(builtin_specs()["gaia"])
    argv, _ = m.build_spawn_command(port=45123)
    assert "--computer-use" not in argv
    # With nothing on there is no flag to check, so --help is not run.
    assert asked == []
    GaiaConfig.save_keys({"harness_switches": {"computer_use": False}})
    monkeypatch.setattr(mgr, "_own_gaia_cli", lambda: "/opt/gaia/bin/gaia")
    monkeypatch.delenv(mgr.COMPUTER_USE_CLI_ENV, raising=False)
    argv, extra = m.build_spawn_command(port=45123)
    assert "--computer-use" not in argv
    assert extra["env"][mgr.COMPUTER_USE_CLI_ENV] == "/opt/gaia/bin/gaia"
    GaiaConfig.save_keys({"harness_switches": {"computer_use": True}})
    argv, extra = m.build_spawn_command(port=45123)
    assert argv[5:] == ["--computer-use"]
    assert asked == [fake_gaiacpp]
    # The server gaiacpp starts is this install's own gaia, unless one is named.
    assert extra["env"][mgr.COMPUTER_USE_CLI_ENV] == "/opt/gaia/bin/gaia"
    monkeypatch.setenv(mgr.COMPUTER_USE_CLI_ENV, "/elsewhere/gaia")
    _, extra = m.build_spawn_command(port=45123)
    assert mgr.COMPUTER_USE_CLI_ENV not in extra.get("env", {})


def test_the_daemons_own_gaia_is_the_launcher_beside_its_python(monkeypatch, tmp_path):
    name = "gaia.exe" if sys.platform == "win32" else "gaia"
    monkeypatch.setattr(mgr.sys, "executable", str(tmp_path / "python"))
    assert mgr._own_gaia_cli() is None
    (tmp_path / name).write_text("", encoding="utf-8")
    assert mgr._own_gaia_cli() == str(tmp_path / name)
    monkeypatch.setattr(mgr.sys, "frozen", True, raising=False)
    assert mgr._own_gaia_cli() == str(tmp_path / "python")


def test_an_older_gaiacpp_starts_without_computer_use(
    fake_gaiacpp, monkeypatch, caplog
):
    monkeypatch.setattr(
        fetch, "native_flagship_flags", lambda b: frozenset({"--no-memory"})
    )
    GaiaConfig.save_keys({"harness_switches": {"computer_use": True}})
    m = mgr.AgentSidecarManager(builtin_specs()["gaia"])
    with caplog.at_level("WARNING"):
        argv, _ = m.build_spawn_command(port=45123)
    assert argv == [str(fake_gaiacpp), "--host", m.host, "--port", "45123"]
    assert "cannot turn on: computer_use" in caplog.text
    assert "gaia init" in caplog.text


# ---------------------------------------------------------------- the model server


def test_the_full_model_server_keeps_gaias_chat_flags():
    assert lc.chat_llamacpp_args() == lc.CHAT_LLAMACPP_ARGS


def test_the_compact_model_server_uses_the_measured_flags():
    GaiaConfig.save_keys({"harness_mode": "balanced"})
    assert lc.chat_llamacpp_args() == hm.COMPACT_LLAMACPP_ARGS
    # Saved into Lemonade by GAIA, so a later load knows they are GAIA's, not the user's.
    assert hm.COMPACT_LLAMACPP_ARGS in lc._GAIA_SAVED_CHAT_ARGS


def test_the_compact_server_reaches_gaiacpp_as_a_flag():
    # Only the flag carries an automatic Light or Balanced choice to gaiacpp.
    assert hm.gaiacpp_flags(hm.resolve("full", {"full_model_server": False})) == (
        "--no-full-model-server",
    )
    assert "--no-full-model-server" in hm.gaiacpp_flags(hm.resolve("balanced", {}))


def test_an_npu_model_keeps_its_window_on_the_compact_server(monkeypatch):
    _sized(monkeypatch, 131072)
    GaiaConfig.save_keys({"harness_mode": "balanced"})
    assert lc.resolve_ctx_size(lc.NPU_DEFAULT_MODEL_NAME) > hm.COMPACT_CONTEXT


def _sized(monkeypatch, tokens):
    monkeypatch.setattr(lc, "_chosen_ctx_size", lambda model, base_url: None)
    monkeypatch.setattr(lc, "_model_ctx_size", lambda req, base_url: tokens)
    monkeypatch.setattr(
        lc, "fit_ctx_to_free_memory", lambda model, ctx, base_url, **_: ctx
    )
    monkeypatch.delenv("GAIA_CTX_SIZE", raising=False)


def test_the_compact_server_caps_gaias_automatic_window(monkeypatch):
    _sized(monkeypatch, 65536)
    GaiaConfig.save_keys({"harness_mode": "light"})
    assert lc.resolve_ctx_size("Qwen3.5-2B-GGUF") == hm.COMPACT_CONTEXT


def test_the_full_server_keeps_the_automatic_window(monkeypatch):
    _sized(monkeypatch, 65536)
    assert lc.resolve_ctx_size("Qwen3.5-2B-GGUF") == 65536


def test_a_window_the_user_chose_is_not_capped(monkeypatch):
    _sized(monkeypatch, 65536)
    monkeypatch.setattr(lc, "_chosen_ctx_size", lambda model, base_url: 49152)
    GaiaConfig.save_keys({"harness_mode": "light"})
    assert lc.resolve_ctx_size("Qwen3.5-2B-GGUF") == 49152


def test_gaia_ctx_size_still_wins(monkeypatch):
    _sized(monkeypatch, 65536)
    monkeypatch.setenv("GAIA_CTX_SIZE", "61440")
    GaiaConfig.save_keys({"harness_mode": "light"})
    assert lc.resolve_ctx_size("Qwen3.5-2B-GGUF") == 61440


def test_on_gaiacpp_the_embedder_setup_left_loaded_is_freed(
    client, stopped, monkeypatch
):
    from gaia.ui.routers import harness as router

    monkeypatch.setattr(router, "_harness_in_use", lambda: "gaiacpp")
    _mode(client, "light")
    assert "embedding" in stopped["freed"]


# ---------------------------------------------------------------- automatic


def test_a_small_pc_is_light_without_anyone_choosing(client, monkeypatch):
    monkeypatch.setenv(hm.RAM_ENV, "16")
    body = client.get("/api/harness").json()
    assert (body["mode"], body["auto"], body["auto_reason"]) == ("light", True, "ram")
    assert not body["parts"]["memory"] and body["recommended"] == "light"
    assert GaiaConfig.load().harness_mode is None


def test_choosing_automatic_hands_the_choice_back(client, stopped, monkeypatch):
    _mode(client, "full")
    monkeypatch.setenv(hm.RAM_ENV, "16")
    body = _mode(client, "auto").json()
    assert (body["mode"], body["auto"]) == ("light", True)
    assert GaiaConfig.load().harness_mode is None


def test_a_part_switched_under_automatic_stays_automatic(client, monkeypatch):
    monkeypatch.setenv(hm.RAM_ENV, "16")
    body = _mode(client, "auto", {"memory": True}).json()
    assert body["auto"] is True and body["parts"]["memory"] is True
    cfg = GaiaConfig.load()
    assert cfg.harness_mode is None and cfg.harness_parts == {"memory": True}


# ---------------------------------------------------------------- image reading


def test_image_reading_off_moves_chat_to_the_text_only_model(client, stopped):
    GaiaConfig.save_keys({"harness_mode": "full", "default_model": "Qwen3.5-2B-GGUF"})
    body = _mode(client, "full", {"image_reading": False}).json()
    assert GaiaConfig.load().default_model == "user.Qwen3.5-2B-Text-GGUF"
    assert body["chat_model_changed"] == {
        "from": "Qwen3.5 2B (Multimodal)",
        "to": "Qwen3.5 2B (text only)",
    }
    assert body["image_reading_available"] is True
    # The loaded chat model has the projector; it must be reloaded without it.
    assert "llm" in stopped["freed"]
    back = _mode(client, "full").json()
    assert GaiaConfig.load().default_model == "Qwen3.5-2B-GGUF"
    assert back["chat_model_changed"]["to"] == "Qwen3.5 2B (Multimodal)"


def test_full_on_a_small_model_says_what_the_model_does_not_get(client, monkeypatch):
    monkeypatch.delenv("GAIA_FEATURE_TIER", raising=False)
    monkeypatch.delenv("GAIA_MAX_HELPERS", raising=False)
    GaiaConfig.save_keys({"default_model": "Qwen3.5-2B-GGUF"})
    body = client.get("/api/harness").json()
    assert body["harness"] == "gaiacpp"
    assert body["mode"] == "full" and all(body["parts"].values())
    assert body["not_offered"] == {"helpers": "all", "media": "pictures"}
    monkeypatch.setenv("GAIA_MAX_HELPERS", "2")
    assert client.get("/api/harness").json()["not_offered"] == {"media": "pictures"}
    GaiaConfig.save_keys({"default_model": "Qwen4-35B-A3B-GGUF"})
    assert client.get("/api/harness").json()["not_offered"] == {}


def test_no_saved_model_names_the_small_model_agents_run(client, monkeypatch):
    monkeypatch.delenv("GAIA_FEATURE_TIER", raising=False)
    monkeypatch.delenv("GAIA_MAX_HELPERS", raising=False)
    body = client.get("/api/harness").json()
    assert body["mode"] == "full" and all(body["parts"].values())
    assert body["chat_model"] == "Gemma 4 E4B (Multimodal)"
    assert body["not_offered"] == {"helpers": "all", "media": "pictures"}


def test_a_model_with_no_text_only_build_says_so(client):
    GaiaConfig.save_keys({"default_model": "Gemma-4-E4B-it-GGUF"})
    body = _mode(client, "light").json()
    assert body["image_reading_available"] is False
    assert body["chat_model_changed"] is None
    assert GaiaConfig.load().default_model == "Gemma-4-E4B-it-GGUF"


def test_startup_points_a_light_pc_at_the_text_only_model(monkeypatch, stopped):
    from gaia.ui.routers import harness as router

    monkeypatch.setenv(hm.RAM_ENV, "16")
    GaiaConfig.save_keys({"default_model": "Qwen3.5-2B-GGUF"})
    router.settle(free_models=False)
    assert GaiaConfig.load().default_model == "user.Qwen3.5-2B-Text-GGUF"
    assert stopped["freed"] == []
    router.settle(free_models=True)
    assert stopped["freed"] == ["embedding"]


# ---------------------------------------------------------------- the document library


def test_documents_are_refused_while_the_library_is_off(client, tmp_path):
    _mode(client, "light")
    doc = tmp_path / "notes.md"
    doc.write_text("hello", encoding="utf-8")
    r = client.post("/api/documents/upload-path", json={"filepath": str(doc)})
    assert r.status_code == 409
    assert r.json()["detail"]["status"] == "features_documents_off"
    assert "Settings › Abilities" in r.json()["detail"]["message"]


def test_every_route_that_indexes_is_guarded():
    from gaia.ui.routers import documents
    from gaia.ui.routers.harness import refuse_documents_when_off

    guarded = {
        r.path
        for r in documents.router.routes
        if any(d.call is refuse_documents_when_off for d in r.dependant.dependencies)
    }
    assert guarded == {
        "/api/documents/upload-path",
        "/api/documents/upload",
        "/api/documents/{doc_id}/reindex",
        "/api/documents/index-folder",
    }


def test_light_claims_no_image_saving_on_a_model_with_no_text_only_build(client):
    GaiaConfig.save_keys({"default_model": lc.DEFAULT_MODEL_NAME})
    body = client.get("/api/harness").json()
    with_twin = hm.resolve("light", {}).saved_mb(body["harness"])
    assert body["mode_saved_mb"]["light"] == with_twin - 1060


def test_a_failed_restart_is_retried_by_the_same_request(client, monkeypatch):
    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.ui.routers import harness as router
    from gaia.ui.sidecar import daemon_client

    def refuse(agent):
        raise SidecarError("daemon not answering")

    monkeypatch.setattr(daemon_client, "stop_sidecar", refuse)
    monkeypatch.setattr(router, "_apply_pending", False)
    r = _mode(client, "light")
    assert r.status_code == 500
    assert r.json()["detail"]["status"] == "features_restart_failed"
    assert GaiaConfig.load().harness_mode == "light"

    stops = []
    monkeypatch.setattr(daemon_client, "stop_sidecar", stops.append)
    assert _mode(client, "light").status_code == 200
    assert len(stops) == 1
    _mode(client, "light")
    assert len(stops) == 1


# ---------------------------------------------------------------- review fixes


def test_an_unknown_part_is_refused_not_dropped(client):
    r = _mode(client, "full", {"documents": False})
    assert r.status_code == 422
    assert "document_search" in r.json()["detail"]["message"]


def test_an_unregistered_twin_leaves_chat_on_the_vision_build(client, monkeypatch):
    from gaia.ui.routers import harness as router

    monkeypatch.setattr(
        router, "can_use_twin", lambda twin: "Qwen3.5 2B isn't downloaded yet."
    )
    GaiaConfig.save_keys({"harness_mode": "full", "default_model": "Qwen3.5-2B-GGUF"})
    body = _mode(client, "full", {"image_reading": False}).json()
    assert GaiaConfig.load().default_model == "Qwen3.5-2B-GGUF"
    assert body["chat_model_changed"] is None
    assert body["not_freed"] == ["Qwen3.5 2B isn't downloaded yet."]


def test_the_model_chat_runs_follows_image_reading_too(client):
    """Chat runs the app's own saved model, not config.json's."""
    db = client.app.state.db
    db.set_setting("custom_model", "Qwen3.5-2B-GGUF")
    db.set_setting("picked_model", "Qwen3.5-2B-GGUF")
    GaiaConfig.save_keys({"harness_mode": "full", "default_model": "Qwen3.5-2B-GGUF"})
    _mode(client, "full", {"image_reading": False})
    assert db.get_setting("custom_model") == "user.Qwen3.5-2B-Text-GGUF"
    assert db.get_setting("picked_model") == "user.Qwen3.5-2B-Text-GGUF"
    _mode(client, "full")
    assert db.get_setting("custom_model") == "Qwen3.5-2B-GGUF"


def test_only_gaias_chat_model_is_unloaded(monkeypatch):
    from gaia.ui.routers import harness as router

    unloaded = []

    class Client:
        def __init__(self, **kw):
            pass

        def health_check(self):
            return {
                "all_models_loaded": [
                    {"type": "llm", "model_name": "Qwen3.5-2B-GGUF"},
                    {"type": "llm", "model_name": "Someone-Elses-Model"},
                ]
            }

        def unload_model(self, name, ignore_if_not_loaded=False):
            unloaded.append(name)

    monkeypatch.setattr(lc, "LemonadeClient", Client)
    assert router._free("llm", "test", only={"user.qwen3.5-2b-gguf"}) == []
    assert unloaded == ["Qwen3.5-2B-GGUF"]


def test_twin_registration_needs_the_original_on_disk(monkeypatch):
    from gaia.ui.routers import harness as router

    pulled = []
    listed = [{"id": "Qwen3.5-2B-GGUF", "downloaded": False}]

    class Client:
        def __init__(self, **kw):
            pass

        def list_models(self, show_all=False):
            return {"data": listed}

        def pull_model(self, name):
            pulled.append(name)

    monkeypatch.setattr(lc, "LemonadeClient", Client)
    twin = "user.Qwen3.5-2B-Text-GGUF"
    assert "isn't downloaded yet" in router.can_use_twin(twin)
    assert pulled == []
    listed[0]["downloaded"] = True
    assert router.can_use_twin(twin) is None
    assert pulled == [twin]
    listed.append({"id": "Qwen3.5-2B-Text-GGUF", "downloaded": True})
    assert router.can_use_twin(twin) is None
    assert pulled == [twin]


def test_a_chat_with_attached_documents_indexes_nothing_while_search_is_off(client):
    from gaia.ui._chat_helpers import _resolve_rag_paths

    db = client.app.state.db
    GaiaConfig.save_keys({"harness_mode": "light"})
    assert _resolve_rag_paths(db, ["some-doc"]) == ([], [])


def test_a_bad_ram_override_is_a_readable_error(client, monkeypatch):
    monkeypatch.setenv(hm.RAM_ENV, "nan")
    r = client.get("/api/harness")
    assert r.status_code == 500
    assert hm.RAM_ENV in r.json()["detail"]["message"]


def test_config_set_repairs_an_unreadable_saved_value(tmp_path, capsys):
    """The command every Features error names must work on the broken file."""
    from argparse import Namespace

    from gaia.cli import handle_config_command

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"harness_mode": "turbo", "harness_parts": {"memory": "yes"}}),
        encoding="utf-8",
    )
    with pytest.raises(config_mod.GaiaConfigError):
        GaiaConfig.load()
    handle_config_command(
        Namespace(config=None, config_action="set", key="harness_mode", value="full")
    )
    assert json.loads(path.read_text(encoding="utf-8")) == {"harness_mode": "full"}
    assert "could not be read" in capsys.readouterr().out
    assert GaiaConfig.load().harness_mode == "full"


def test_config_set_turns_a_switch_on_over_an_unreadable_saved_value(tmp_path, capsys):
    from argparse import Namespace

    from gaia.cli import handle_config_command

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"harness_switches": {"computer_use": "yes"}}), encoding="utf-8"
    )
    with pytest.raises(config_mod.GaiaConfigError):
        GaiaConfig.load()
    handle_config_command(
        Namespace(
            config=None,
            config_action="set",
            key="harness_switches",
            value='{"computer_use": true}',
        )
    )
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "harness_switches": {"computer_use": True}
    }
    assert "harness_switches" in capsys.readouterr().out
    assert hm.current_switches() == {"computer_use": True}


def test_a_change_reloads_the_chat_model_with_the_new_settings(client, monkeypatch):
    """Otherwise the native agent loads it itself, at its own window."""
    from gaia.ui import warmup

    asked = []
    monkeypatch.setattr(
        warmup,
        "request_warm_up",
        lambda reason, fresh=False, model=None: asked.append((fresh, model)) or True,
    )
    GaiaConfig.save_keys({"harness_mode": "full", "default_model": "Qwen3.5-2B-GGUF"})
    _mode(client, "light")
    assert asked == [(True, "user.Qwen3.5-2B-Text-GGUF")]
    # Web off changes neither the model nor its server: nothing to reload.
    _mode(client, "light", {"web": False})
    assert len(asked) == 1


def test_a_cloud_chat_model_is_not_reloaded(client, monkeypatch):
    from gaia.ui import warmup

    asked = []
    monkeypatch.setattr(
        warmup, "request_warm_up", lambda *a, **k: asked.append(a) or True
    )
    client.app.state.db.set_setting("custom_model", "fireworks.deepseek-v4p1-flash")
    GaiaConfig.save_keys({"harness_mode": "full"})
    _mode(client, "light")
    assert asked == []


def test_an_older_gaiacpp_gets_only_the_flags_it_knows(
    fake_gaiacpp, monkeypatch, caplog
):
    """It exits on an unknown flag, so GAIA would not start at all."""
    monkeypatch.setattr(
        fetch,
        "native_flagship_flags",
        lambda b: frozenset(
            {"--no-memory", "--no-web", "--no-skills", "--max-helpers"}
        ),
    )
    GaiaConfig.save_keys({"harness_mode": "light"})
    m = mgr.AgentSidecarManager(builtin_specs()["gaia"])
    with caplog.at_level("WARNING"):
        argv, _ = m.build_spawn_command(port=45123)
    assert argv[5:] == ["--no-memory", "--no-skills", "--max-helpers", "0"]
    assert "document_search, image_reading" in caplog.text
    assert "gaia init" in caplog.text


def test_native_probes_never_receive_listener_or_model_credentials(
    tmp_path, monkeypatch
):
    import os
    import subprocess

    binary = tmp_path / "gaiacpp"
    binary.touch()
    secrets = {
        "GAIA_API_KEY": "listener-only",
        "LEMONADE_API_KEY": "model-only",
        "FIREWORKS_API_KEY": "cloud-only",
        "ANTHROPIC_API_KEY": "claude-only",
        "GAIA_GAIA_SIDECAR_TOKEN": "sidecar-only",
    }
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)

    def probe(argv, *, env, **kwargs):
        assert not secrets.keys() & env.keys()
        assert not set(secrets.values()).intersection(argv)
        output = {"--help": "--stdio", "--version": "gaiacpp 0.26.1"}[argv[1]]
        return subprocess.CompletedProcess(argv, 0, output, "")

    monkeypatch.setattr(subprocess, "run", probe)
    assert fetch.native_flagship_flags(binary) == {"--stdio"}
    assert fetch.native_flagship_stamp(binary) == "0.26.1"
    assert all(os.environ[name] == value for name, value in secrets.items())


def test_help_flags_are_read_from_the_binary_once(tmp_path, monkeypatch):
    import subprocess

    binary = tmp_path / "gaiacpp"
    binary.write_bytes(b"x")
    runs = []

    def fake_run(argv, **kw):
        runs.append(argv)
        return subprocess.CompletedProcess(
            argv, 0, "Usage: gaiacpp [--stdio]\n  --no-vision  off\n  a--b pre--x\n", ""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    fetch._HELP_FLAGS.clear()
    assert fetch.native_flagship_flags(binary) == {"--stdio", "--no-vision"}
    assert fetch.native_flagship_flags(binary) == {"--stdio", "--no-vision"}
    assert len(runs) == 1


# ---------------------------------------------------------------- the one-time notice


def test_a_first_launch_is_not_told_and_counts_as_seen(client, monkeypatch):
    # Nothing records a mode an earlier install ran, so there is no drop to
    # tell about: a new 16 GB PC starts on Light with the welcome screen.
    monkeypatch.setenv(hm.RAM_ENV, "16")
    body = client.get("/api/harness").json()
    assert body["notice"] is False and body["mode"] == "light" and body["auto"]
    assert GaiaConfig.load().features_notice_seen is True
    assert GaiaConfig.load().harness_last_mode == "light"


def test_a_pc_that_ran_full_is_told_once_when_gaia_drops_below_it(client, monkeypatch):
    monkeypatch.setenv(hm.RAM_ENV, "64")
    assert client.get("/api/harness").json()["mode"] == "full"  # the earlier run
    assert GaiaConfig.load().harness_last_mode == "full"
    _relaunch(monkeypatch)
    monkeypatch.setenv(hm.RAM_ENV, "16")  # now GAIA picks less for this PC
    assert client.get("/api/harness").json()["notice"] is True
    body = client.post("/api/harness/notice").json()
    assert body["notice"] is False and body["mode"] == "light" and body["auto"]
    assert client.get("/api/harness").json()["notice"] is False
    assert GaiaConfig.load().harness_mode is None
    assert GaiaConfig.load().harness_last_mode == "light"


def test_a_second_read_before_the_notice_still_gets_it(client, monkeypatch):
    # /api/harness is read by Settings, the Memory pane, the document library
    # and the search-model check, not only the notice. Whichever reads first
    # after a drop must not use the notice up: these stand in for Settings.
    monkeypatch.setenv(hm.RAM_ENV, "64")
    assert client.get("/api/harness").json()["mode"] == "full"
    _relaunch(monkeypatch)
    monkeypatch.setenv(hm.RAM_ENV, "16")
    for _ in range(3):  # several screens, before the notice's own read
        assert client.get("/api/harness").json()["notice"] is True
    # The notice's own read is still told, and only it answering clears it.
    assert client.get("/api/harness").json()["notice"] is True
    client.post("/api/harness/notice")
    assert client.get("/api/harness").json()["notice"] is False


def test_a_launch_is_recorded_once_not_on_every_read(client, monkeypatch):
    # Each read used to write the record, so the second read saw the mode this
    # launch runs as the earlier one, and the notice was gone.
    monkeypatch.setenv(hm.RAM_ENV, "64")
    client.get("/api/harness")
    _relaunch(monkeypatch)
    monkeypatch.setenv(hm.RAM_ENV, "16")
    writes: list = []
    real_save = GaiaConfig.save_keys

    def counting_save(cls, values, path=None):
        writes.append(values)
        return real_save(values, path)

    monkeypatch.setattr(GaiaConfig, "save_keys", classmethod(counting_save))
    for _ in range(3):
        assert client.get("/api/harness").json()["notice"] is True
    assert writes == [{"harness_last_mode": "light"}]


def test_opening_settings_while_the_notice_is_up_does_not_clear_it(client, monkeypatch):
    monkeypatch.setenv(hm.RAM_ENV, "64")
    client.get("/api/harness")
    _relaunch(monkeypatch)
    monkeypatch.setenv(hm.RAM_ENV, "16")
    assert client.get("/api/harness").json()["notice"] is True
    # Settings re-reads on open and while a chat answers; closing it reads again.
    for _ in range(2):
        assert client.get("/api/harness").json()["notice"] is True


def test_no_notice_when_everything_runs_or_the_user_chose(client, monkeypatch):
    assert client.get("/api/harness").json()["notice"] is False  # 64 GB: full
    _relaunch(monkeypatch)
    monkeypatch.setenv(hm.RAM_ENV, "16")
    GaiaConfig.save_keys({"harness_mode": "light"})
    assert client.get("/api/harness").json()["notice"] is False


def test_choosing_a_mode_answers_the_notice(client, monkeypatch):
    monkeypatch.setenv(hm.RAM_ENV, "16")
    assert _mode(client, "full").json()["notice"] is False
    # Back on automatic it is not asked again.
    assert _mode(client, "auto").json()["notice"] is False
    assert GaiaConfig.load().features_notice_seen is True


def test_the_notice_needs_the_ui_header():
    from gaia.ui.routers import harness as router
    from gaia.ui.security import require_ui_header

    post = next(r for r in router.router.routes if "POST" in r.methods)
    assert post.path == "/api/harness/notice"
    assert any(d.call is require_ui_header for d in post.dependant.dependencies)


def test_a_small_pc_on_a_cloud_model_keeps_memory_and_documents(client, monkeypatch):
    monkeypatch.setenv(hm.RAM_ENV, "16")
    GaiaConfig.save_keys({"run_mode": "cloud"})
    body = client.get("/api/harness").json()
    assert (body["mode"], body["auto_reason"]) == ("balanced", "cloud")
    assert body["recommended_reason"] == "cloud"
    assert body["parts"]["memory"] and body["parts"]["document_search"]
