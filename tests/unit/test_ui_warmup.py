# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Agent UI loads the model a new native chat will use."""

from __future__ import annotations

import logging
import threading
import time
from types import SimpleNamespace

import pytest

from gaia.ui import warmup

# ── PrefixWarmer ────────────────────────────────────────────────────────────


def _gate_job(result=None):
    release = threading.Event()
    calls = []

    def job():
        calls.append(1)
        release.wait(5)
        return result

    return job, release, calls


def test_one_warm_up_at_a_time():
    job, release, calls = _gate_job({"seconds": 1.0})
    warmer = warmup.PrefixWarmer(job)

    assert warmer.request("a") is True
    assert warmer.request("b") is False
    assert warmer.snapshot()["state"] == warmup.WARMING
    release.set()
    assert warmer.wait(5)
    assert calls == [1]
    assert warmer.snapshot()["state"] == warmup.READY


def test_a_repeat_right_after_a_warm_up_is_debounced():
    warmer = warmup.PrefixWarmer(lambda: {"seconds": 0.1})
    warmer.request("a")
    warmer.wait(5)
    assert warmer.request("b") is False


def test_a_fresh_request_skips_the_debounce():
    calls = []
    warmer = warmup.PrefixWarmer(lambda: calls.append(1) or {"seconds": 0.1})
    warmer.request("a")
    warmer.wait(5)
    assert warmer.request("model pick", fresh=True) is True
    warmer.wait(5)
    assert calls == [1, 1]


def test_a_fresh_request_during_a_warm_up_runs_once_it_ends():
    job, release, calls = _gate_job({"seconds": 1.0})
    warmer = warmup.PrefixWarmer(job)
    warmer.request("a")
    assert warmer.request("model pick", fresh=True) is False
    assert warmer.request("model pick", fresh=True) is False
    release.set()
    deadline = time.monotonic() + 5
    while len(calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert warmer.wait(5)
    assert calls == [1, 1]


def test_never_starts_while_a_chat_turn_runs():
    calls = []
    warmer = warmup.PrefixWarmer(lambda: calls.append(1) or {})
    warmer.set_busy_check(lambda: True)
    assert warmer.request("a") is False
    assert warmer.snapshot()["state"] == warmup.IDLE
    assert calls == []


def test_a_pick_made_during_a_chat_turn_loads_when_the_turn_ends():
    """It used to be dropped: the picked model stayed unloaded until a message."""
    calls, busy = [], [True]
    warmer = warmup.PrefixWarmer(lambda: calls.append(1) or {})
    warmer.set_busy_check(lambda: busy[0])
    assert warmer.request("model pick", fresh=True) is False

    assert warmer.turn_ended() is False, "another chat is still answering"
    busy[0] = False
    assert warmer.turn_ended() is True
    assert warmer.wait(5)
    assert calls == [1]
    assert warmer.turn_ended() is False, "the pick is loaded once, not per turn"


def test_two_turns_ending_together_load_a_waiting_pick_once():
    calls, busy = [], [True]
    warmer = warmup.PrefixWarmer(lambda: calls.append(1) or {})
    warmer.set_busy_check(lambda: busy[0])
    warmer.request("model pick", fresh=True)
    busy[0] = False
    assert warmer.turn_ended() is True
    assert warmer.turn_ended() is False
    assert warmer.wait(5)
    assert calls == [1]


def test_a_turn_ending_starts_nothing_when_no_pick_waits():
    calls, busy = [], [True]
    warmer = warmup.PrefixWarmer(lambda: calls.append(1) or {})
    warmer.set_busy_check(lambda: busy[0])
    assert warmer.request("new chat") is False
    busy[0] = False
    assert warmer.turn_ended() is False
    assert calls == []


def test_a_pick_stops_the_warm_up_of_the_model_it_replaces():
    job, release, calls = _gate_job({"seconds": 1.0})
    warmer = warmup.PrefixWarmer(job)
    warmer.request("startup")
    warmer.set_target("gemma4-it-e4b-FLM", "npu")

    warmer.request("model pick", fresh=True, model="Gemma-4-E4B-it-GGUF")

    assert warmer.cancel.is_set()
    release.set()
    deadline = time.monotonic() + 5
    while len(calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert warmer.wait(5)
    assert calls == [1, 1]


def test_a_pick_of_the_model_being_warmed_leaves_it_running():
    job, release, _calls = _gate_job({"seconds": 1.0})
    warmer = warmup.PrefixWarmer(job)
    warmer.request("startup")
    warmer.set_target("Gemma-4-E4B-it-GGUF", "gpu")
    warmer.request("model pick", fresh=True, model="user.gemma-4-e4b-it-gguf")
    assert not warmer.cancel.is_set()
    release.set()
    assert warmer.wait(5)


def test_a_failure_is_reported_and_retried_next_time(monkeypatch):
    warnings = []
    monkeypatch.setattr(
        warmup.logger, "warning", lambda msg, *a, **k: warnings.append(msg % a)
    )

    def boom():
        raise ConnectionError("Lemonade not reachable")

    warmer = warmup.PrefixWarmer(boom)
    warmer.request("a")
    warmer.wait(5)
    snap = warmer.snapshot()
    assert snap["state"] == warmup.FAILED
    assert "Lemonade not reachable" in snap["error"]
    assert warnings and "Warm-up (a) failed" in warnings[0]
    assert warmer.request("b") is True
    warmer.wait(5)
    assert warmer.snapshot()["error_cause"] is None


def test_a_model_server_that_stopped_mid_load_is_named_for_the_ui():
    from gaia.ui._chat_helpers import ModelServerStoppedError

    def boom():
        raise ModelServerStoppedError("The model server stopped while loading m.")

    warmer = warmup.PrefixWarmer(boom)
    warmer.request("model pick")
    warmer.wait(5)
    snap = warmer.snapshot()
    assert snap["state"] == warmup.FAILED
    assert snap["error_cause"] == "model_server_down"


def test_nothing_to_warm_is_skipped():
    warmer = warmup.PrefixWarmer(lambda: None)
    warmer.request("a")
    warmer.wait(5)
    assert warmer.snapshot()["state"] == warmup.SKIPPED


def test_a_turn_waits_for_the_running_warm_up(monkeypatch):
    job, release, _calls = _gate_job({"seconds": 1.0})
    warmer = warmup.PrefixWarmer(job)
    monkeypatch.setattr(warmup, "_warmer", warmer)
    warmer.request("a")

    waited = threading.Event()

    def turn():
        warmup.wait_for_warm_up(timeout=5)
        waited.set()

    t = threading.Thread(target=turn)
    t.start()
    assert not waited.wait(0.2), "the turn must not race the warm-up"
    release.set()
    t.join(5)
    assert waited.is_set()


def test_a_cloud_turn_does_not_wait_for_the_local_warm_up(monkeypatch):
    """It does not use the model the warm-up is loading (#6582)."""
    job, release, _calls = _gate_job({"seconds": 1.0})
    warmer = warmup.PrefixWarmer(job)
    monkeypatch.setattr(warmup, "_warmer", warmer)
    warmer.request("a")
    try:
        waited = threading.Event()

        def turn():
            warmup.wait_for_warm_up(timeout=5, model="fireworks.deepseek-v4p1-flash")
            waited.set()

        t = threading.Thread(target=turn)
        t.start()
        assert waited.wait(5), "the cloud turn waited on the local warm-up"
        assert not warmer.wait(0), "the warm-up should still be running"
    finally:
        release.set()
        warmer.wait(5)


def _warming(monkeypatch, target=None):
    job, release, _calls = _gate_job({"seconds": 1.0})
    warmer = warmup.PrefixWarmer(job)
    monkeypatch.setattr(warmup, "_warmer", warmer)
    warmer.request("a")
    if target:
        warmer.set_target(target, "gpu")
    return warmer, release


def _turn(model):
    waited = threading.Event()

    def run():
        warmup.wait_for_warm_up(timeout=5, model=model)
        waited.set()

    threading.Thread(target=run, daemon=True).start()
    return waited


@pytest.mark.parametrize("model", ["Qwen4-35B-A3B-GGUF", "user.qwen4-35b-a3b-gguf"])
def test_a_turn_on_the_warmed_model_waits_and_keeps_it(monkeypatch, model):
    warmer, release = _warming(monkeypatch, "Qwen4-35B-A3B-GGUF")
    waited = _turn(model)
    assert not waited.wait(0.3), "the turn must not race the warm-up"
    assert not warmer.cancel.is_set(), "the turn's own model must stay warming"
    release.set()
    assert waited.wait(5)
    assert warmer.snapshot()["state"] == warmup.READY


def test_a_default_model_turn_waits_for_the_warm_up(monkeypatch):
    warmer, release = _warming(monkeypatch, "Qwen4-35B-A3B-GGUF")
    waited = _turn(None)
    assert not waited.wait(0.3)
    assert not warmer.cancel.is_set()
    release.set()
    assert waited.wait(5)


def test_a_turn_on_another_local_model_stops_the_warm_up(monkeypatch):
    """Waiting would only end with the warm-up loading over the turn's model."""
    warmer, release = _warming(monkeypatch, "Qwen4-35B-A3B-GGUF")
    try:
        waited = _turn("Gemma-4-E4B-it-GGUF")
        assert waited.wait(5), "the turn waited on another model's warm-up"
        assert warmer.cancel.is_set()
    finally:
        release.set()
        warmer.wait(5)


def test_a_turn_on_another_model_waits_out_a_load_under_way(monkeypatch):
    """A load can't be stopped; starting the turn's own alongside it would find
    the memory still held and shrink the turn's window or refuse it."""
    warmer, release = _warming(monkeypatch, "Qwen4-35B-A3B-GGUF")
    warmer.set_phase("loading")
    try:
        waited = _turn("Gemma-4-E4B-it-GGUF")
        assert not waited.wait(0.3), "the turn raced the warm-up's model load"
        assert warmer.cancel.is_set(), "the warm-up must still stop after the load"
        release.set()
        assert waited.wait(5)
    finally:
        release.set()
        warmer.wait(5)


def test_a_cloud_turn_does_not_wait_out_a_local_load(monkeypatch):
    warmer, release = _warming(monkeypatch, "Qwen4-35B-A3B-GGUF")
    warmer.set_phase("loading")
    try:
        assert _turn("fireworks.deepseek-v4p1-flash").wait(5)
    finally:
        release.set()
        warmer.wait(5)


def test_a_turn_before_the_warm_up_names_its_model_stops_once_it_does(monkeypatch):
    warmer, release = _warming(monkeypatch)
    try:
        waited = _turn("Gemma-4-E4B-it-GGUF")
        assert not waited.wait(0.3), "the warmed model may still be the turn's"
        warmer.set_target("Qwen4-35B-A3B-GGUF", "gpu")
        assert waited.wait(5)
        assert warmer.cancel.is_set()
    finally:
        release.set()
        warmer.wait(5)


def test_a_cloud_turn_stops_the_local_warm_up(monkeypatch):
    warmer, release = _warming(monkeypatch, "Qwen4-35B-A3B-GGUF")
    try:
        assert _turn("fireworks.deepseek-v4p1-flash").wait(5)
        assert warmer.cancel.is_set()
    finally:
        release.set()
        warmer.wait(5)


def test_a_new_warm_up_forgets_the_last_turns_model(monkeypatch):
    job, release, _calls = _gate_job(None)
    warmer = warmup.PrefixWarmer(job)
    monkeypatch.setattr(warmup, "_warmer", warmer)
    warmer.request("a")
    warmer.set_target("Qwen4-35B-A3B-GGUF", "gpu")
    assert _turn("Gemma-4-E4B-it-GGUF").wait(5)
    release.set()
    warmer.wait(5)
    release.clear()
    assert warmer.request("b")
    try:
        warmer.set_target("Qwen4-35B-A3B-GGUF", "gpu")
        assert not warmer.cancel.is_set()
    finally:
        release.set()
        warmer.wait(5)


def test_the_status_names_the_model_and_device_being_loaded():
    job, release, _calls = _gate_job({"seconds": 1.0})
    warmer = warmup.PrefixWarmer(job)
    warmer.request("a")
    warmer.set_target("Qwen4-35B-A3B-GGUF", "gpu")
    snap = warmer.snapshot()
    assert (snap["model"], snap["device"]) == ("Qwen4-35B-A3B-GGUF", "gpu")
    release.set()
    warmer.wait(5)


def test_a_new_warm_up_forgets_the_last_model():
    warmer = warmup.PrefixWarmer(lambda: None)
    warmer.set_target("Gemma-4-E4B-it-GGUF", "gpu")
    warmer.request("a")
    warmer.wait(5)
    assert warmer.snapshot()["model"] is None


def test_no_warm_up_before_first_run_setup_finishes(monkeypatch, tmp_path):
    """It would load the floor model on a PC where setup picks another (#5181)."""
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    calls = []
    monkeypatch.setattr(warmup, "_warmer", warmup.PrefixWarmer(lambda: calls.append(1)))
    assert warmup.request_warm_up("startup") is False
    assert calls == []

    from gaia.ui.setup_runner import mark_initialized

    mark_initialized()
    assert warmup.request_warm_up("startup") is True
    warmup._warmer.wait(5)
    assert calls == [1]


class _Lemonade:
    """Lemonade's catalog and /system-info, as the device check reads them."""

    def __init__(self, recipe="llamacpp", default_backend="vulkan", error=None):
        self.recipe, self.default_backend, self.error = recipe, default_backend, error

    def list_models(self, show_all=False):
        if self.error:
            raise self.error
        return {"data": [{"id": "Qwen4-35B-A3B-GGUF", "recipe": self.recipe}]}

    def get_hardware_info(self, first_wait=None):
        return {"recipes": {"llamacpp": {"default_backend": self.default_backend}}}


@pytest.mark.parametrize(
    "lemonade, chosen, device",
    [
        (_Lemonade(default_backend="vulkan"), None, "gpu"),
        (_Lemonade(default_backend="rocm"), None, "gpu"),
        # A GPU in the PC doesn't mean the model runs there.
        (_Lemonade(default_backend="cpu"), None, "cpu"),
        (_Lemonade(default_backend="vulkan"), "cpu", "cpu"),
        (_Lemonade(default_backend=None), None, None),
        (_Lemonade(recipe="ryzenai-llm"), None, None),
    ],
)
def test_device_follows_the_llamacpp_backend(monkeypatch, lemonade, chosen, device):
    from gaia.llm import lemonade_client

    monkeypatch.setattr(lemonade_client, "preferred_llamacpp_backend", lambda: chosen)
    assert warmup._device_for(lemonade, "Qwen4-35B-A3B-GGUF") == device


def test_device_for_an_npu_model_and_an_unreachable_server():
    from gaia.llm.lemonade_client import LemonadeClientError

    assert warmup._device_for(_Lemonade(), "gemma4-it-e2b-FLM") == "npu"
    down = _Lemonade(error=LemonadeClientError("down"))
    assert warmup._device_for(down, "Qwen4-35B-A3B-GGUF") is None


class _NoAgentsRegistry:
    """A registry with the flagship registered that must never be built."""

    def get(self, name):
        return SimpleNamespace(is_sidecar=False)

    def resolve_model(self, name):
        return None

    def create_agent(self, *args, **kwargs):
        raise AssertionError("a skipped warm-up must not build the agent")


class _EmptyDb:
    def get_setting(self, key, default=None):
        return default


def test_a_catalog_cloud_model_is_never_warmed(monkeypatch):
    """A cloud model only the catalog names (no built-in prefix) costs nothing."""
    from gaia.llm import lemonade_client
    from gaia.ui import _chat_helpers as chat

    model = "acme.big-model"
    monkeypatch.setattr(chat, "_agent_registry", _NoAgentsRegistry())
    monkeypatch.setattr("gaia.ui.database.resolved_default_model", lambda: model)

    def catalog(self, name):
        monkeypatch.setattr(lemonade_client, "_CLOUD_MODELS", {model: {}})
        return {"id": name, "downloaded": True}

    monkeypatch.setattr(lemonade_client.LemonadeClient, "get_model_info", catalog)
    monkeypatch.setattr(lemonade_client, "_CLOUD_MODELS", {})
    assert warmup._warm_new_chat_prefix(_EmptyDb()) is None


def test_a_sidecar_flagship_is_loaded_but_never_built(monkeypatch, caplog):
    """The flagship runs in its daemon sidecar; chat relays to it.

    Building it here raised from the registry's stand-in factory and logged a
    traceback on every boot and every new chat. Its model is still loaded:
    skipping that left a model picked in the app unloaded until the next message.
    """
    from gaia.agents.registry import AgentRegistry
    from gaia.llm import lemonade_client
    from gaia.ui import _chat_helpers as chat

    registry = AgentRegistry()
    registry.register_sidecar("gaia", "GAIA", [])

    def must_not_build(*args, **kwargs):
        raise AssertionError("the warm-up built the sidecar agent in-process")

    monkeypatch.setattr(registry, "create_agent", must_not_build)
    monkeypatch.setattr(chat, "_agent_registry", registry)
    monkeypatch.setattr(warmup, "preload_skip_reason", lambda: None)
    monkeypatch.setattr(
        lemonade_client.LemonadeClient,
        "get_model_info",
        lambda self, name: {"id": name, "downloaded": True},
    )
    monkeypatch.setattr(warmup, "_device_for", lambda client, model: "gpu")
    monkeypatch.setattr(
        lemonade_client.LemonadeClient,
        "get_status",
        lambda self, **kw: lemonade_client.LemonadeStatus(
            running=True, loaded_models=[]
        ),
    )
    loaded, targets = [], []
    monkeypatch.setattr(
        chat,
        "_maybe_load_expected_model",
        lambda model, **kwargs: loaded.append(model),
    )
    with caplog.at_level(logging.INFO, logger=warmup.logger.name):
        result = warmup._warm_new_chat_prefix(
            _EmptyDb(), lambda model, device: targets.append((model, device))
        )
    model = warmup.new_chat_model(_EmptyDb(), registry)[0]
    assert loaded == [model]
    assert targets == [(model, "gpu")]
    assert result["primed"] is False
    assert not any(r.exc_info for r in caplog.records)


def test_a_sidecar_flagship_on_hybrid_loads_the_cheap_model(monkeypatch):
    """Lemonade has no model called hybrid; loading it failed the pick."""
    from gaia.agents.registry import AgentRegistry
    from gaia.llm import hybrid, lemonade_client
    from gaia.ui import _chat_helpers as chat

    registry = AgentRegistry()
    registry.register_sidecar("gaia", "GAIA", [])
    monkeypatch.setattr(chat, "_agent_registry", registry)
    monkeypatch.setattr(warmup, "preload_skip_reason", lambda: None)
    monkeypatch.setattr(warmup, "new_chat_model", lambda db, registry: ("hybrid", None))
    monkeypatch.setattr(
        hybrid,
        "start_model",
        lambda m, *a, **k: "gemma4-it-e4b-FLM" if m == "hybrid" else m,
    )
    monkeypatch.setattr(
        lemonade_client.LemonadeClient,
        "get_model_info",
        lambda self, name: {"id": name, "downloaded": True},
    )
    monkeypatch.setattr(
        lemonade_client.LemonadeClient,
        "get_status",
        lambda self, **k: lemonade_client.LemonadeStatus(
            running=True, loaded_models=[]
        ),
    )
    monkeypatch.setattr(warmup, "_device_for", lambda client, model: "npu")
    loaded = []
    monkeypatch.setattr(
        chat, "_maybe_load_expected_model", lambda model, **k: loaded.append(model)
    )
    warmup._warm_new_chat_prefix(_EmptyDb())
    assert loaded == ["gemma4-it-e4b-FLM"]


def test_a_sidecar_flagships_load_stops_for_a_turn_on_another_model(monkeypatch):
    from gaia.agents.registry import AgentRegistry
    from gaia.llm import lemonade_client
    from gaia.ui import _chat_helpers as chat

    registry = AgentRegistry()
    registry.register_sidecar("gaia", "GAIA", [])
    monkeypatch.setattr(chat, "_agent_registry", registry)
    monkeypatch.setattr(warmup, "preload_skip_reason", lambda: None)
    monkeypatch.setattr(
        lemonade_client.LemonadeClient,
        "get_model_info",
        lambda self, name: {"id": name, "downloaded": True},
    )
    monkeypatch.setattr(warmup, "_device_for", lambda client, model: "gpu")
    loaded = []
    monkeypatch.setattr(
        chat,
        "_maybe_load_expected_model",
        lambda model, **kwargs: loaded.append(model),
    )
    cancel = threading.Event()
    cancel.set()
    assert warmup._warm_new_chat_prefix(_EmptyDb(), None, cancel) is None
    assert loaded == []


def test_the_eval_cloud_provider_is_never_warmed(monkeypatch):
    from gaia.ui import _chat_helpers as chat

    monkeypatch.setenv("GAIA_EVAL_AGENT_PROVIDER", "claude")
    monkeypatch.setenv("GAIA_EVAL_CLAUDE_MODEL", "claude-sonnet-5")
    monkeypatch.setattr(chat, "_agent_registry", _NoAgentsRegistry())
    assert warmup._warm_new_chat_prefix(_EmptyDb()) is None


def test_a_turn_never_races_a_warm_up_that_overruns(monkeypatch):
    import threading

    from gaia.ui import warmup as warmup_mod

    release = threading.Event()
    warmer = warmup_mod.PrefixWarmer(lambda: release.wait(10) and None)
    monkeypatch.setattr(warmup_mod, "_warmer", warmer)
    try:
        assert warmer.request("test")
        with pytest.raises(TimeoutError, match="did not start"):
            warmup_mod.wait_for_warm_up(timeout=0.3)
    finally:
        release.set()


@pytest.fixture
def local_model(monkeypatch):
    """A local catalog with no resident model and a wheel registration.

    The wheel used to provide a Python agent. Neither it nor MCP servers
    should be started by warm-up, even when that registration still exists.
    """
    from gaia.llm import lemonade_client
    from gaia.ui import _chat_helpers as chat

    model = "Gemma-4-E4B-it-GGUF"
    monkeypatch.setattr(chat, "_agent_registry", _NoAgentsRegistry())
    monkeypatch.setattr("gaia.ui.database.resolved_default_model", lambda: model)
    monkeypatch.setattr(warmup, "preload_skip_reason", lambda: None)
    monkeypatch.setattr(warmup, "_device_for", lambda *_: "gpu")
    monkeypatch.setattr(
        lemonade_client.LemonadeClient,
        "get_model_info",
        lambda self, name: {"id": name, "downloaded": True},
    )
    status = lemonade_client.LemonadeStatus(running=True, loaded_models=[])
    monkeypatch.setattr(
        lemonade_client.LemonadeClient, "get_status", lambda self, **kw: status
    )
    return model, status


@pytest.mark.sidecar_preload
def test_first_native_turn_reuses_the_warm_up_model(local_model, monkeypatch):
    """Use the real warm-up and first-turn preflights against the same server."""
    from gaia.ui import _chat_helpers as chat

    model, status = local_model
    db = _EmptyDb()
    loaded = []

    def load(name, *args, loads=None, **kwargs):
        loaded.append(name)
        if loads is not None:
            loads.append({"model": name})
        status.loaded_models.append({"model_name": "user." + name.lower()})

    monkeypatch.setattr(chat, "_maybe_load_expected_model", load)
    result = warmup._warm_new_chat_prefix(db)
    assert result["loaded"] is True and result["primed"] is False
    assert loaded == [model]

    first, _ = chat.resolve_session_model(
        warmup.new_chat_session(),
        "gaia",
        db.get_setting("custom_model"),
        chat.get_agent_registry(),
    )
    assert first == model
    chat._load_for_sidecar_turn(first, None, threading.Event())
    assert loaded == [model]


def test_warm_up_preserves_a_resident_models_window(local_model, monkeypatch):
    from gaia.ui import _chat_helpers as chat

    model, status = local_model
    status.loaded_models.append({"id": model, "ctx_size": 4096})
    monkeypatch.setattr(
        chat,
        "_maybe_load_expected_model",
        lambda *a, **kw: pytest.fail("unexpected reload"),
    )
    result = warmup._warm_new_chat_prefix(_EmptyDb())
    assert result["loaded"] is False and result["primed"] is False
    assert status.loaded_models == [{"id": model, "ctx_size": 4096}]


def test_warm_up_never_downloads_a_missing_model(local_model, monkeypatch):
    from gaia.llm.lemonade_client import LemonadeClient

    monkeypatch.setattr(
        LemonadeClient,
        "get_model_info",
        lambda self, name: {"id": name, "downloaded": False},
    )
    monkeypatch.setattr(
        LemonadeClient, "get_status", lambda *a, **kw: pytest.fail("unexpected load")
    )
    assert warmup._warm_new_chat_prefix(_EmptyDb()) is None


def test_a_stop_when_the_target_is_named_prevents_loading(local_model, monkeypatch):
    from gaia.llm.lemonade_client import LemonadeClient

    monkeypatch.setattr(
        LemonadeClient, "get_status", lambda *a, **kw: pytest.fail("unexpected load")
    )
    cancel = threading.Event()
    result = warmup._warm_new_chat_prefix(
        _EmptyDb(), lambda model, device: cancel.set(), cancel
    )
    assert cancel.is_set() and result is None


def test_a_cancelled_model_load_is_skipped_instead_of_reported_ready(
    local_model, monkeypatch
):
    from gaia.ui import _chat_helpers as chat

    def stopped(name, *, cancel_event, loads):
        assert name == local_model[0]
        # The preflight can return without loading after waiting on the lease.
        cancel_event.set()

    monkeypatch.setattr(chat, "_maybe_load_expected_model", stopped)
    monkeypatch.setattr(warmup, "_warmer", None)
    warmer = warmup.configure(_EmptyDb())
    assert warmer.request("model pick")
    assert warmer.wait(5)
    assert warmer.cancel.is_set()
    assert warmer.snapshot()["state"] == warmup.SKIPPED
    # A skipped request must not debounce a subsequent model pick.
    assert warmer.request("retry")
    assert warmer.wait(5)
