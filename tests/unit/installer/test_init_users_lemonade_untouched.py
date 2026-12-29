# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia init` preserves an existing Lemonade's backends and loaded windows.

Exercise the real HTTP client against the stand-in server to count requests.
"""

import json

import pytest

from gaia.config import GaiaConfig
from gaia.installer.init_command import ChatModelChoice, InitCommand
from gaia.installer.model_choice import VISION_ONLY_MODELS
from gaia.llm import lemonade_client as lc
from gaia.llm.context_choice import save_context_size
from gaia.llm.lemonade_manager import LemonadeManager
from tests.fixtures.fake_lemonade import FakeLemonade

# The stand-in server answers on a loopback socket.
pytestmark = pytest.mark.allow_network

TEXT_MODEL = "gpt-oss-120b-mxfp-GGUF"
SMALL_MODEL = "Qwen3-0.6B-GGUF"


@pytest.fixture
def tried(monkeypatch):
    """Backends init set out to install; the real method still runs."""
    specs = []
    real = InitCommand._install_backend

    def record(self, backend_spec=None, recipe=None):
        specs.append(backend_spec)
        return real(self, backend_spec, recipe)

    monkeypatch.setattr(InitCommand, "_install_backend", record)
    return specs


@pytest.fixture
def npu_server(monkeypatch):
    with FakeLemonade(env={"FAKE_LEMONADE_NPU": "1"}) as server:
        monkeypatch.setenv("LEMONADE_BASE_URL", server.base_url)
        yield server


def _installs(server):
    return [
        r for r in server.requests if r.method == "POST" and r.path.endswith("/install")
    ]


def test_users_server_gets_no_npu_or_llamacpp_backend(npu_server, tried, capsys):
    cmd = InitCommand(profile="chat", yes=True)
    assert cmd._lemonade_base_url == npu_server.base_url

    cmd._enable_npu_if_present()
    assert cmd._ensure_llamacpp_backend()

    assert tried == []
    assert _installs(npu_server) == []
    out = capsys.readouterr().out
    assert "NPU detected" in out
    assert "flm:npu" in out


def test_gaias_own_server_still_gets_the_npu_backend(npu_server, tried, monkeypatch):
    """The control: the same NPU PC on GAIA's own server installs FastFlowLM."""
    cmd = InitCommand(profile="chat", yes=True)
    monkeypatch.setattr(cmd, "_lemonade_base_url", None)

    cmd._enable_npu_if_present()

    assert tried == ["flm:npu"]


@pytest.fixture
def users_server(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia"))
    for key in ("LEMONADE_BASE_URL", "LEMONADE_API_KEY", "GAIA_LEMONADE_EMBEDDED"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GAIA_CTX_SIZE", "65536")
    monkeypatch.setattr(lc, "free_memory_verdict", lambda *_: None)
    models = [
        lc.LARGE_DEFAULT_MODEL_NAME,
        lc.DEFAULT_MODEL_NAME,
        lc.DEFAULT_EMBEDDING_MODEL,
        TEXT_MODEL,
        SMALL_MODEL,
        VISION_ONLY_MODELS[0],
    ]
    LemonadeManager.reset()
    try:
        with FakeLemonade(models, env={"FAKE_LEMONADE_MAX_LLM": "1"}) as server:
            GaiaConfig.save_keys(
                {"lemonade_mode": "external", "lemonade_base_url": server.base_url}
            )
            yield server
    finally:
        LemonadeManager.reset()


def test_setup_gives_a_cold_model_enough_room_for_shared_chat(
    users_server, monkeypatch
):
    """Qwen's automatic 4K window is too small for the first native chat."""
    monkeypatch.delenv("GAIA_CTX_SIZE")
    GaiaConfig.save_keys({"default_model": SMALL_MODEL})
    cmd = InitCommand(profile="chat", yes=True)
    assert cmd._verify_setup()
    assert users_server.loads.count(SMALL_MODEL) == 1
    assert users_server.chats[-1] == SMALL_MODEL
    assert lc.LemonadeClient().users_server_window(SMALL_MODEL) == 8192


@pytest.mark.parametrize("pin", ["environment", "settings"])
def test_setup_respects_an_explicit_small_window(
    users_server, monkeypatch, pin, capsys
):
    monkeypatch.delenv("GAIA_CTX_SIZE")
    GaiaConfig.save_keys({"default_model": SMALL_MODEL})
    if pin == "environment":
        monkeypatch.setenv("GAIA_CTX_SIZE", "4096")
    else:
        save_context_size(SMALL_MODEL, 4096, capacity=None)

    cmd = InitCommand(profile="chat", yes=True)
    assert not cmd._verify_setup()
    assert users_server.loads.count(SMALL_MODEL) == 1
    assert SMALL_MODEL not in users_server.chats
    assert lc.LemonadeClient().users_server_window(SMALL_MODEL) == 4096
    assert "8192 tokens per request" in " ".join(capsys.readouterr().out.split())


def test_setup_restores_a_small_window_after_eviction(
    users_server, monkeypatch, capsys
):
    monkeypatch.delenv("GAIA_CTX_SIZE")
    client = lc.LemonadeClient()
    client.load_model(SMALL_MODEL, ctx_size=4096, prompt=False)
    cmd = InitCommand(profile="gaia", yes=True)
    cmd._chat_choice = ChatModelChoice(SMALL_MODEL, user_set=False, skipped=[])

    assert not cmd._verify_setup()
    assert lc.DEFAULT_MODEL_NAME in users_server.chats
    assert users_server.loads.count(SMALL_MODEL) == 2
    assert SMALL_MODEL not in users_server.chats
    assert client.users_server_window(SMALL_MODEL) == 4096
    assert "8192 tokens per request" in " ".join(capsys.readouterr().out.split())


def test_setup_checks_each_parallel_slot(users_server, monkeypatch):
    """A server can split the requested 8K between two concurrent chats."""
    monkeypatch.delenv("GAIA_CTX_SIZE")
    client = lc.LemonadeClient()
    health = client.health_check

    def split_window(*args, **kwargs):
        result = health(*args, **kwargs)
        for model in result.get("all_models_loaded", []):
            model["parallel"] = {"requests": 2, "context_tokens": 4096}
        return result

    monkeypatch.setattr(client, "health_check", split_window)
    cmd = InitCommand(profile="chat", yes=True)
    ok, error = cmd._test_model_inference(client, SMALL_MODEL)
    assert not ok
    assert "4096 tokens per request" in error
    assert lc.LemonadeClient().users_server_window(SMALL_MODEL) == 8192
    assert users_server.loads == [SMALL_MODEL]
    assert SMALL_MODEL not in users_server.chats


def test_setup_loads_the_picked_model_once_on_an_idle_users_server(users_server):
    """A single chat slot makes the vision model evict an early chat preload."""
    model = lc.LARGE_DEFAULT_MODEL_NAME
    cmd = InitCommand(profile="gaia", yes=True)
    cmd._chat_choice = ChatModelChoice(model, user_set=False, skipped=[])
    assert cmd._verify_setup()
    assert users_server.loads.count(model) == 1
    assert users_server.chats[-1] == model
    assert lc.LemonadeClient().users_server_window(model) == 65536


@pytest.mark.parametrize(
    "user_set", [True, False], ids=["saved-model", "hardware-pick"]
)
def test_setup_keeps_the_owners_smaller_window(users_server, capsys, user_set):
    model = lc.LARGE_DEFAULT_MODEL_NAME
    if user_set:
        GaiaConfig.save_keys({"default_model": model})
    else:
        assert GaiaConfig.load().default_model is None
    client = lc.LemonadeClient()
    client.load_model(model, ctx_size=32768, prompt=False)
    cmd = InitCommand(profile="gaia", yes=True)
    cmd._chat_choice = ChatModelChoice(model, user_set=user_set, skipped=[])
    assert cmd._verify_setup()
    if user_set:
        assert users_server.loads.count(model) == 1
    else:
        # On a fresh profile Gemma must also pass inference. It takes the
        # server's only chat slot, so setup must restore the original window.
        assert lc.DEFAULT_MODEL_NAME in users_server.chats
        assert users_server.loads.count(model) == 2
    assert users_server.chats[-1] == model
    assert client.users_server_window(model) == 32768
    out = " ".join(capsys.readouterr().out.split())
    assert "32768-token window" in out
    assert "the most this model supports" not in out


def test_setup_rejects_an_unusable_window_without_resizing_it(users_server, capsys):
    model = lc.LARGE_DEFAULT_MODEL_NAME
    GaiaConfig.save_keys({"default_model": model})
    client = lc.LemonadeClient()
    client.load_model(model, ctx_size=4096, prompt=False)
    cmd = InitCommand(profile="gaia", yes=True, progress_json=True)
    cmd._chat_choice = ChatModelChoice(model, user_set=True, skipped=[])
    assert not cmd._verify_setup()
    assert users_server.loads.count(model) == 1
    assert model not in users_server.chats
    assert client.users_server_window(model) == 4096
    out = capsys.readouterr().out
    events = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    failed = [e for e in events if e.get("state") == "failed"]
    assert [(e["job"], e["kind"]) for e in failed] == [("chat", "window")]
    assert "4096" in failed[0]["error"]
    assert "8192 tokens per request" in failed[0]["error"]
    assert "reload" in failed[0]["error"].lower()
    assert "corrupted" not in out
    assert "--force-models" not in out


@pytest.mark.parametrize("vision", [None, VISION_ONLY_MODELS[0]])
@pytest.mark.parametrize("preloaded", [False, True])
def test_separate_image_check_leaves_text_chat_ready(
    users_server, capsys, vision, preloaded
):
    """A single chat slot must end on the picked model, even with a vision extra."""
    GaiaConfig.save_keys({"default_model": TEXT_MODEL, "vision_model": vision})
    client = lc.LemonadeClient()
    if preloaded:
        client.load_model(TEXT_MODEL, ctx_size=32768, prompt=False)
    cmd = InitCommand(profile="gaia", yes=True, extra_models=[vision] if vision else [])
    cmd._chat_choice = ChatModelChoice(TEXT_MODEL, user_set=True, skipped=[])
    assert cmd._verify_setup()
    assert "reads images" in capsys.readouterr().out
    assert (vision or lc.DEFAULT_MODEL_NAME) in users_server.chats
    assert users_server.chats[-1] == TEXT_MODEL
    assert users_server.loads.count(TEXT_MODEL) == (2 if preloaded else 1)
    assert client.users_server_window(TEXT_MODEL) == (32768 if preloaded else 65536)
