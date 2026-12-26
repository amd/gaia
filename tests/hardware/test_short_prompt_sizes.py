# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A prompt of any short length gets an answer from a freshly started model server.

llama.cpp builds a shader for each small prompt size, and AMD's Windows driver
has crashed compiling one. Run this after every
change of llama.cpp, Lemonade, driver or default model, with the driver's shader
cache off (``AMD_VK_USE_PIPELINE_CACHE=0`` in the *server's* environment): a
saved shader hides the crash. ``GAIA_SIZES_MODEL`` picks the model; the default is
the smallest one that crashed on every try.
"""

import os
import random

import pytest
import requests

from gaia.llm.lemonade_client import SMALL_DEFAULT_MODEL_NAME, LemonadeClient

# The server reads a prompt's last four tokens on their own: 44 gives pieces of 1 to 40.
SIZES = range(1, 45)


def _llama_server(client: LemonadeClient, model: str) -> str:
    """The address of the llama-server Lemonade started for *model*."""
    health = requests.get(f"{client.base_url}/health", timeout=30).json()
    for entry in health.get("all_models_loaded") or []:
        if entry.get("model_name", "").removeprefix("user.") == model:
            return entry["backend_url"].rstrip("/").removesuffix("/v1")
    raise AssertionError(f"{model} isn't loaded: {health}")


def test_every_short_prompt_size_is_answered(require_lemonade):
    model = os.environ.get("GAIA_SIZES_MODEL") or SMALL_DEFAULT_MODEL_NAME
    client = LemonadeClient(model=model)
    client.load_model(model, ctx_size=65536, prompt=False)
    server = _llama_server(client, model)
    # Token ids, so the size is exact; random, so no size is answered from the last one.
    pick = random.Random(1)
    for size in SIZES:
        body = {
            "prompt": [pick.randint(1000, 60000) for _ in range(size)],
            "n_predict": 1,
            "cache_prompt": False,
        }
        try:
            reply = requests.post(f"{server}/completion", json=body, timeout=120)
        except requests.ConnectionError as e:
            pytest.fail(f"{model} stopped on a prompt of {size} tokens: {e}")
        assert reply.status_code == 200, (size, reply.text[:300])
