# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""GAIA never reloads a model on the user's own Lemonade Server ("Use mine").

Agent start-up asked for a larger window than the user's server had loaded and
reloaded the model to get it, evicting the owner's load (and anything else
using it). The chat paths already left the user's load alone; the start-up
reload now does too, and says how to raise the window instead.
"""

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from gaia.config import GaiaConfig
from gaia.llm.lemonade_client import resolve_ctx_size
from gaia.llm.lemonade_manager import LemonadeManager

MODEL = "Qwen4-35B-A3B-GGUF"
USER_URL = "http://localhost:13305/api/v1"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    for name in ("LEMONADE_BASE_URL", "LEMONADE_API_KEY", "GAIA_LEMONADE_EMBEDDED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    LemonadeManager.reset()
    yield
    LemonadeManager.reset()


def _save(**fields):
    cfg = GaiaConfig.load()
    for key, value in fields.items():
        setattr(cfg, key, value)
    cfg.save()


def _use_mine(url=USER_URL):
    _save(lemonade_mode="external", lemonade_base_url=url)


def _status(ctx, model=MODEL):
    return SimpleNamespace(
        loaded_models=[
            {
                "model_name": model,
                "type": "llm",
                "device": "gpu",
                "recipe": "llamacpp",
                "recipe_options": {"ctx_size": ctx},
            }
        ]
    )


def _client(base_url, reported_after_reload=65536):
    client = MagicMock()
    client.base_url = base_url
    client.get_model_max_context_window.return_value = None
    client.get_status.return_value = _status(reported_after_reload)
    return client


def _reload(client, lock, quiet=True, own_window_of=None):
    LemonadeManager._context_size = 16384
    lock.acquire()
    return LemonadeManager._try_reload_with_ctx(
        client, _status(16384), 65536, quiet, lock, own_window_of=own_window_of
    )


def test_automatic_window_for_the_users_next_cold_chat(monkeypatch):
    """Setup and both chat relays size idle loads with resolve_ctx_size."""
    monkeypatch.delenv("GAIA_CTX_SIZE", raising=False)
    _use_mine()
    model = "Qwen3-0.6B-GGUF"

    assert resolve_ctx_size(model) == 8192
    assert resolve_ctx_size(model, base_url=USER_URL) == 8192
    assert resolve_ctx_size(model, base_url="http://localhost:13999/api/v1") == 4096
    assert resolve_ctx_size("user.embeddinggemma-300m-GGUF") == 2048

    monkeypatch.setenv("LEMONADE_BASE_URL", USER_URL)
    assert resolve_ctx_size(model) == 4096


def test_use_mine_keeps_the_owners_load():
    _use_mine()
    client = _client(USER_URL)
    lock = threading.Lock()

    assert _reload(client, lock) is True

    client.load_model.assert_not_called()
    client.unload_model.assert_not_called()
    assert LemonadeManager._context_size == 16384
    assert lock.locked(), "the caller's lock must stay held"


def test_use_mine_says_how_to_raise_the_window(capsys):
    _use_mine()
    lock = threading.Lock()

    _reload(_client(USER_URL), lock, quiet=False)

    err = capsys.readouterr().err
    assert MODEL in err and "16384" in err and "65536" in err
    assert "does not reload" in err and "ctx_size" in err


def test_use_mine_says_nothing_when_quiet(capsys):
    _use_mine()
    _reload(_client(USER_URL), threading.Lock(), quiet=True)
    assert capsys.readouterr().err == ""


def test_use_mine_matches_the_server_whatever_path_the_client_uses():
    _use_mine("http://localhost:13305")
    client = _client("http://localhost:13305/api/v1")

    _reload(client, threading.Lock())

    client.load_model.assert_not_called()


def test_gaias_own_server_still_reloads_to_the_window_it_needs():
    client = _client("http://localhost:13305/api/v1")

    assert _reload(client, threading.Lock()) is True

    assert client.load_model.call_args.kwargs["ctx_size"] == 65536
    assert LemonadeManager._context_size == 65536


def test_another_server_than_the_saved_one_is_not_the_users():
    _use_mine("http://localhost:13305/api/v1")
    client = _client("http://localhost:13999/api/v1")

    _reload(client, threading.Lock())

    client.load_model.assert_called_once()


def test_lemonade_base_url_override_is_not_a_server_gaia_promised_to_leave_alone(
    monkeypatch,
):
    _use_mine()
    monkeypatch.setenv("LEMONADE_BASE_URL", USER_URL)
    client = _client(USER_URL)

    _reload(client, threading.Lock())

    client.load_model.assert_called_once()


def test_use_mine_with_a_different_incoming_model_still_defers_to_its_load():
    _use_mine()
    client = _client(USER_URL)

    assert _reload(client, threading.Lock(), own_window_of="Gemma-4-E4B-it-GGUF")

    client.load_model.assert_not_called()
