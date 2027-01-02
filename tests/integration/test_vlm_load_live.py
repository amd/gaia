# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A cold vision model loads once, at GAIA's context size, on a real Lemonade.

Unloads the vision model first. Needs it downloaded.
"""

import io
from unittest.mock import patch

import pytest
from PIL import Image

from gaia.llm.lemonade_client import (
    PIN_UNLOAD_SETTLE_DEADLINE_S,
    entry_ctx_size,
    resolve_ctx_size,
)
from gaia.llm.vlm_client import VLMClient


@pytest.mark.real_free_memory
@pytest.mark.usefixtures("require_lemonade")
def test_a_cold_extraction_loads_the_model_once():
    vlm = VLMClient()
    if not vlm.check_availability():
        pytest.skip(f"{vlm.vlm_model} is not downloaded")
    lemonade = vlm.client
    if lemonade.cloud_model_provider(vlm.vlm_model):
        pytest.skip(f"{vlm.vlm_model} is a cloud model, so nothing loads here")
    lemonade.unload_model(vlm.vlm_model, ignore_if_not_loaded=True)
    # /unload is asynchronous: a model still listed would skip the load below.
    lemonade._wait_model_state(
        vlm.vlm_model, present=False, deadline_s=PIN_UNLOAD_SETTLE_DEADLINE_S
    )

    png = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(png, format="PNG")
    with patch.object(lemonade, "load_model", wraps=lemonade.load_model) as load:
        vlm.extract_from_image(png.getvalue())
        vlm.extract_from_image(png.getvalue())
    expected = resolve_ctx_size(model=vlm.vlm_model, base_url=lemonade.base_url)

    assert [c.kwargs.get("ctx_size") for c in load.call_args_list] == [expected]
    status = lemonade.get_status(include_catalog=False)
    entry = lemonade._find_loaded_entry(status, vlm.vlm_model)
    assert entry is not None, f"{vlm.vlm_model} is not loaded"
    assert entry_ctx_size(entry) >= expected
