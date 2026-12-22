# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The thinking switch a chat title or Auto mode check sends to a local model."""

from contextlib import nullcontext

import pytest

import gaia.daemon.broker_client as broker_client
import gaia.llm.lemonade_client as lc
from gaia.ui.side_call import ask_resident_model


def _sent(monkeypatch, model_id, local=True):
    """The kwargs ``ask_resident_model`` passes to ``chat_completions``."""
    sent = {}

    def chat_completions(self, model, messages, **kwargs):
        sent.update(kwargs)
        return {"choices": [{"message": {"content": "A title"}}]}

    monkeypatch.setattr(lc, "find_model_requirement", lambda _m: None)
    monkeypatch.setattr(broker_client, "model_lease", lambda *a, **k: nullcontext())
    monkeypatch.setattr(lc.LemonadeClient, "chat_completions", chat_completions)
    monkeypatch.setattr(
        lc.LemonadeClient,
        "health_check",
        lambda self: {"all_models_loaded": [{"model_name": model_id}]},
    )
    monkeypatch.setattr(lc.LemonadeClient, "slot_count", lambda self, _m: 1)
    ask_resident_model(
        model_id,
        "Title:",
        base_url="http://localhost:13305/api/v1",
        local=local,
        max_tokens=24,
        cloud_max_tokens=64,
        temperature=0.3,
        timeout=30,
    )
    return sent


@pytest.mark.parametrize(
    "model_id", ["Qwen4-35B-A3B-UD-Q4_K_XL-Loom", "user.Some-Model-GGUF"]
)
def test_an_unregistered_local_build_gets_thinking_off(monkeypatch, model_id):
    """Else the model reasons through the 24-token budget and names nothing."""
    sent = _sent(monkeypatch, model_id)
    assert sent["chat_template_kwargs"] == {"enable_thinking": False}


def test_a_name_merely_containing_loom_gets_no_switch(monkeypatch):
    assert "chat_template_kwargs" not in _sent(monkeypatch, "loom-chat-model")
