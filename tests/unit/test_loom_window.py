# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A Loom model's window is fixed by its bundle, not set by ``/load``.

Lemonade 2026.50.10's Loom recipe takes no ``ctx_size``: a loaded entry carries
``recipe_options: {"loom_args": ""}`` and gives the window as
``max_context_window``. Reading only ``ctx_size`` made GAIA see no window, so
it sent ``/load`` before every call and the Agent UI took the model for a
broken auto-load. For llama.cpp, ``max_context_window`` is the model's ceiling
and must never be read as the loaded window.
"""

import sys
from pathlib import Path
from unittest.mock import patch

from gaia.llm.lemonade_client import LemonadeClient, LemonadeStatus, loaded_ctx_size
from gaia.llm.model_server_info import describe_loaded_model, entry_ctx_size

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "util"))
from check_lemonade_contract import check_loaded_model_shape  # noqa: E402

LOOM = "Qwen4-35B-A3B-Loom"


def _loom_entry(**overrides):
    # As a live Lemonade 2026.50.10 reports Qwen4-35B-A3B-Loom on a Strix Halo.
    entry = {
        "backend_alive": True,
        "checkpoint": "loom-fun/Qwen-Qwen4-35B-A3B-loom",
        "device": "gpu",
        "loaded": True,
        "max_context_window": 1048576,
        "model_name": LOOM,
        "recipe": "loom",
        "recipe_options": {"loom_args": ""},
        "status": "ready",
        "type": "llm",
    }
    entry.update(overrides)
    return entry


def _llamacpp_entry(options):
    return {
        "model_name": "Qwen4-35B-A3B-GGUF",
        "type": "llm",
        "device": "gpu",
        "recipe": "llamacpp",
        "recipe_options": options,
        "max_context_window": 262144,
    }


def test_a_loom_entry_reads_its_bundle_window():
    assert entry_ctx_size(_loom_entry()) == 1048576


def test_a_llamacpp_ceiling_is_never_read_as_its_window():
    assert entry_ctx_size(_llamacpp_entry({"ctx_size": 65536})) == 65536
    assert entry_ctx_size(_llamacpp_entry({})) is None


def test_a_loom_entry_without_a_window_reports_none():
    assert entry_ctx_size(_loom_entry(max_context_window=None)) is None
    assert entry_ctx_size(_loom_entry(max_context_window=True)) is None
    assert entry_ctx_size(_loom_entry(max_context_window=0)) is None


def test_loaded_ctx_size_and_the_status_view_read_the_loom_window():
    assert loaded_ctx_size([_loom_entry()], LOOM) == 1048576
    assert describe_loaded_model(_loom_entry(), {})["ctx_size"] == 1048576


def test_a_loaded_loom_model_is_not_reloaded():
    client = LemonadeClient(host="localhost", port=13305)
    status = LemonadeStatus(
        url="http://localhost:13305", running=True, loaded_models=[_loom_entry()]
    )
    with (
        patch.object(LemonadeClient, "get_status", return_value=status),
        patch.object(LemonadeClient, "load_model") as load,
        patch.object(LemonadeClient, "list_models") as listing,
    ):
        client._ensure_model_loaded(LOOM, auto_download=True)
    load.assert_not_called()
    listing.assert_not_called()


def test_the_contract_check_accepts_a_loom_entry():
    findings, checked = check_loaded_model_shape({"all_models_loaded": [_loom_entry()]})
    assert findings == []
    assert checked is True


def test_the_contract_check_reports_a_loom_entry_without_a_window():
    payload = {"all_models_loaded": [_loom_entry(max_context_window=None)]}
    findings, _ = check_loaded_model_shape(payload)
    assert len(findings) == 1 and "max_context_window" in findings[0]


def test_the_contract_check_still_requires_ctx_size_from_llamacpp():
    payload = {"all_models_loaded": [_llamacpp_entry({"llamacpp_backend": "vulkan"})]}
    findings, _ = check_loaded_model_shape(payload)
    assert len(findings) == 1 and "ctx_size" in findings[0]


def test_one_request_gets_its_parallel_share_of_the_window():
    """``-np 4`` without a unified KV cache gives each slot a quarter of ctx_size."""
    from gaia.llm.model_server_info import entry_request_window

    split = _llamacpp_entry({"ctx_size": 131072})
    split["parallel"] = {"requests": 4, "context_tokens": 32768, "kv": "per_request"}
    assert entry_request_window(split) == 32768
    # Reload decisions still compare the loaded ctx_size.
    assert entry_ctx_size(split) == 131072
    assert entry_request_window(_llamacpp_entry({"ctx_size": 65536})) == 65536
    assert entry_request_window(_loom_entry(parallel={"context_tokens": 0})) == 1048576


def test_your_own_server_budgets_one_requests_window():
    client = LemonadeClient(host="localhost", port=13305)
    entry = _llamacpp_entry({"ctx_size": 131072})
    entry["parallel"] = {"requests": 4, "context_tokens": 32768}
    status = LemonadeStatus(
        url="http://localhost:13305", running=True, loaded_models=[entry]
    )
    with (
        patch.object(LemonadeClient, "is_users_server", return_value=True),
        patch.object(LemonadeClient, "get_status", return_value=status),
    ):
        assert client.users_server_window("Qwen4-35B-A3B-GGUF") == 32768
