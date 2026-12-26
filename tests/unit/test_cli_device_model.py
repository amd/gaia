# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What `gaia chat --device` / `gaia prompt --device` actually load.

#10896: the relay path (no agent package in-process) refused --device outright.
#10898: --device gpu|cpu always loaded Gemma, ignoring this PC's default_model.
CPU is an untested backend, so --device cpu is refused unless it is what loads.
"""

import asyncio
import json

import pytest

from gaia import cli
from gaia import config as config_mod

NPU_AND_GPU = {"amd_npu": {"available": True}, "amd_igpu": {"available": True}}
GPU_ONLY = {"amd_npu": {"available": False}, "amd_igpu": {"available": True}}


def _save_config(**values):
    config_mod.GAIA_CONFIG_FILE.write_text(json.dumps(values), encoding="utf-8")


@pytest.fixture
def lemonade(monkeypatch):
    """A Lemonade that reports *devices* and records nothing else."""
    state = {"devices": NPU_AND_GPU}

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def get_system_info(self, *args, **kwargs):
            return {"devices": state["devices"]}

    monkeypatch.setattr("gaia.llm.lemonade_client.LemonadeClient", _Client)
    return state


@pytest.fixture
def relay_calls(monkeypatch):
    seen = []

    class _Outcome:
        exit_code = 0

    def run_query(agent_id, query, **kwargs):
        seen.append(kwargs)
        return _Outcome()

    monkeypatch.setattr("gaia.daemon.agent_query.run_query", run_query)
    return seen


@pytest.mark.parametrize(
    "default_model, device, expected",
    [
        ("Qwen3.5-2B-GGUF", "gpu", "Qwen3.5-2B-GGUF"),
        ("Qwen4-35B-A3B-GGUF", "gpu", "Qwen4-35B-A3B-GGUF"),
        ("Qwen4-35B-A3B-GGUF", "npu", "gemma4-it-e4b-FLM"),
        ("qwen4-35b-a3b-FLM", "npu", "qwen4-35b-a3b-FLM"),
        ("gemma4-it-e4b-FLM", "gpu", "Gemma-4-E4B-it-GGUF"),
    ],
)
def test_device_runs_this_pcs_model(
    lemonade, relay_calls, default_model, device, expected
):
    _save_config(default_model=default_model)
    assert cli._gaia_chat_relay({"query": "hi", "device": device}) == 0
    [kwargs] = relay_calls
    assert kwargs["model"] == expected


def test_explicit_model_wins_over_device(lemonade, relay_calls):
    _save_config(default_model="Qwen4-35B-A3B-GGUF")
    assert cli._gaia_chat_relay({"query": "hi", "device": "npu", "model": "m"}) == 0
    assert relay_calls[0]["model"] == "m"


def test_relay_npu_missing_fails_loudly(lemonade, relay_calls, capsys):
    lemonade["devices"] = GPU_ONLY
    with pytest.raises(SystemExit) as exc:
        cli._gaia_chat_relay({"query": "hi", "device": "npu"})
    assert exc.value.code == 1
    assert "NPU not available" in capsys.readouterr().err
    assert relay_calls == []


def _prompt_model(monkeypatch, **kwargs):
    """The model `gaia prompt` hands to Lemonade setup, stopping right there."""
    loaded = []

    def init(**init_kwargs):
        loaded.append(init_kwargs["model"])
        return False, None

    monkeypatch.setattr(cli, "initialize_lemonade_for_agent", init)
    with pytest.raises(SystemExit):
        asyncio.run(cli.async_main("prompt", message="hi", **kwargs))
    return loaded


def test_prompt_device_gpu_loads_default_model(lemonade, monkeypatch):
    _save_config(default_model="Qwen3.5-2B-GGUF")
    assert _prompt_model(monkeypatch, device="gpu") == ["Qwen3.5-2B-GGUF"]


@pytest.mark.parametrize("action", ["prompt", "chat"])
@pytest.mark.parametrize(
    "saved, step",
    [
        ({}, "experimental_backends true"),
        ({"experimental_backends": True}, "llamacpp_backend cpu"),
    ],
)
def test_device_cpu_is_refused_until_chosen(
    lemonade, monkeypatch, capsys, action, saved, step
):
    _save_config(**saved)
    loaded = []
    monkeypatch.setattr(
        cli,
        "initialize_lemonade_for_agent",
        lambda **kw: loaded.append(kw) or (False, None),
    )
    with pytest.raises(SystemExit) as exc:
        asyncio.run(cli.async_main(action, message="hi", query="hi", device="cpu"))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "--device cpu" in err and step in err
    assert loaded == []


def test_device_cpu_runs_once_cpu_backend_is_chosen(lemonade, monkeypatch):
    _save_config(
        experimental_backends=True,
        llamacpp_backend="cpu",
        default_model="Qwen3.5-2B-GGUF",
    )
    assert _prompt_model(monkeypatch, device="cpu") == ["Qwen3.5-2B-GGUF"]
