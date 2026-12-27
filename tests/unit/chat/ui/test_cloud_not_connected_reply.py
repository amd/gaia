# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A relayed turn on a cloud model with no working key ends as a saved reply."""

import pytest

pytest.importorskip("fastapi")


def test_a_cloud_model_without_a_key_ends_the_turn_with_its_fix(monkeypatch):
    from gaia.llm import cloud_keys
    from gaia.ui._chat_helpers import _replay_cloud_key_for_relay

    monkeypatch.setattr(cloud_keys, "reconnect_provider", lambda provider: False)
    monkeypatch.setattr(cloud_keys, "provider_found_no_models", lambda provider: False)
    emitted = []
    sse = type("SSE", (), {"_emit": lambda self, event: emitted.append(event)})()

    assert _replay_cloud_key_for_relay(sse, "amd.some-model") is False

    (event,) = emitted
    assert event["fatal"] is True
    assert (
        "Reconnect AMD LLM Gateway under Settings > Models > Model provider"
        in event["content"]
    )
