# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""On the user's own Lemonade, the window the model is loaded at is the one in force.

GAIA budgets chat history to that window and never reloads the user's model to
change it, whether it is smaller or larger than GAIA's own. On GAIA's own server
the pre-flight still reloads a model at too small a window (#1030) and still
refuses to take one another app chose (#10250).
"""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from gaia.agents.base import history
from gaia.daemon import broker_client
from gaia.llm import lemonade_choice, lemonade_client
from gaia.llm.lemonade_client import LemonadeClient, LemonadeStatus
from gaia.llm.lemonade_manager import LemonadeManager
from gaia.ui import _chat_helpers as helpers

_URL = "http://127.0.0.1:9/api/v1"
_MODEL = "Mine-GGUF"
_GAIA_WINDOW = 65536


def _entry(name=_MODEL, ctx=None):
    entry = {"model_name": name, "id": name, "type": "llm", "recipe": "llamacpp"}
    if ctx is not None:
        entry["recipe_options"] = {"ctx_size": ctx}
    return entry


# ── Chat pre-flight (Agent UI) ────────────────────────────────────────────────


@pytest.fixture
def server(monkeypatch):
    """A fake model server, owned by GAIA unless ``users`` is set."""
    state = {"resident": [], "users": False}
    client = MagicMock()

    def health_get(url, **_kwargs):
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"all_models_loaded": list(state["resident"])}
        return resp

    def load(name, **kwargs):
        state["resident"].append(_entry(name, kwargs.get("ctx_size")))

    def unload(name, **_kwargs):
        state["resident"] = [m for m in state["resident"] if m["model_name"] != name]

    client.load_model.side_effect = load
    client.unload_model.side_effect = unload

    @contextmanager
    def lease(_model, **_kwargs):
        yield None

    class FakeClient:
        def __new__(cls, **_kw):
            return client

    monkeypatch.setenv("LEMONADE_BASE_URL", _URL)
    monkeypatch.setattr(LemonadeManager, "get_base_url", lambda: _URL)
    monkeypatch.setattr(httpx, "get", health_get)
    monkeypatch.setattr(lemonade_choice, "is_users_server", lambda _url: state["users"])
    monkeypatch.setattr(
        lemonade_client, "resolve_ctx_size", lambda *_a, **_k: _GAIA_WINDOW
    )
    monkeypatch.setattr(lemonade_client, "LemonadeClient", FakeClient)
    monkeypatch.setattr(broker_client, "model_lease", lease)
    monkeypatch.setattr(helpers, "_auto_load_windows", lambda: {4096})
    monkeypatch.setattr(helpers, "_loaded_here", lambda _name: False)
    monkeypatch.setattr(helpers, "note_model_loaded", lambda _name: None)
    state["client"] = client
    return state


@pytest.mark.parametrize("window", [8192, 32768, 1048576, None])
def test_preflight_never_reloads_the_users_model(server, window):
    server["users"] = True
    server["resident"] = [_entry(ctx=window)]

    helpers._maybe_load_expected_model(_MODEL)

    server["client"].load_model.assert_not_called()
    server["client"].unload_model.assert_not_called()


def test_preflight_leaves_the_users_model_even_with_another_app_beside_it(server):
    server["users"] = True
    server["resident"] = [_entry("Other-App-GGUF", 4096), _entry(ctx=16384)]

    helpers._maybe_load_expected_model(_MODEL)

    server["client"].load_model.assert_not_called()
    server["client"].unload_model.assert_not_called()


def test_preflight_loads_a_missing_model_on_the_users_server_without_unloading(
    server,
):
    server["users"] = True
    server["resident"] = [_entry("Other-App-GGUF", 16384)]

    helpers._maybe_load_expected_model(_MODEL)

    server["client"].unload_model.assert_not_called()
    server["client"].load_model.assert_called_once()
    assert server["client"].load_model.call_args.args[0] == _MODEL


@pytest.mark.parametrize("window", [None, 4096])
def test_preflight_on_gaias_server_still_reloads_a_window_nobody_chose(server, window):
    server["resident"] = [_entry(ctx=window)]

    helpers._maybe_load_expected_model(_MODEL)

    server["client"].unload_model.assert_called_once()
    assert server["client"].load_model.call_args.kwargs["ctx_size"] == _GAIA_WINDOW


def test_preflight_on_gaias_server_still_refuses_another_apps_window(server):
    server["resident"] = [_entry(ctx=16384)]

    with pytest.raises(helpers.ModelInUseError, match="another app"):
        helpers._maybe_load_expected_model(_MODEL)
    server["client"].unload_model.assert_not_called()
    server["client"].load_model.assert_not_called()


def test_preflight_on_gaias_server_leaves_a_window_large_enough(server):
    server["resident"] = [_entry(ctx=1048576)]

    helpers._maybe_load_expected_model(_MODEL)

    server["client"].load_model.assert_not_called()


# ── The history budget ────────────────────────────────────────────────────────


def _client(monkeypatch, *, users, loaded, running=True):
    client = LemonadeClient(base_url=_URL, verbose=False)
    calls = []

    def status(**_kwargs):
        calls.append(1)
        return LemonadeStatus(running=running, loaded_models=list(loaded))

    monkeypatch.setattr(type(client), "is_users_server", lambda self: users)
    monkeypatch.setattr(client, "get_status", status)
    client.probes = calls
    return client


def _agent(client, model=_MODEL):
    chat = SimpleNamespace(
        llm_client=SimpleNamespace(_backend=client),
        effective_model=model,
        config=SimpleNamespace(max_tokens=8192),
    )
    return SimpleNamespace(chat=chat, model_id=model, device=None, _use_claude=False)


@pytest.fixture
def gaia_window(monkeypatch):
    monkeypatch.setattr(
        lemonade_client, "resolve_ctx_size", lambda *_a, **_k: _GAIA_WINDOW
    )


@pytest.mark.parametrize("window", [8192, 32768, 1048576])
def test_budget_is_the_window_loaded_on_the_users_server(
    monkeypatch, gaia_window, window
):
    client = _client(monkeypatch, users=True, loaded=[_entry(ctx=window)])

    assert history.context_window(_agent(client)) == window


def test_budget_follows_the_users_window_over_a_client_pin(monkeypatch, gaia_window):
    client = _client(monkeypatch, users=True, loaded=[_entry(ctx=16384)])
    client.ctx_size_override = 131072

    assert history.context_window(_agent(client)) == 16384


@pytest.mark.parametrize(
    "loaded, running",
    [
        ([_entry(ctx=None)], True),  # loaded, window unreported
        ([_entry("Other-App-GGUF", 16384)], True),  # not loaded: GAIA loads it
        ([], False),  # server not answering
    ],
)
def test_budget_on_the_users_server_without_a_known_window_is_gaias(
    monkeypatch, gaia_window, loaded, running
):
    client = _client(monkeypatch, users=True, loaded=loaded, running=running)

    assert history.context_window(_agent(client)) == _GAIA_WINDOW


@pytest.mark.parametrize("window", [8192, 1048576])
def test_budget_on_gaias_server_ignores_the_loaded_window(
    monkeypatch, gaia_window, window
):
    client = _client(monkeypatch, users=False, loaded=[_entry(ctx=window)])

    assert history.context_window(_agent(client)) == _GAIA_WINDOW
    assert client.probes == []


# ── The LLM client's own load check ───────────────────────────────────────────


def _loading_client(monkeypatch, *, users, loaded, pin=None):
    client = _client(monkeypatch, users=users, loaded=loaded)
    client.ctx_size_override = pin
    monkeypatch.setattr(
        lemonade_client, "resolve_ctx_size", lambda *_a, **_k: _GAIA_WINDOW
    )
    monkeypatch.setattr(client, "get_model_max_context_window", lambda *_a, **_k: None)
    monkeypatch.setattr(client, "list_models", lambda **_k: {"data": []})
    client.load_model = MagicMock()
    client._ensure_pinned_load = MagicMock()
    return client


@pytest.mark.parametrize("window", [8192, 1048576, None])
@pytest.mark.parametrize("force", [False, True])
def test_client_never_reloads_the_users_model(monkeypatch, window, force):
    client = _loading_client(monkeypatch, users=True, loaded=[_entry(ctx=window)])

    client._ensure_model_loaded_locked(_MODEL, force=force)

    client.load_model.assert_not_called()


def test_client_pin_never_reloads_the_users_model(monkeypatch):
    client = _loading_client(
        monkeypatch, users=True, loaded=[_entry(ctx=8192)], pin=131072
    )

    client._ensure_model_loaded_locked(_MODEL)

    client._ensure_pinned_load.assert_not_called()


def test_client_pin_on_the_users_server_loads_a_missing_model(monkeypatch):
    client = _loading_client(monkeypatch, users=True, loaded=[], pin=131072)

    client._ensure_model_loaded_locked(_MODEL)

    client._ensure_pinned_load.assert_called_once_with(_MODEL)


def test_client_on_gaias_server_still_reloads_a_small_window(monkeypatch):
    client = _loading_client(monkeypatch, users=False, loaded=[_entry(ctx=8192)])

    client._ensure_model_loaded_locked(_MODEL)

    assert client.load_model.call_args.kwargs["ctx_size"] == _GAIA_WINDOW


# ── Overflow recovery trims instead of asking for a reload ───────────────────


def test_overflow_on_the_users_server_never_calls_for_a_reload(monkeypatch):
    from gaia.agents.base.agent import Agent

    monkeypatch.setattr(LemonadeManager, "get_base_url", lambda: _URL)
    monkeypatch.setattr(lemonade_choice, "is_users_server", lambda _url: True)

    def no_probe(*_a, **_k):
        raise AssertionError("the user's server must not be probed for a reload")

    monkeypatch.setattr(httpx, "get", no_probe)
    agent = SimpleNamespace(model_id=_MODEL, device=None)

    assert Agent._is_loaded_ctx_too_small(agent) is False


def test_budget_reads_the_users_window_once_per_few_seconds(monkeypatch, gaia_window):
    client = _client(monkeypatch, users=True, loaded=[_entry(ctx=16384)])
    clock = [100.0]
    monkeypatch.setattr(lemonade_client.time, "monotonic", lambda: clock[0])
    agent = _agent(client)

    assert [history.context_window(agent) for _ in range(5)] == [16384] * 5
    assert len(client.probes) == 1

    clock[0] += lemonade_client._USERS_WINDOW_TTL_S + 1
    assert history.context_window(agent) == 16384
    assert len(client.probes) == 2


def test_an_unanswered_probe_is_not_remembered(monkeypatch, gaia_window):
    client = _client(monkeypatch, users=True, loaded=[], running=False)

    assert history.context_window(_agent(client)) == _GAIA_WINDOW
    assert history.context_window(_agent(client)) == _GAIA_WINDOW
    assert len(client.probes) == 2
