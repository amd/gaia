# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""AMD's Windows Vulkan driver never gets the matrices it can crash on."""

import re
import struct
from unittest.mock import patch

import pytest

from gaia.llm import cpu_matrices
from gaia.llm.cpu_matrices import (
    cpu_placements,
    model_files,
    tensor_sizes,
    with_cpu_matrices,
    without_cpu_matrices,
)
from gaia.llm.lemonade_client import (
    CHAT_LLAMACPP_ARGS,
    COMPACT_LLAMACPP_ARGS,
    LemonadeClient,
    LemonadeClientError,
    users_llamacpp_args,
    with_gpu_token_embd,
    without_gpu_token_embd,
)

F32, F16, Q4, BF16 = 0, 1, 12, 30
MODEL = "user.Anything-GGUF"
HALF = [("blk.0.helper.weight", (2048, 128), BF16)]
AMD = {"amd_igpu": {"name": "AMD Radeon 8060S", "available": True}}
NVIDIA = {"nvidia_gpu": [{"name": "RTX", "available": True}]}


def _text(s):
    return struct.pack("<Q", len(s)) + s.encode()


def _gguf(tensors):
    """A header with a string, a list of strings and a number, as real files have."""
    out = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), 3)
    out += _text("general.architecture") + struct.pack("<I", 8) + _text("any")
    out += _text("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 2)
    out += _text("a") + _text("bc")
    out += _text("any.block_count") + struct.pack("<II", 4, 2)
    for name, shape, kind in tensors:
        out += _text(name) + struct.pack("<I", len(shape))
        out += struct.pack(f"<{len(shape)}Q", *shape) + struct.pack("<IQ", kind, 0)
    return out


@pytest.fixture
def hub(tmp_path):
    folder = tmp_path / "models--Org--Repo-GGUF" / "snapshots" / "abc"
    folder.mkdir(parents=True)
    (folder / "mmproj-F16.gguf").write_bytes(b"x")
    (folder / "Repo-Q8_0.gguf").write_bytes(b"x")
    (folder / "Repo-Q4_K_M.gguf").write_bytes(_gguf(HALF))
    return tmp_path


def test_every_half_precision_matrix_is_named_once_per_kind(tmp_path):
    path = tmp_path / "m.gguf"
    path.write_bytes(
        _gguf(
            [
                ("blk.0.new_kind.weight", (2560, 32), F16),
                ("blk.11.new_kind.weight", (2560, 32), F16),
                ("helper.weight", (2048, 128), BF16),
                ("blk.0.attn_q.weight", (2048, 2048), Q4),
                ("blk.0.norm.weight", (2048,), F16),
                ("scale.weight", (2048, 1), BF16),
                ("out.weight", (2048, 64), F32),
            ]
        )
    )
    assert cpu_placements([path]) == [
        "^blk[.][0-9]+[.]new_kind[.]weight$=CPU",
        "^helper[.]weight$=CPU",
    ]


def test_a_layer_stored_smaller_stays_on_the_gpu(tmp_path):
    path = tmp_path / "m.gguf"
    path.write_bytes(
        _gguf(
            [
                ("blk.0.attn_q.weight", (2048, 64), F16),
                ("blk.1.attn_q.weight", (2048, 64), Q4),
            ]
        )
    )
    assert cpu_placements([path]) == ["^blk[.]0[.]attn_q[.]weight$=CPU"]


def test_an_output_matrix_does_not_take_every_layers_output_along(tmp_path):
    path = tmp_path / "m.gguf"
    path.write_bytes(
        _gguf(
            [
                ("output.weight", (4096, 2048), F16),
                ("blk.0.attn_output.weight", (2048, 2048), Q4),
            ]
        )
    )
    (placed,) = cpu_placements([path])
    pattern = placed.removesuffix("=CPU")
    assert re.search(pattern, "output.weight")
    assert not re.search(pattern, "blk.0.attn_output.weight")
    sent = with_cpu_matrices(CHAT_LLAMACPP_ARGS, [placed])
    assert users_llamacpp_args({"recipe_options": {"llamacpp_args": sent}}) is None


def test_a_model_that_is_all_half_precision_stays_on_the_gpu(tmp_path):
    path = tmp_path / "m.gguf"
    path.write_bytes(
        _gguf([("blk.0.attn_q.weight", (8192, 16384), BF16), ("a.weight", (64, 64), 1)])
    )
    assert cpu_placements([path]) == []


@pytest.mark.parametrize(
    "body",
    [
        b"not a model",
        _gguf([("helper.weight", (2048, 128), BF16)])[:-20],
        b"GGUF" + struct.pack("<I", 3) + b"\xff" * 16,
    ],
)
def test_a_file_that_is_not_a_whole_model_is_an_error(tmp_path, body):
    path = tmp_path / "m.gguf"
    path.write_bytes(body)
    with pytest.raises(ValueError):
        tensor_sizes(path)


def test_the_downloaded_file_is_found_and_not_the_image_reader(hub):
    found = model_files("Org/Repo-GGUF:Q4_K_M", str(hub))
    assert [p.name for p in found] == ["Repo-Q4_K_M.gguf"]
    assert model_files(str(found[0]), "") == found
    assert model_files("Org/Other-GGUF:Q4_K_M", str(hub)) == []


@pytest.mark.parametrize("args", [CHAT_LLAMACPP_ARGS, COMPACT_LLAMACPP_ARGS])
@pytest.mark.parametrize("tables", [False, True])
def test_gaias_saved_flags_are_still_gaias(args, tables):
    # Read as the user's, they would stop every later GAIA flag update.
    before = with_gpu_token_embd(args) if tables else args
    sent = with_cpu_matrices(before, ["^a[.]weight$=CPU", "^b_2[.]weight$=CPU"])
    assert sent.count("--override-tensor") == 1
    assert without_cpu_matrices(sent) == before
    assert without_gpu_token_embd(without_cpu_matrices(sent)) == args
    assert users_llamacpp_args({"recipe_options": {"llamacpp_args": sent}}) is None


def _load(hub, **where):
    return _sent(hub, **where).get("llamacpp_args") or ""


def _sent(
    hub,
    *,
    backend="vulkan",
    devices=AMD,
    platform="win32",
    saved=None,
    own=True,
    download=None,
):
    client = LemonadeClient(verbose=False, base_url="http://localhost:13305/api/v1")
    entry = {
        "id": MODEL,
        "recipe": "llamacpp",
        "checkpoint": "Org/Repo-GGUF:Q4_K_M",
        "recipe_options": {"llamacpp_args": saved} if saved else {},
    }
    info = {
        "Physical Memory": "128 GB",
        "model_storage": {"free_bytes": 1 << 40, "path": str(hub)},
        "devices": devices,
        "recipes": {"llamacpp": {"default_backend": backend}},
    }
    sent = {}

    def post(_url, data, *_a, **_k):
        sent.clear()
        sent.update(data)
        if download and not download.is_file():
            raise LemonadeClientError(f"Model not found: {MODEL}")
        return {"status": "success"}

    def pull(**_k):
        download.write_bytes(_gguf(HALF))
        yield {"event": "complete"}

    with (
        patch.object(client, "list_models", return_value={"data": [entry]}),
        patch.object(client, "get_system_info", return_value=info),
        patch.object(client, "is_users_server", return_value=not own),
        patch.object(client, "_check_free_memory"),
        patch.object(client, "pull_model_stream", side_effect=pull),
        patch.object(client, "_post_load_with_transient_retry", side_effect=post),
        patch("gaia.llm.lemonade_embedded._models_dir", return_value=str(hub)),
        patch("gaia.llm.lemonade_client.sys.platform", platform),
    ):
        client.load_model(
            MODEL, ctx_size=65536, auto_download=bool(download), prompt=False
        )
    return sent


def test_a_windows_vulkan_load_on_amd_keeps_them_on_the_cpu(hub):
    assert _load(hub).endswith(
        "token_embd=Vulkan0,^blk[.][0-9]+[.]helper[.]weight$=CPU"
    )


@pytest.mark.parametrize(
    "where",
    [
        {"backend": "rocm"},
        {"backend": "cpu"},
        {"backend": "metal"},
        {"devices": NVIDIA},
        {"platform": "linux"},
    ],
)
def test_no_other_load_changes(hub, where):
    # One GPU under Vulkan keeps the token tables on it, whoever made it.
    vulkan = where.get("backend", "vulkan") == "vulkan"
    today = with_gpu_token_embd(CHAT_LLAMACPP_ARGS) if vulkan else CHAT_LLAMACPP_ARGS
    assert _load(hub, **where) == today


def test_a_model_without_such_matrices_starts_with_the_same_command(hub):
    model = hub / "models--Org--Repo-GGUF" / "snapshots" / "abc" / "Repo-Q4_K_M.gguf"
    model.write_bytes(_gguf([("blk.0.attn_q.weight", (2048, 2048), Q4)]))
    assert _load(hub) == with_gpu_token_embd(CHAT_LLAMACPP_ARGS)


def test_a_server_the_user_runs_gets_them_too_and_nothing_else(hub):
    # GAIA sends its chat flags there, and "CPU" is a place every llama.cpp has.
    assert _load(hub, own=False) == (
        f"{CHAT_LLAMACPP_ARGS} --override-tensor ^blk[.][0-9]+[.]helper[.]weight$=CPU"
    )


@pytest.mark.parametrize("named", [False, True])
def test_a_server_gaia_does_not_run_never_saves_them(hub, monkeypatch, named):
    monkeypatch.delenv("GAIA_LEMONADE_EMBEDDED", raising=False)
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    assert _sent(hub)["save_options"] is True
    if named:
        monkeypatch.setenv("LEMONADE_BASE_URL", "http://localhost:13305/api/v1")
    sent = _sent(hub, own=named)
    assert "^blk[.][0-9]+[.]helper[.]weight$=CPU" in sent["llamacpp_args"]
    assert "save_options" not in sent


def test_a_model_downloaded_by_the_load_gets_them_too(hub):
    model = hub / "models--Org--Repo-GGUF" / "snapshots" / "abc" / "Repo-Q4_K_M.gguf"
    model.unlink()
    assert "^blk[.][0-9]+[.]helper[.]weight$=CPU" in _load(hub, download=model)


def test_the_users_own_flags_are_left_alone(hub):
    assert _load(hub, saved="--parallel 2 -ot blk=CPU") == ""


def test_a_file_gaia_cannot_read_loads_as_usual_and_is_logged(hub, caplog):
    with patch.object(cpu_matrices, "tensor_sizes", side_effect=ValueError("broken")):
        assert _load(hub).endswith("token_embd=Vulkan0")
    assert "broken" in caplog.text


def test_only_the_named_matrices_match_the_placement(tmp_path):
    path = tmp_path / "mixed.gguf"
    path.write_bytes(
        _gguf(
            HALF
            + [
                ("blk.12.helper.weight", (1024, 64), F16),
                ("blk.12.helper_weight.weight", (8192, 4096), Q4),
                ("blk.0.helper.weight_scale", (8192, 4096), Q4),
                ("other.helper.weight", (8192, 4096), Q4),
            ]
        )
    )
    [placement] = cpu_placements([path])
    pattern = placement.removesuffix("=CPU")
    assert {n for n in tensor_sizes(path) if re.search(pattern, n)} == {
        "blk.0.helper.weight",
        "blk.12.helper.weight",
    }


@pytest.mark.parametrize(
    "flags", ["--parallel 1", CHAT_LLAMACPP_ARGS, "--ubatch-size 128"]
)
def test_a_saved_cpu_override_is_not_gaias_placement(flags):
    saved = f"{flags} --override-tensor output.weight=CPU"
    assert users_llamacpp_args({"recipe_options": {"llamacpp_args": saved}}) == saved
    assert without_gpu_token_embd(saved) == saved


def test_retry_after_repair_removes_a_stale_placement(hub):
    client = LemonadeClient(verbose=False, base_url="http://localhost:13305/api/v1")
    flags = with_gpu_token_embd(CHAT_LLAMACPP_ARGS)
    body = {"llamacpp_args": flags, "model_name": MODEL}
    files = model_files("Org/Repo-GGUF:Q4_K_M", str(hub))
    with patch.object(
        client, "_matrices_kept_on_cpu", side_effect=[cpu_placements(files), []]
    ):
        client._keep_matrices_on_cpu(body, MODEL, "vulkan")
        assert "=CPU" in body["llamacpp_args"]
        client._keep_matrices_on_cpu(body, MODEL, "vulkan")
    assert body["llamacpp_args"] == flags


@pytest.mark.parametrize(
    "custom",
    [
        "^blk[.][0-7][.]ffn_gate[.]weight$=CPU",
        "^a[.]weight$=CPU,token_embd=Vulkan0",
        "^b[.]weight$=CPU,^a[.]weight$=CPU",
        "^a.b[.]weight$=CPU",
    ],
)
def test_custom_pattern_on_standard_chat_flags_is_preserved(custom):
    saved = f"{CHAT_LLAMACPP_ARGS} --override-tensor {custom}"
    assert without_cpu_matrices(saved) == saved
    assert users_llamacpp_args({"recipe_options": {"llamacpp_args": saved}}) == saved


def test_cached_revisions_are_never_combined(hub):
    cache = hub / "models--Org--Repo-GGUF"
    other = cache / "snapshots" / "def" / "Repo-Q4_K_M.gguf"
    other.parent.mkdir()
    other.write_bytes(_gguf([("blk.0.helper.weight", (8192, 8192), Q4)]))
    with pytest.raises(ValueError, match="ambiguous"):
        model_files("Org/Repo-GGUF:Q4_K_M", str(hub))
    (cache / "refs").mkdir()
    (cache / "refs" / "main").write_text("def\n")
    files = model_files("Org/Repo-GGUF:Q4_K_M", str(hub))
    assert files == [other]
    assert cpu_placements(files) == []


def test_selects_one_complete_quantization_and_skips_extras(hub):
    root = hub / "models--Org--Repo-GGUF" / "snapshots" / "abc"
    for file in (
        "Repo-Q4_K_M-extra.gguf",
        "Repo-mmproj-Q4_K_M.gguf",
        "imatrix-Q4_K_M.gguf",
    ):
        (root / file).touch()
    expected = root / "Repo-Q4_K_M.gguf"
    assert model_files("Org/Repo-GGUF:Q4_K_M", str(hub)) == [expected]
    assert model_files("Org/Repo-GGUF:Q4", str(hub)) == []
    (root / "Other-Q4_K_M.gguf").touch()
    with pytest.raises(ValueError, match="ambiguous"):
        model_files("Org/Repo-GGUF:Q4_K_M", str(hub))
    assert model_files("Org/Repo-GGUF:Repo-Q4_K_M.gguf", str(hub)) == [expected]


def test_shards_must_be_complete_and_have_distinct_tensors(hub):
    root = hub / "models--Org--Repo-GGUF" / "snapshots" / "abc"
    first = root / "Repo-Q5_K_M-00001-of-00002.gguf"
    last = root / "Repo-Q5_K_M-00002-of-00002.gguf"
    first.write_bytes(_gguf(HALF))
    with pytest.raises(ValueError, match="incomplete"):
        model_files("Org/Repo-GGUF:Q5_K_M", str(hub))
    last.write_bytes(_gguf(HALF))
    files = model_files("Org/Repo-GGUF:Q5_K_M", str(hub))
    assert files == [first, last]
    assert model_files(str(first), "") == files
    with pytest.raises(ValueError, match="duplicate"):
        cpu_placements(files)
    last.write_bytes(_gguf([("blk.1.helper.weight", (1024, 64), F16)]))
    assert cpu_placements(files) == ["^blk[.][0-9]+[.]helper[.]weight$=CPU"]


@pytest.mark.parametrize(
    "requested, listed", [("user.Foo", "Foo"), ("Foo", "user.Foo")]
)
def test_short_prompt_probe_uses_the_requested_checkpoint(
    requested, listed, monkeypatch
):
    from tests.hardware import test_short_prompt_sizes as probe

    monkeypatch.setenv("GAIA_SIZES_MODEL", requested)
    with (
        patch.object(probe, "LemonadeClient") as constructor,
        patch.object(probe, "_models_dir", return_value="fixture"),
        patch.object(probe, "model_files", return_value=["fake.gguf"]) as files,
        patch.object(probe, "cpu_placements", return_value=[]),
        patch.object(probe.requests, "post") as post,
    ):
        client = constructor.return_value
        client.list_models.return_value = {
            "data": [
                {"id": "Other-" + requested, "checkpoint": "wrong"},
                {"id": listed, "checkpoint": "right"},
            ]
        }
        client.health_check.return_value = {
            "all_models_loaded": [
                {
                    "model_name": "user.Foo",
                    "recipe_options": {"llamacpp_args": ""},
                    "backend_url": "http://127.0.0.1:1/v1",
                },
            ]
        }
        post.return_value.status_code = 200
        probe.test_every_short_prompt_size_is_answered(True)
        files.assert_called_once_with("right", "fixture")
        assert post.call_count == len(probe.SIZES)
