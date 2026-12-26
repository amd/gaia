# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A llama.cpp chat model loads with three slots and no host prompt cache.

With one slot, a side request carrying its own prompt (memory extraction)
first copied the conversation's KV cache to host RAM — 87s per switch for a
30K-token Qwen3-30B context on a Radeon 8060S — and the user's next turn
waited behind it. The third slot holds the full tool list primed, out of the
side jobs' way, for a session that moves to it.
"""

import json
import threading
from unittest.mock import MagicMock, patch

import pytest
import responses

from gaia.harness_modes import COMPACT_LLAMACPP_ARGS
from gaia.llm.lemonade_client import (
    CHAT_LLAMACPP_ARGS,
    CONVERSATION_SLOT,
    DEFAULT_EMBEDDING_MODEL,
    EMBEDDER_LLAMACPP_ARGS,
    FULL_TOOLS_SLOT,
    SIDE_SLOT,
    LemonadeAuthError,
    LemonadeClient,
    LemonadeClientError,
    users_llamacpp_args,
    with_gpu_token_embd,
)
from gaia.llm.providers.lemonade import LemonadeProvider

BASE = "http://localhost:13305/api/v1"
CATALOG = [
    {
        "id": "Qwen3-30B-A3B-Instruct-2507-GGUF",
        "recipe": "llamacpp",
        "downloaded": True,
    },
    {"id": "Qwen4-35B-A3B-GGUF", "recipe": "llamacpp", "downloaded": True},
    {"id": "gemma4-it-e2b-FLM", "recipe": "flm", "downloaded": True},
    {"id": "user.embeddinggemma-300m-GGUF", "recipe": "llamacpp", "downloaded": True},
]


@pytest.fixture
def client():
    return LemonadeClient(base_url=BASE, verbose=False)


def _sent_load(client, model, **kwargs):
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        rsps.add(responses.GET, f"{BASE}/models", json={"data": CATALOG})
        with patch.object(
            client, "_post_load_with_transient_retry", return_value={}
        ) as post:
            client.load_model(model, prompt=False, **kwargs)
    return post.call_args.args[1]


def test_a_llamacpp_chat_load_gets_three_slots_and_no_ram_cache(client):
    sent = _sent_load(client, "Qwen3-30B-A3B-Instruct-2507-GGUF", ctx_size=65536)
    assert sent["llamacpp_args"] == CHAT_LLAMACPP_ARGS
    for flag in ("--parallel 3", "--kv-unified", "--cache-ram 0"):
        assert flag in sent["llamacpp_args"]


def test_the_load_limits_context_checkpoints():
    # llama.cpp's default of 32 per slot let a long chat grow the server by
    # 0.6 GB (Gemma-4-E4B) to 2 GB (Qwen3.6-35B) of host RAM.
    flags = CHAT_LLAMACPP_ARGS.split()
    assert 0 < int(flags[flags.index("--ctx-checkpoints") + 1]) < 32


GPU = {"amd_igpu": {"name": "AMD Radeon(TM) 8060S Graphics", "available": True}}


def _system(backend, devices=GPU):
    return {"recipes": {"llamacpp": {"default_backend": backend}}, "devices": devices}


@pytest.mark.parametrize(
    "backend, devices, placed",
    [
        ("vulkan", GPU, True),
        ("cpu", GPU, False),
        ("rocm", GPU, False),
        ("metal", GPU, False),
        (None, GPU, False),
        # No GPU: Lemonade's Vulkan build runs on the CPU and has no Vulkan0.
        ("vulkan", {}, False),
        ("vulkan", {"amd_igpu": {"available": False}}, False),
        # Two GPUs: Vulkan0 may not be the one the model is on (#10106).
        (
            "vulkan",
            {**GPU, "amd_dgpu": [{"name": "AMD Radeon AI PRO R9700"}]},
            False,
        ),
    ],
)
def test_a_vulkan_chat_load_keeps_the_embedding_tables_on_the_gpu(
    client, backend, devices, placed
):
    # llama.cpp otherwise holds them in host RAM: 2.2 GB for Gemma-4-E4B. Any
    # other backend has no Vulkan0 buffer, and llama-server would not start.
    system = _system(backend, devices)
    with patch.object(client, "get_system_info", return_value=system):
        sent = _sent_load(client, "Qwen3-30B-A3B-Instruct-2507-GGUF", ctx_size=65536)
    expected = with_gpu_token_embd(CHAT_LLAMACPP_ARGS) if placed else CHAT_LLAMACPP_ARGS
    assert sent["llamacpp_args"] == expected


def test_the_users_backend_choice_decides_the_placement(client, monkeypatch):
    monkeypatch.setattr(
        "gaia.llm.lemonade_client.preferred_llamacpp_backend", lambda: "vulkan"
    )
    with patch.object(client, "get_system_info", return_value=_system("cpu")):
        sent = _sent_load(client, "Qwen3-30B-A3B-Instruct-2507-GGUF", ctx_size=65536)
    assert sent["llamacpp_backend"] == "vulkan"
    assert sent["llamacpp_args"] == with_gpu_token_embd(CHAT_LLAMACPP_ARGS)


def test_gaias_saved_flags_with_the_placement_are_not_the_users():
    # Read as the user's, they would stop every later GAIA flag update.
    saved = {
        "recipe_options": {"llamacpp_args": with_gpu_token_embd(CHAT_LLAMACPP_ARGS)}
    }
    assert users_llamacpp_args(saved) is None


def test_every_chat_load_reads_per_layer_tables_on_demand():
    # Qwen4's 11.5 GB per-layer table held 11.9 GB of RAM; read on demand, 0.6 GB.
    assert "--lazy-mode on" in CHAT_LLAMACPP_ARGS
    assert "--lazy-mode on" in COMPACT_LLAMACPP_ARGS


def test_only_the_main_token_table_goes_to_the_gpu():
    # Unanchored, the pattern also caught Qwen4's per-layer table, one tensor
    # larger than a Vulkan buffer, and llama-server could not start.
    assert "--override-tensor ^token_embd=Vulkan0" in with_gpu_token_embd("")


@pytest.mark.parametrize("model", ["Qwen4-35B-A3B-GGUF", "user.Qwen4-35B-A3B-GGUF"])
def test_qwen4_keeps_its_main_table_on_the_gpu_like_any_model(client, model):
    with patch.object(client, "get_system_info", return_value=_system("vulkan")):
        sent = _sent_load(client, model, ctx_size=262144)
    assert sent["llamacpp_args"] == with_gpu_token_embd(CHAT_LLAMACPP_ARGS)


def test_a_callers_own_args_for_qwen4_are_sent_unchanged(client):
    sent = _sent_load(
        client, "Qwen4-35B-A3B-GGUF", ctx_size=65536, llamacpp_args="--parallel 1"
    )
    assert sent["llamacpp_args"] == "--parallel 1"


def test_the_placement_is_added_once_and_never_over_a_users_override():
    once = with_gpu_token_embd(CHAT_LLAMACPP_ARGS)
    assert with_gpu_token_embd(once) == once
    assert with_gpu_token_embd("-ot blk=CPU") == "-ot blk=CPU"


def test_the_load_skips_llama_cpps_warm_up_run():
    # The warm-up left ~250 MB of GPU memory allocated per chat model, and the
    # first reply's first token came no sooner with it.
    assert "--no-warmup" in CHAT_LLAMACPP_ARGS.split()


def test_the_load_stores_the_kv_cache_at_8_bits():
    # Half the GPU memory of llama.cpp's 16-bit default; the agent evals for
    # context retention and tool selection scored the same with it.
    flags = CHAT_LLAMACPP_ARGS.split()
    assert flags[flags.index("--cache-type-k") + 1] == "q8_0"
    assert flags[flags.index("--cache-type-v") + 1] == "q8_0"


OLD_PLACEMENT = "--override-tensor token_embd=Vulkan0"
BEFORE_ON_DEMAND = (
    "--parallel 3 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5 "
    "--ctx-checkpoints 16 --no-warmup --cache-type-k q8_0 --cache-type-v q8_0"
)


@pytest.mark.parametrize(
    "previous",
    [
        "--parallel 3 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5 "
        "--ctx-checkpoints 16",
        "--parallel 3 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5 "
        f"--ctx-checkpoints 16 {OLD_PLACEMENT}",
        BEFORE_ON_DEMAND,
        f"{BEFORE_ON_DEMAND} {OLD_PLACEMENT}",
        "--parallel 1 --cache-ram 0 --ctx-checkpoints 2 "
        f"-ub 256 -b 256 -fa on -ctk q8_0 -ctv q8_0 {OLD_PLACEMENT}",
    ],
)
def test_gaias_previous_chat_flags_are_not_the_users(previous):
    # Saved by an older GAIA; read as the user's, they would block every update.
    assert users_llamacpp_args({"recipe_options": {"llamacpp_args": previous}}) is None


def test_the_load_has_a_slot_for_every_pinned_request():
    # llama.cpp defers a request for a slot it lacks until the caller gives up.
    flags = CHAT_LLAMACPP_ARGS.split()
    slots = int(flags[flags.index("--parallel") + 1])
    assert sorted((CONVERSATION_SLOT, SIDE_SLOT, FULL_TOOLS_SLOT)) == list(range(slots))


def test_each_slot_keeps_the_whole_memory_sized_window(client):
    # Without --kv-unified llama.cpp splits n_ctx across slots (n_ctx_seq =
    # n_ctx / n_parallel), silently halving the window the fit math sized.
    # Unified, all slots share one n_ctx-token pool: each sees the full window
    # and the KV memory is n_ctx tokens, which is what context_for_capacity charges.
    sent = _sent_load(client, "Qwen3-30B-A3B-Instruct-2507-GGUF", ctx_size=262144)
    flags = sent["llamacpp_args"].split()
    assert int(flags[flags.index("--parallel") + 1]) > 1
    assert "--kv-unified" in flags
    assert sent["ctx_size"] == 262144


@pytest.mark.parametrize(
    "model, kwargs",
    [
        # The caller's own flags win: the embedders tune their batch sizes.
        (
            "Qwen3-30B-A3B-Instruct-2507-GGUF",
            {"ctx_size": 8192, "llamacpp_args": "--ubatch-size 2048"},
        ),
        # Not a chat load: no context size was asked for.
        ("Qwen3-30B-A3B-Instruct-2507-GGUF", {}),
        ("gemma4-it-e2b-FLM", {"ctx_size": 32768}),
    ],
)
def test_other_loads_keep_their_flags(client, model, kwargs):
    sent = _sent_load(client, model, **kwargs)
    assert sent.get("llamacpp_args") == kwargs.get("llamacpp_args")


@pytest.mark.parametrize("system", ["Darwin", "Windows", "Linux"])
def test_an_embedder_load_never_saves_the_chat_flags(client, system):
    with (
        patch("gaia.llm.lemonade_client.platform.system", return_value=system),
        patch.object(client, "_default_llamacpp_backend", return_value="cpu"),
    ):
        sent = _sent_load(client, DEFAULT_EMBEDDING_MODEL, ctx_size=8192)
    assert sent["save_options"] is True
    assert sent["llamacpp_args"] == EMBEDDER_LLAMACPP_ARGS


def test_an_unreadable_catalog_loads_without_the_chat_flags(client, caplog):
    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, f"{BASE}/models", status=404)
        with patch.object(
            client, "_post_load_with_transient_retry", return_value={}
        ) as post:
            client.load_model(
                "Qwen3-30B-A3B-Instruct-2507-GGUF", ctx_size=65536, prompt=False
            )
    sent = post.call_args.args[1]
    assert sent == {
        "model_name": "Qwen3-30B-A3B-Instruct-2507-GGUF",
        "ctx_size": 65536,
        "save_options": True,
    }
    assert "without the multi-slot chat flags" in caplog.text


def test_an_auth_failure_on_the_catalog_still_fails_the_load(client):
    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, f"{BASE}/models", status=401)
        with patch.object(client, "_post_load_with_transient_retry") as post:
            with pytest.raises(LemonadeAuthError):
                client.load_model(
                    "Qwen3-30B-A3B-Instruct-2507-GGUF", ctx_size=65536, prompt=False
                )
    post.assert_not_called()


def test_a_known_recipe_reads_the_catalog_once_for_saved_args(client):
    # The recipe comes from the cache; the user's saved args are read fresh.
    client._model_metadata["Qwen3-30B-A3B-Instruct-2507-GGUF"] = {"recipe": "llamacpp"}
    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, f"{BASE}/models", json={"data": CATALOG})
        with patch.object(
            client, "_post_load_with_transient_retry", return_value={}
        ) as post:
            client.load_model(
                "Qwen3-30B-A3B-Instruct-2507-GGUF", ctx_size=65536, prompt=False
            )
        assert [c.request.url for c in rsps.calls if "/models" in c.request.url] == [
            f"{BASE}/models?show_all=true"
        ]
    assert post.call_args.args[1]["llamacpp_args"] == CHAT_LLAMACPP_ARGS


def _provider_sending(model):
    with patch("gaia.llm.providers.lemonade.LemonadeClient") as backend:
        backend.return_value.chat_completions.return_value = {
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]
        }
        backend.return_value.cloud_model_provider.side_effect = lambda m: (
            "fireworks" if m.startswith("fireworks.") else None
        )
        provider = LemonadeProvider(model=model)
        provider.chat([{"role": "user", "content": "q"}])
        return backend.return_value.chat_completions.call_args.kwargs


def test_a_local_request_is_pinned_to_the_conversation_slot():
    sent = _provider_sending("Qwen3-30B-A3B-Instruct-2507-GGUF")
    assert sent["id_slot"] == CONVERSATION_SLOT


def test_a_cloud_request_carries_no_slot():
    assert "id_slot" not in _provider_sending("fireworks.glm-5p3")


def test_memory_extraction_runs_on_the_side_slot():
    from gaia.agents.base.memory import MemoryMixin

    class Host(MemoryMixin):
        pass

    host = Host()
    host.chat = MagicMock()
    host.chat.send_messages.return_value = MagicMock(text="[]")
    assert host._extract_via_llm("My manager is Priya.", "Noted.", []) == []
    assert host.chat.send_messages.call_args.kwargs["id_slot"] == SIDE_SLOT
    assert SIDE_SLOT != CONVERSATION_SLOT


def test_every_background_memory_call_runs_on_the_side_slot():
    """Consolidation, reconciliation and skill distillation share these kwargs.

    Without a slot they landed on the conversation's, and the user's next turn
    re-read the whole ~19K-token prompt.
    """
    from gaia.agents.base.memory import MemoryMixin

    class Host(MemoryMixin):
        pass

    host = Host()
    host.chat = MagicMock(effective_model="Gemma-4-E4B-it-GGUF")
    assert host._side_request_kwargs()["id_slot"] == SIDE_SLOT


def _health(entry):
    return {"status": "ok", "all_models_loaded": [entry]}


@pytest.mark.parametrize(
    "entry, slots",
    [
        (
            {
                "model_name": "Qwen3-30B-A3B-Instruct-2507-GGUF",
                "launch_command": ["llama-server", "--port", "8001", "--parallel", "2"],
            },
            2,
        ),
        (
            {
                "model_name": "Qwen3-30B-A3B-Instruct-2507-GGUF",
                "recipe_options": {"llamacpp_args": CHAT_LLAMACPP_ARGS},
            },
            3,
        ),
        (
            {
                "id": "Qwen3-30B-A3B-Instruct-2507-GGUF",
                "launch_command": ["llama-server", "--parallel", "2"],
            },
            2,
        ),
        (
            {
                "model_name": "Qwen3-30B-A3B-Instruct-2507-GGUF",
                "launch_command": ["llama-server", "-np=3"],
            },
            3,
        ),
        # Loaded by another client without the chat flags.
        (
            {
                "model_name": "Qwen3-30B-A3B-Instruct-2507-GGUF",
                "launch_command": ["llama-server", "--port", "8001"],
                "recipe_options": {"ctx_size": 65536},
            },
            1,
        ),
        ({"model_name": "Gemma-4-E4B-it-GGUF", "launch_command": ["-np", "2"]}, 1),
    ],
)
def test_slot_count_reads_what_the_loaded_model_was_launched_with(client, entry, slots):
    with patch.object(client, "health_check", return_value=_health(entry)):
        assert client.slot_count("Qwen3-30B-A3B-Instruct-2507-GGUF") == slots


def _side_request(slots, slot=SIDE_SLOT):
    with patch("gaia.llm.providers.lemonade.LemonadeClient") as backend:
        backend.return_value.chat_completions.return_value = {
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]
        }
        backend.return_value.cloud_model_provider.return_value = None
        backend.return_value.slot_count.return_value = slots
        provider = LemonadeProvider(model="Qwen3-30B-A3B-Instruct-2507-GGUF")
        provider.chat([{"role": "user", "content": "q"}], id_slot=slot)
        return backend.return_value.chat_completions.call_args.kwargs


def test_a_side_request_uses_the_side_slot_when_the_model_has_one():
    assert _side_request(2)["id_slot"] == SIDE_SLOT


def test_a_side_request_never_pins_a_slot_a_one_slot_model_lacks():
    # llama.cpp defers a request for a missing slot until the caller gives up.
    assert _side_request(1)["id_slot"] == CONVERSATION_SLOT


def test_a_full_list_request_uses_its_slot_when_the_model_has_one():
    assert _side_request(3, slot=FULL_TOOLS_SLOT)["id_slot"] == FULL_TOOLS_SLOT


@pytest.mark.parametrize("slots", [1, 2])
def test_a_full_list_request_never_pins_a_slot_the_model_lacks(slots):
    # A model loaded before --parallel 3, or by another program, has fewer.
    sent = _side_request(slots, slot=FULL_TOOLS_SLOT)
    assert sent["id_slot"] == CONVERSATION_SLOT


# Side requests run on a background thread (memory extraction starts after the
# answer returns), so they can overlap the user's next turn. Two active requests
# on a unified KV pool can outgrow it, and llama.cpp then fails both with
# "Context size has been exceeded" rather than evicting one.


def _local_client():
    client = LemonadeClient(base_url=BASE, verbose=False)
    client._ensure_model_loaded = lambda *a, **k: None
    client._is_cloud_model = lambda model: False
    return client


def _held_post(release):
    active, peak, entered = [0], [0], threading.Semaphore(0)
    lock = threading.Lock()

    def post(*_args, **_kwargs):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        entered.release()
        release.wait(5)
        with lock:
            active[0] -= 1
        response = MagicMock(status_code=200)
        response.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
        return response

    return post, peak, entered


def test_a_side_request_waits_for_the_conversation_request():
    client = _local_client()
    release = threading.Event()
    post, peak, entered = _held_post(release)
    model = "Qwen3-30B-A3B-Instruct-2507-GGUF"
    with patch("gaia.llm.lemonade_client.requests.post", side_effect=post):
        turn = threading.Thread(
            target=client.chat_completions,
            kwargs={"model": model, "messages": [], "id_slot": CONVERSATION_SLOT},
        )
        side = threading.Thread(
            target=client.chat_completions,
            kwargs={"model": model, "messages": [], "id_slot": SIDE_SLOT},
        )
        turn.start()
        assert entered.acquire(timeout=5)
        side.start()
        assert not entered.acquire(timeout=0.3)
        release.set()
        turn.join(5)
        side.join(5)
    assert peak[0] == 1


def test_a_side_request_waits_for_a_conversation_stream_to_close():
    client = _local_client()
    side_entered = threading.Event()

    def chunks(**_kwargs):
        yield {"choices": [{"delta": {"content": "a"}}]}
        yield {"choices": [{"delta": {"content": "b"}}]}

    def side_post(*_args, **_kwargs):
        side_entered.set()
        response = MagicMock(status_code=200)
        response.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
        return response

    model = "Qwen3-30B-A3B-Instruct-2507-GGUF"
    with (
        patch.object(client, "_stream_chat_chunks", side_effect=chunks),
        patch("gaia.llm.lemonade_client.requests.post", side_effect=side_post),
    ):
        stream = client.chat_completions(model=model, messages=[], stream=True)
        next(stream)
        side = threading.Thread(
            target=client.chat_completions,
            kwargs={"model": model, "messages": [], "id_slot": SIDE_SLOT},
        )
        side.start()
        assert not side_entered.wait(0.3)
        stream.close()
        assert side_entered.wait(5)
        side.join(5)


def test_requests_to_different_models_do_not_wait_on_each_other():
    client = _local_client()
    release = threading.Event()
    post, peak, entered = _held_post(release)
    with patch("gaia.llm.lemonade_client.requests.post", side_effect=post):
        threads = [
            threading.Thread(
                target=client.chat_completions,
                kwargs={"model": model, "messages": []},
            )
            for model in ("Qwen3-30B-A3B-Instruct-2507-GGUF", "Gemma-4-E4B-it-GGUF")
        ]
        for t in threads:
            t.start()
        assert entered.acquire(timeout=5) and entered.acquire(timeout=5)
        release.set()
        for t in threads:
            t.join(5)
    assert peak[0] == 2


@pytest.mark.parametrize(
    "message",
    ["Context size has been exceeded.", "failed to find free space in the KV cache"],
)
def test_an_exhausted_kv_pool_is_not_a_context_overflow(message):
    """Concurrent requests outgrew the shared pool; the conversation did not."""
    from gaia.llm.lemonade_client import is_context_overflow_error
    from gaia.llm.providers.lemonade import (
        LemonadeKVCacheSharedError,
        _classify_lemonade_response,
        classify_lemonade_exception,
    )

    envelope = {"error": {"code": 500, "message": message, "type": "server_error"}}
    raw = f"Error in chat completions (status 500): {json.dumps(envelope)}"
    assert not is_context_overflow_error(raw)
    assert isinstance(
        classify_lemonade_exception(LemonadeClientError(raw)),
        LemonadeKVCacheSharedError,
    )
    classified, is_error = _classify_lemonade_response(envelope)
    assert is_error and isinstance(classified, LemonadeKVCacheSharedError)
    assert classified.retryable


@pytest.mark.parametrize(
    "base_url",
    ["http://192.168.1.50:13305/api/v1", "http://gpu-box.lan:13305/api/v1"],
)
def test_a_server_on_another_pc_gets_no_vulkan0_placement(base_url):
    # GAIA can't see that PC's devices or driver limits; a wrong Vulkan0 stops
    # llama-server from starting there (#10106, #10107).
    remote = LemonadeClient(base_url=base_url, verbose=False)
    with patch.object(remote, "get_system_info", return_value=_system("vulkan")):
        assert remote._token_tables_go_on_gpu("vulkan") is False


def test_the_users_own_server_gets_no_vulkan0_placement(client, monkeypatch):
    monkeypatch.setattr(type(client), "is_users_server", lambda self: True)
    with patch.object(client, "get_system_info", return_value=_system("vulkan")):
        assert client._token_tables_go_on_gpu("vulkan") is False


def test_gaias_own_server_with_one_gpu_keeps_the_placement(client):
    with patch.object(client, "get_system_info", return_value=_system("vulkan")):
        assert client._token_tables_go_on_gpu("vulkan") is True


@pytest.mark.parametrize("saved_backend", ["cpu", "rocm", "metal"])
def test_a_saved_non_vulkan_backend_gets_no_vulkan0_placement(client, saved_backend):
    """A model with a non-Vulkan backend saved in Lemonade must not get Vulkan0."""
    catalog = [
        {
            "id": "Qwen3-30B-A3B-Instruct-2507-GGUF",
            "recipe": "llamacpp",
            "recipe_options": {"llamacpp_backend": saved_backend},
        }
    ]
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        rsps.add(responses.GET, f"{BASE}/models", json={"data": catalog})
        with (
            patch.object(client, "get_system_info", return_value=_system("vulkan")),
            patch.object(
                client, "_post_load_with_transient_retry", return_value={}
            ) as post,
        ):
            client.load_model(
                "Qwen3-30B-A3B-Instruct-2507-GGUF", ctx_size=65536, prompt=False
            )
    sent = post.call_args.args[1]
    assert sent["llamacpp_args"] == CHAT_LLAMACPP_ARGS
    assert "--override-tensor" not in sent["llamacpp_args"]
