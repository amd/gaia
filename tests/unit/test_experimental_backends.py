# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Experimental backends switch (#10328).

Off, every picker shows only backends GAIA has tested. On, Lemonade's other
engines (Loom, gufo) and llama.cpp backends (ROCm, CPU) can be chosen, and
their models are listed with ``backend_untested``. A model or backend the user
already chose keeps working after the switch goes off.
"""

import json

import pytest
from fastapi.testclient import TestClient

from gaia import config as config_mod
from gaia.llm import lemonade_client
from gaia.llm.lemonade_client import (
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_MODEL_NAME,
    LemonadeClient,
    LemonadeClientError,
)
from gaia.llm.model_server_info import available_llamacpp_backends
from gaia.ui import setup_plan as sp
from gaia.ui.routers import providers

LOOM = "Qwen3-8B-Loom"
GUFO = "Llama-3.2-3B-gufo"
SYSINFO = {
    "recipes": {
        "llamacpp": {
            "default_backend": "vulkan",
            "backends": {
                "vulkan": {"state": "installed"},
                "rocm": {"state": "installable"},
                "metal": {"state": "unsupported"},
                "cpu": {"state": "installed"},
                "cuda": {"state": "installed"},
            },
        }
    }
}
# A fake /models: GAIA's tested Gemma, plus one model each on Loom and gufo.
MODELS = [
    {
        "id": DEFAULT_MODEL_NAME,
        "recipe": "llamacpp",
        "labels": ["chat", "vision"],
        "downloaded": True,
        "size": 5.6,
    },
    {
        "id": DEFAULT_EMBEDDING_MODEL.removeprefix("user."),
        "recipe": "llamacpp",
        "labels": ["embeddings"],
        "downloaded": True,
        "size": 0.3,
    },
    {"id": LOOM, "recipe": "loom", "labels": ["chat"], "downloaded": True, "size": 5},
    {"id": GUFO, "recipe": "gufo", "labels": [], "downloaded": True, "size": 2.1},
]


@pytest.fixture(autouse=True)
def config_file(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", path)
    return path


def _save(config_file, **values):
    config_file.write_text(json.dumps(values))


# ── the setting ───────────────────────────────────────────────────────────


def test_the_switch_is_off_by_default_and_round_trips(config_file):
    assert config_mod.GaiaConfig.load().experimental_backends is False
    cfg = config_mod.GaiaConfig.load()
    cfg.set("experimental_backends", "true")
    cfg.save()
    assert json.loads(config_file.read_text())["experimental_backends"] is True
    assert config_mod.GaiaConfig.load().experimental_backends is True


def test_an_untested_llamacpp_backend_can_be_chosen_only_with_the_switch_on(
    config_file,
):
    cfg = config_mod.GaiaConfig()
    with pytest.raises(config_mod.GaiaConfigError, match="experimental_backends"):
        cfg.set("llamacpp_backend", "rocm")
    cfg.set("experimental_backends", "true")
    cfg.set("llamacpp_backend", "rocm")
    assert cfg.llamacpp_backend == "rocm"
    # Any new backend Lemonade adds (e.g. cuda) is accepted when the switch is on.
    cfg.set("llamacpp_backend", "cuda")
    assert cfg.llamacpp_backend == "cuda"
    # Malformed names stay refused either way.
    with pytest.raises(config_mod.GaiaConfigError, match="llamacpp_backend"):
        cfg.set("llamacpp_backend", "rocm;rm")


def test_a_backend_chosen_with_the_switch_on_still_loads_after_it_goes_off(
    config_file,
):
    _save(config_file, experimental_backends=False, llamacpp_backend="cpu")
    assert config_mod.GaiaConfig.load().llamacpp_backend == "cpu"
    _save(config_file, experimental_backends=False, llamacpp_backend="cuda")
    assert config_mod.GaiaConfig.load().llamacpp_backend == "cuda"


# ── the llama.cpp backend list ─────────────────────────────────────────────


def test_off_offers_only_tested_backends():
    assert available_llamacpp_backends(SYSINFO, experimental=False) == [
        {"name": "vulkan", "state": "installed", "tested": True}
    ]


def test_on_offers_every_runnable_backend_tested_first():
    offered = available_llamacpp_backends(SYSINFO, experimental=True)
    assert offered == [
        {"name": "vulkan", "state": "installed", "tested": True},
        {"name": "rocm", "state": "installable", "tested": False},
        {"name": "cpu", "state": "installed", "tested": False},
        {"name": "cuda", "state": "installed", "tested": False},
    ]


# ── setup and Settings list the same models ────────────────────────────────


class _Lemonade:
    def health_check(self):
        return {"status": "ok", "version": "2026.50.3"}

    def check_model_available(self, model_id):
        return True

    def get_system_info(self, timeout=None):
        return {
            "Physical Memory": "64.00 GB",
            "devices": {"amd_igpu": {"available": True, "vram_gb": 48}},
            "model_storage": {"free_bytes": 500e9},
            **SYSINFO,
        }

    def list_models(self, show_all=False):
        return {"data": [dict(m) for m in MODELS]}


@pytest.fixture
def lemonade(monkeypatch):
    fake = _Lemonade()
    monkeypatch.setattr(
        sp, "_lemonade", lambda: {"mode": "gaia", "url": "http://127.0.0.1:9/api/v1"}
    )
    monkeypatch.setattr(sp, "_client", lambda url: fake)

    def answer(method, path, *a, **kw):
        if path.startswith("models"):
            return 200, fake.list_models()
        return 200, fake.get_system_info()

    monkeypatch.setattr(providers, "_lemonade", answer)
    return fake


def _setup_rows():
    return {e["id"]: e for e in sp.build_plan()["catalog"]}


def _settings_rows():
    return {m["id"]: m for m in providers._list_models("local", offer_optional=False)}


def _engine_models(rows):
    return {i for i in rows if i in (LOOM, GUFO)}


def test_off_hides_untested_engine_models_from_setup_and_settings(lemonade):
    assert _engine_models(_setup_rows()) == set()
    assert _engine_models(_settings_rows()) == set()
    assert _settings_rows()[DEFAULT_MODEL_NAME]["backend_untested"] is False


def test_on_lists_them_in_both_tagged_untested_backend(lemonade, config_file):
    _save(config_file, experimental_backends=True)
    setup, settings = _setup_rows(), _settings_rows()
    assert _engine_models(setup) == _engine_models(settings) == {LOOM, GUFO}
    for model_id in (LOOM, GUFO):
        assert setup[model_id]["backend_untested"] is True
        assert setup[model_id]["chat_choice"] is True
        assert settings[model_id]["backend_untested"] is True
    assert setup[DEFAULT_MODEL_NAME]["backend_untested"] is False
    # The engine tag is separate from the model's own verified/untested tag.
    assert setup[LOOM]["support"] == "untested"


def test_off_still_lists_the_model_the_user_chose_tagged(lemonade, config_file):
    _save(config_file, default_model=LOOM, last_model=LOOM)
    setup, settings = _setup_rows(), _settings_rows()
    assert _engine_models(setup) == _engine_models(settings) == {LOOM}
    assert setup[LOOM]["backend_untested"] and setup[LOOM]["chat_choice"]
    assert settings[LOOM]["backend_untested"]


# ── the switch endpoint ────────────────────────────────────────────────────


class _Server:
    base_url = "http://localhost:13305/api/v1"

    def health_check(self, timeout=None):
        return {}

    def get_system_info(self, timeout=None):
        return SYSINFO


@pytest.fixture
def ui(monkeypatch, config_file):
    from gaia.ui.server import create_app

    monkeypatch.setattr(lemonade_client, "LemonadeClient", lambda **_: _Server())
    monkeypatch.setattr(lemonade_client, "_read_embedded_lemonade_state", lambda: None)
    return TestClient(create_app(db_path=":memory:"))


@pytest.mark.allow_network
def test_turning_the_switch_on_offers_rocm_and_lets_it_be_chosen(ui, config_file):
    assert ui.get("/api/system/model-server").json()["experimental_backends"] is False
    refused = ui.put("/api/system/model-server/backend", json={"backend": "rocm"})
    assert refused.status_code == 400

    body = ui.put("/api/system/model-server/experimental", json={"enabled": True})
    assert body.status_code == 200
    body = body.json()
    assert body["experimental_backends"] is True
    assert {b["name"]: b["tested"] for b in body["available_backends"]} == {
        "vulkan": True,
        "rocm": False,
        "cpu": False,
        "cuda": False,
    }
    chosen = ui.put("/api/system/model-server/backend", json={"backend": "rocm"})
    assert chosen.status_code == 200
    assert chosen.json()["preferred_backend_tested"] is False
    assert json.loads(config_file.read_text())["llamacpp_backend"] == "rocm"


@pytest.mark.allow_network
def test_turning_it_off_keeps_the_saved_backend_shown_as_untested(ui, config_file):
    _save(config_file, experimental_backends=True, llamacpp_backend="rocm")
    body = ui.put(
        "/api/system/model-server/experimental", json={"enabled": False}
    ).json()
    assert body["experimental_backends"] is False
    assert body["preferred_backend"] == "rocm"
    assert body["preferred_backend_tested"] is False
    assert [b["name"] for b in body["available_backends"]] == ["vulkan"]


# ── a failed load names the untested backend ───────────────────────────────


def _failing_client(recipe):
    client = LemonadeClient(verbose=False)

    def send(method, url, data=None, **kwargs):
        endpoint = url.split("?")[0].rsplit("/", 1)[-1]
        if endpoint == "models":
            return {"data": [{"id": LOOM, "recipe": recipe}]}
        if endpoint == "system-info":
            return SYSINFO
        if endpoint == "load":
            raise LemonadeClientError("engine exited with code 3")
        return {"status": "success"}

    client._send_request = send
    return client


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(lemonade_client.time, "sleep", lambda s: None)
    monkeypatch.setattr(LemonadeClient, "_check_free_memory", lambda *a: None)


def test_a_failed_load_on_an_untested_engine_names_it(no_sleep):
    with pytest.raises(LemonadeClientError) as err:
        _failing_client("loom").load_model(
            LOOM, ctx_size=32768, prompt=False, load_retries=0
        )
    message = str(err.value)
    assert "engine exited with code 3" in message
    assert "Lemonade's loom backend, which GAIA hasn't tested" in message


def test_a_failed_load_on_a_tested_engine_names_no_engine(no_sleep):
    with pytest.raises(LemonadeClientError) as err:
        _failing_client("llamacpp").load_model(
            LOOM, ctx_size=32768, prompt=False, load_retries=0
        )
    assert "hasn't tested" not in str(err.value)


def test_a_failed_load_on_an_untested_llamacpp_backend_names_it(no_sleep, config_file):
    _save(config_file, experimental_backends=True, llamacpp_backend="cpu")
    with pytest.raises(LemonadeClientError) as err:
        _failing_client("llamacpp").load_model(
            LOOM, ctx_size=32768, prompt=False, load_retries=0
        )
    assert "llama.cpp's cpu backend, which GAIA hasn't tested" in str(err.value)


def test_tui_tested_engines_match_python():
    import re
    from pathlib import Path

    from gaia.llm.backend_support import TESTED_CHAT_RECIPES

    rel = Path(__file__).resolve().parents[2] / "tui/internal/lemonade/backends.go"
    body = re.findall(r"var testedChatRecipes = \[\]string\{([^}]*)\}", rel.read_text())
    assert len(body) == 1, f"{rel}: testedChatRecipes line moved; update this pattern"
    assert set(re.findall(r'"([^"]+)"', body[0])) == set(TESTED_CHAT_RECIPES), (
        "tui/internal/lemonade/backends.go testedChatRecipes differs from "
        "gaia.llm.backend_support.TESTED_CHAT_RECIPES; change both together."
    )


def test_cpp_local_recipes_match_python():
    import re
    from pathlib import Path

    from gaia.llm.local_only import LOCAL_RECIPES

    rel = Path(__file__).resolve().parents[2] / "cpp/src/local_only.cpp"
    body = re.findall(
        r"static const std::set<std::string> local = \{([^}]*)\};",
        rel.read_text(encoding="utf-8"),
    )
    assert len(body) == 1, f"{rel}: isLocalRecipe's set moved; update this pattern"
    assert set(re.findall(r'"([^"]+)"', body[0])) == set(LOCAL_RECIPES), (
        "cpp/src/local_only.cpp isLocalRecipe differs from "
        "gaia.llm.local_only.LOCAL_RECIPES; change both together."
    )


def test_cpp_search_pacing_is_no_faster_than_python():
    """DuckDuckGo limits gaiacpp's searches harder, so its pace is slower."""
    import re
    from pathlib import Path

    from gaia.web.client import _SEARCH_GATE

    rel = Path(__file__).resolve().parents[2] / "cpp/src/web_tools.cpp"
    text = rel.read_text(encoding="utf-8")
    found = re.findall(r"std::chrono::milliseconds kSearchInterval\{(\d+)\};", text)
    assert len(found) == 1, f"{rel}: the interval moved; update this pattern"
    interval = int(found[0]) / 1000
    assert interval >= _SEARCH_GATE.min_interval
    assert interval >= _SEARCH_GATE.window / _SEARCH_GATE.burst


def test_local_only_allows_loom_and_gufo():
    from gaia.llm.local_only import LOCAL_RECIPES

    assert "loom" in LOCAL_RECIPES
    assert "gufo" in LOCAL_RECIPES


def test_loaded_loom_or_gufo_model_reports_its_recipe_as_backend():
    from gaia.llm.model_server_info import describe_loaded_model

    loom_info = describe_loaded_model(
        {"model_name": LOOM, "recipe": "loom", "max_context_window": 32768}, {}
    )
    assert loom_info["backend"] == "loom"
    gufo_info = describe_loaded_model({"model_name": GUFO, "recipe": "gufo"}, {})
    assert gufo_info["backend"] == "gufo"


def test_untested_tool_call_hint_names_backend(config_file):
    from gaia.llm.lemonade_client import _untested_tool_call_hint

    assert "gufo backend, which GAIA hasn't tested" in _untested_tool_call_hint("gufo")
    _save(config_file, experimental_backends=True, llamacpp_backend="rocm")
    assert "rocm backend, which GAIA hasn't tested" in _untested_tool_call_hint(
        "llamacpp"
    )
    # The saved llama.cpp backend isn't what an NPU, cloud or unknown model runs on.
    assert _untested_tool_call_hint("flm") == ""
    assert _untested_tool_call_hint("cloud") == ""
    assert _untested_tool_call_hint(None) == ""
    _save(config_file, llamacpp_backend="vulkan")
    assert _untested_tool_call_hint("llamacpp") == ""


# ── gaia init keeps the backend the user chose ─────────────────────────────


def _init_backend_step(monkeypatch, system_info=SYSINFO):
    from gaia.installer.init_command import InitCommand

    cmd = InitCommand(profile="gaia", yes=True)
    monkeypatch.setattr(cmd, "_on_users_server", lambda: False)
    monkeypatch.setattr(LemonadeClient, "get_system_info", lambda self: system_info)
    installed, errors = [], []
    monkeypatch.setattr(
        cmd, "_install_backend", lambda spec, recipe: installed.append(spec) or True
    )
    monkeypatch.setattr(cmd, "_print_error", errors.append)
    return cmd, installed, errors


def test_init_keeps_a_saved_untested_backend_this_pc_runs(monkeypatch, config_file):
    _save(config_file, llamacpp_backend="rocm")
    cmd, installed, errors = _init_backend_step(monkeypatch)
    assert cmd._ensure_llamacpp_backend() is True
    assert installed == ["llamacpp:rocm"]
    assert config_mod.GaiaConfig.load().llamacpp_backend == "rocm"
    assert errors == []


def test_init_refuses_a_saved_backend_this_pc_cannot_run(monkeypatch, config_file):
    _save(config_file, llamacpp_backend="metal")
    cmd, installed, errors = _init_backend_step(monkeypatch)
    assert cmd._ensure_llamacpp_backend() is False
    assert installed == []
    assert len(errors) == 1
    assert "'metal'" in errors[0]
    assert "gaia config set llamacpp_backend auto" in errors[0]
    assert config_mod.GaiaConfig.load().llamacpp_backend == "metal"


@pytest.mark.parametrize(
    "system_info", [{}, {"recipes": {}}, {"recipes": {"llamacpp": {}}}]
)
def test_init_keeps_a_saved_backend_when_lemonade_reports_no_backends(
    monkeypatch, config_file, system_info
):
    _save(config_file, llamacpp_backend="rocm")
    cmd, installed, errors = _init_backend_step(monkeypatch, system_info)
    assert cmd._ensure_llamacpp_backend() is True
    assert installed == ["llamacpp:rocm"]
    assert errors == []


def test_init_with_nothing_saved_chooses_vulkan(monkeypatch, config_file):
    cmd, installed, _ = _init_backend_step(monkeypatch)
    assert cmd._ensure_llamacpp_backend() is True
    assert installed == ["llamacpp:vulkan"]
    assert config_mod.GaiaConfig.load().llamacpp_backend == "vulkan"


# ── an experimental model: offered, tagged, never picked ───────────────────

QWEN4_GGUF = lemonade_client.LARGE_DEFAULT_MODEL_NAME
QWEN4_LOOM = lemonade_client.LOOM_DEFAULT_MODEL_NAME


@pytest.fixture
def with_qwen4(monkeypatch, lemonade):
    """The fake Lemonade also lists both Qwen4 builds, downloaded."""
    extra = [
        {"id": QWEN4_GGUF, "recipe": "llamacpp", "labels": ["chat", "vision"]},
        {"id": QWEN4_LOOM, "recipe": "loom", "labels": ["chat", "vision"]},
    ]
    for entry in extra:
        entry.update(downloaded=True, size=38.0)
    monkeypatch.setitem(globals(), "MODELS", MODELS + extra)
    return lemonade


@pytest.mark.parametrize("tier", ["experimental", "guest"])
def test_installable_hidden_loom_build_is_offered_by_name(lemonade, monkeypatch, tier):
    """Lemonade 2026.52 hides these models until their engine is installed."""
    info = lemonade.get_system_info()
    info["recipes"] = {
        **info["recipes"],
        "loom": {"backends": {"hrx": {"state": "installable", "tier": tier}}},
    }
    monkeypatch.setattr(lemonade, "get_system_info", lambda timeout=None: info)
    monkeypatch.setattr(lemonade, "health_check", lambda: {"version": "2026.52.0"})
    monkeypatch.setattr(providers, "_uses_users_server", lambda: False)
    rows = providers._list_models(
        "local", hardware=lambda: info, health=lemonade.health_check
    )
    offered = [m for m in rows if m["id"] == QWEN4_LOOM]
    assert len(offered) == 1
    row = offered[0]
    assert row["experimental"] and not row["backend_untested"]
    assert row["recipe"] == "loom" and not row["downloaded"]
    assert row["size_gb"] > 0
    planned = _setup_rows()[QWEN4_LOOM]
    assert planned["recipe"] == "loom" and planned["experimental"]
    assert planned["chat_choice"] and not planned["in_lemonade"]
    assert not planned["recommended"]


@pytest.mark.parametrize(
    "state,tier,unavailable",
    [
        ("unsupported", "experimental", False),
        ("installed", "experimental", False),
        ("installable", "core", False),
        ("installable", None, False),
        ("installable", "experimental", True),
    ],
)
def test_no_hidden_loom_model_without_an_installable_backend(
    lemonade, state, tier, unavailable
):
    info = lemonade.get_system_info()
    info["recipes"] = {"loom": {"backends": {"hrx": {"state": state, "tier": tier}}}}
    if unavailable:
        info["unavailable_recipes"] = ["loom"]
    rows = providers._list_models(
        "local", hardware=lambda: info, health=lambda: {"version": "2026.52.0"}
    )
    assert not any(m["id"].casefold() == QWEN4_LOOM.casefold() for m in rows)


def test_own_server_does_not_offer_an_install_gaia_cannot_make(lemonade, monkeypatch):
    info = lemonade.get_system_info()
    info["recipes"] = {
        "loom": {"backends": {"hrx": {"state": "installable", "tier": "experimental"}}}
    }
    monkeypatch.setattr(providers, "_uses_users_server", lambda: True)
    monkeypatch.setattr(lemonade, "get_system_info", lambda timeout=None: info)
    monkeypatch.setattr(lemonade, "health_check", lambda: {"version": "2026.52.0"})
    monkeypatch.setattr(
        sp,
        "_lemonade",
        lambda: {"mode": "external", "url": "http://127.0.0.1:9/api/v1"},
    )
    rows = providers._list_models(
        "local", hardware=lambda: info, health=lemonade.health_check
    )
    assert all(m["id"] != QWEN4_LOOM for m in rows)
    assert not _setup_rows()[QWEN4_LOOM]["setup_offer"]


@pytest.mark.parametrize("version", [None, "unknown", "2026.50.2", "2026.51.5"])
def test_older_loom_server_can_have_the_engine_but_lack_the_model(
    lemonade, version, monkeypatch
):
    info = lemonade.get_system_info()
    info["recipes"] = {
        "loom": {"backends": {"hrx": {"state": "installable", "tier": "experimental"}}}
    }
    rows = providers._list_models(
        "local", hardware=lambda: info, health=lambda: {"version": version}
    )
    assert all(m["id"] != QWEN4_LOOM for m in rows)
    monkeypatch.setattr(lemonade, "get_system_info", lambda timeout=None: info)
    monkeypatch.setattr(lemonade, "health_check", lambda: {"version": version})
    assert not _setup_rows()[QWEN4_LOOM]["setup_offer"]


def test_only_qwen4_on_loom_is_experimental():
    from gaia.llm.backend_support import model_experimental

    assert model_experimental(QWEN4_LOOM)
    for model_id in (QWEN4_GGUF, DEFAULT_MODEL_NAME, LOOM, None, ""):
        assert not model_experimental(model_id), model_id


def test_setup_and_settings_tag_qwen4_on_loom_experimental(with_qwen4):
    setup, settings = _setup_rows(), _settings_rows()
    for rows in (setup, settings):
        assert rows[QWEN4_LOOM]["experimental"] is True
        # GAIA's evals cover it, so it is no untested-engine model.
        assert rows[QWEN4_LOOM]["backend_untested"] is False
        assert rows[QWEN4_GGUF]["experimental"] is False
        assert rows[DEFAULT_MODEL_NAME]["experimental"] is False
    assert setup[QWEN4_LOOM]["chat_choice"] is True
    # Listed after every default that isn't experimental.
    order = list(settings)
    assert order.index(QWEN4_LOOM) > order.index(QWEN4_GGUF)
    assert order.index(QWEN4_LOOM) > order.index(DEFAULT_MODEL_NAME)


def test_the_model_server_panel_flags_a_loaded_experimental_model():
    from gaia.llm.model_server_info import describe_loaded_model

    loaded = describe_loaded_model({"model_name": QWEN4_LOOM, "recipe": "loom"}, {})
    assert loaded["experimental"] is True
    other = describe_loaded_model({"model_name": LOOM, "recipe": "loom"}, {})
    assert other["experimental"] is False


def test_tui_experimental_tag_matches_the_agent_ui():
    import re
    from pathlib import Path

    en = (
        Path(__file__).resolve().parents[2]
        / "src/gaia/apps/webui/src/i18n/locales/en.ts"
    ).read_text(encoding="utf-8")
    go = (
        Path(__file__).resolve().parents[2] / "tui/internal/lemonade/backends.go"
    ).read_text(encoding="utf-8")
    for key, const in (
        ("setup.label.experimental", "ExperimentalTag"),
        ("setup.label.experimentalWarning", "ExperimentalWarning"),
    ):
        ui_text = re.search(rf"'{re.escape(key)}': '([^']+)'", en).group(1)
        go_text = re.search(rf'{const}\s*=\s*"([^"]+)"', go).group(1)
        assert ui_text == go_text, key
