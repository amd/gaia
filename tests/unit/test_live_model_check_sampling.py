# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The live model checks send fixed sampling, so one unlucky sample can't fail them."""

import importlib.util
from pathlib import Path

LIVE_CHECKS = (
    Path(__file__).resolve().parents[1]
    / "integration"
    / "test_large_default_model_live.py"
)


def _load_live_checks():
    spec = importlib.util.spec_from_file_location("live_model_checks", LIVE_CHECKS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _RecordingClient:
    def __init__(self):
        self.calls = []

    def chat_completions(self, **kwargs):
        self.calls.append(kwargs)
        return {"choices": [{"message": {"content": "pong"}}]}


def test_chat_helper_sends_greedy_seeded_sampling():
    live = _load_live_checks()
    client = _RecordingClient()

    live._chat(client, [{"role": "user", "content": "hi"}], tools=[live.WEATHER_TOOL])
    live._chat(
        client,
        live.QUESTION,
        chat_template_kwargs={"reasoning_effort": "off"},
    )

    for sent in client.calls:
        assert sent["temperature"] == 0.0
        assert isinstance(sent["seed"], int)
        assert sent["model"] == live.MODEL
    assert client.calls[0]["tools"] == [live.WEATHER_TOOL]
    assert client.calls[1]["chat_template_kwargs"] == {"reasoning_effort": "off"}
