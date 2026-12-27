# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Live proof that the large default model works on this machine's Lemonade.

Runs on the Strix Halo eval lanes before the scenarios of a run whose model under
test is the large default (``eval_flagship.yml``). Opt in with
``GAIA_LIVE_MODEL_CHECKS=1``; ``GAIA_LIVE_MODEL`` names another model to check.
Without it they skip, as every ``require_lemonade`` test does when no server
runs. Once opted in, a missing server or model, or one that will not load,
fails: it never skips.
"""

import base64
import json
import os
import struct
import zlib

import pytest

from gaia.llm.lemonade_client import (
    GPU_CTX_SIZE,
    LARGE_DEFAULT_MODEL_NAME,
    LemonadeClient,
    find_model_requirement,
    loaded_ctx_size,
    resolve_ctx_size,
)

pytestmark = [pytest.mark.integration, pytest.mark.real_model]

MODEL = os.environ.get("GAIA_LIVE_MODEL", "").strip() or LARGE_DEFAULT_MODEL_NAME
# Thinking spends tokens before the answer; leave it room so a reply is not cut off.
REPLY_TOKENS = 4096
# Greedy and seeded, so a failure means the model can't do it, not one unlucky sample.
SAMPLING = {"temperature": 0.0, "seed": 42}

WEATHER_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Current weather for a city.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string", "description": "City name"}},
            "required": ["city"],
        },
    },
}


@pytest.fixture
def client(request):
    if os.environ.get("GAIA_LIVE_MODEL_CHECKS") != "1":
        request.getfixturevalue("require_lemonade")
        pytest.skip("Opt in with GAIA_LIVE_MODEL_CHECKS=1")
    # Opted in, an unreachable server is a failure, not a skip.
    if not request.getfixturevalue("lemonade_available"):
        pytest.fail(
            "Lemonade is not reachable at LEMONADE_BASE_URL "
            f"({os.environ.get('LEMONADE_BASE_URL', 'default')}). Start it, or "
            "unset GAIA_LIVE_MODEL_CHECKS to skip these checks."
        )
    lemonade = LemonadeClient(verbose=False)
    entry = next(
        (
            m
            for m in lemonade.list_models(show_all=True).get("data", [])
            if m.get("id") == MODEL
        ),
        None,
    )
    assert entry is not None, (
        f"{MODEL} is not in this Lemonade's catalog. It is a built-in from "
        "Lemonade 2026.50.3; check the server version (GET /api/v1/health)."
    )
    assert entry.get("downloaded"), (
        f"{MODEL} is not downloaded. Pull it first: POST /api/v1/pull "
        f'{{"model_name": "{MODEL}"}}.'
    )
    return lemonade


def _chat(client, messages, **kwargs):
    response = client.chat_completions(
        model=MODEL,
        messages=messages,
        max_completion_tokens=REPLY_TOKENS,
        **SAMPLING,
        **kwargs,
    )
    return response["choices"][0]["message"]


def _red_png(size: int = 64) -> str:
    """A solid red PNG as a data URL, built without an imaging library."""
    row = b"\x00" + b"\xff\x00\x00" * size

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(row * size))
        + chunk(b"IEND", b"")
    )
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def test_registered_as_a_builtin_that_reads_images_and_calls_tools(client):
    entry = next(
        m for m in client.list_models(show_all=True)["data"] if m.get("id") == MODEL
    )
    labels = set(entry.get("labels") or [])
    assert {"vision", "tool-calling"} <= labels, labels
    # A built-in is pulled by name; GAIA sends no registration for it (#1655).
    assert find_model_requirement(MODEL).pull_kwargs() == {}


def test_loads_at_the_window_gaia_asks_for(client):
    client._ensure_model_loaded(MODEL)
    expected = resolve_ctx_size(MODEL, base_url=client.base_url)
    loaded = loaded_ctx_size(client.health_check().get("all_models_loaded"), MODEL)
    assert loaded == expected, f"loaded at {loaded}, GAIA asked for {expected}"
    assert GPU_CTX_SIZE <= loaded <= find_model_requirement(MODEL).max_ctx_size


def test_answers_a_chat(client):
    message = _chat(
        client, [{"role": "user", "content": "Reply with the single word: pong"}]
    )
    assert "pong" in (message.get("content") or "").lower(), message


def test_calls_a_tool(client):
    message = _chat(
        client,
        [{"role": "user", "content": "What is the weather in Paris right now?"}],
        tools=[WEATHER_TOOL],
    )
    calls = message.get("tool_calls") or []
    assert calls, f"no tool call: {message}"
    call = calls[0]["function"]
    assert call["name"] == "get_weather"
    assert "paris" in json.loads(call["arguments"])["city"].lower()


def test_reads_an_image(client):
    message = _chat(
        client,
        [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": _red_png()}},
                    {
                        "type": "text",
                        "text": "What colour fills this image? Answer in one word.",
                    },
                ],
            }
        ],
    )
    assert "red" in (message.get("content") or "").lower(), message


QUESTION = [
    {
        "role": "user",
        "content": "What is 17 * 23 - 19? Answer with the number only.",
    }
]


def test_reasoning_effort_off_answers_without_thinking(client):
    message = _chat(client, QUESTION, chat_template_kwargs={"reasoning_effort": "off"})
    assert not (message.get("reasoning_content") or "").strip(), message
    assert "372" in (message.get("content") or ""), message


def test_thinking_switched_off_answers_without_thinking(client):
    message = _chat(client, QUESTION, chat_template_kwargs={"enable_thinking": False})
    assert not (message.get("reasoning_content") or "").strip(), message
    assert "372" in (message.get("content") or ""), message


def test_reasoning_effort_high_thinks_first(client):
    message = _chat(client, QUESTION, chat_template_kwargs={"reasoning_effort": "high"})
    assert (message.get("reasoning_content") or "").strip(), message
    assert "372" in (message.get("content") or ""), message
