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
import sys

import pytest
import requests

from gaia.llm.cpu_matrices import cpu_placements, model_files
from gaia.llm.lemonade_client import (
    SMALL_DEFAULT_MODEL_NAME,
    LemonadeClient,
    _find_catalog_entry,
    _model_ids_match,
)
from gaia.llm.lemonade_embedded import _models_dir

# The server reads a prompt's last four tokens on their own: 44 gives pieces of 1 to 40.
SIZES = range(1, 45)


def _loaded(client: LemonadeClient, model: str) -> dict:
    """Lemonade's entry for the running *model*: its address and flags."""
    health = client.health_check()
    for entry in health.get("all_models_loaded") or []:
        if _model_ids_match(entry.get("model_name"), model):
            return entry
    raise AssertionError(f"{model} isn't loaded: {health}")


def test_every_short_prompt_size_is_answered(require_lemonade):
    model = os.environ.get("GAIA_SIZES_MODEL") or SMALL_DEFAULT_MODEL_NAME
    client = LemonadeClient(model=model)
    # Setup starts an empty server. Pull without loading so a warm model
    # cannot hide the flags supplied by the first GAIA load.
    client.pull_model(model, timeout=1200)
    client.load_model(model, ctx_size=65536, prompt=False)
    listed = client.list_models(show_all=True)["data"]
    entry = _find_catalog_entry(listed, model)
    assert entry and entry.get("checkpoint"), f"No checkpoint listed for {model}"
    files = model_files(entry["checkpoint"], _models_dir())
    assert files, (
        f"GAIA can't find {model}'s file in {_models_dir() or 'the default folder'}, so "
        "this would test a load without its fix. Set HF_HUB_CACHE to Lemonade's folder."
    )
    loaded = _loaded(client, model)
    if sys.platform == "win32":
        flags = loaded["recipe_options"]["llamacpp_args"]
        expected = cpu_placements(files)
        if _model_ids_match(model, SMALL_DEFAULT_MODEL_NAME):
            assert expected, f"{model} has no CPU placements to verify"
        missing = [p for p in expected if p not in flags]
        assert not missing, f"{model} was loaded without {missing}: {flags}"
    server = loaded["backend_url"].rstrip("/").removesuffix("/v1")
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
