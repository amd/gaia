# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Local models added from a pasted Hugging Face link (gaia.llm.custom_models).

Hugging Face and GitHub are faked at ``_http_get``; the repo payload mirrors
the shape of ``/api/models/<repo>?blobs=true`` and the architecture source the
layout of llama.cpp's ``src/llama-arch.cpp``.
"""

import json
import struct
import tracemalloc

import pytest
import requests

from gaia import config as config_mod
from gaia.llm import custom_models as cm
from gaia.llm.lemonade_client import find_model_requirement

ARCH_SOURCE = """
static const std::map<llm_arch, const char *> LLM_ARCH_NAMES = {
    { LLM_ARCH_LLAMA,            "llama"            },
    { LLM_ARCH_QWEN3,            "qwen3"            },
    { LLM_ARCH_GEMMA4,           "gemma4"           },
    { LLM_ARCH_UNKNOWN,          "(unknown)"        },
};
"""

TEMPLATE = "{% if tools %}<tools>{% endif %}{{ m.reasoning_content }}<|assistant|>"

SYSTEM_INFO = {
    "Physical Memory": "32.00 GB",
    "model_storage": {"free_bytes": 500e9},
    "recipes": {
        "llamacpp": {
            "default_backend": "vulkan",
            "backends": {
                "vulkan": {"state": "installed", "version": "b10825"},
                "rocm": {"state": "installable", "version": "b10820"},
            },
        }
    },
}


def _repo(arch="qwen3", template=TEMPLATE, siblings=None, **extra):
    gb = 10**9
    return {
        "id": "unsloth/Tiny-GGUF",
        "gated": False,
        "disabled": False,
        "gguf": {
            "architecture": arch,
            "context_length": 40960,
            "chat_template": template,
        },
        "siblings": (
            siblings
            if siblings is not None
            else [
                {"rfilename": "README.md", "size": 100},
                {"rfilename": "Tiny-Q4_K_M.gguf", "size": 3 * gb},
                {"rfilename": "Tiny-Q8_0.gguf", "size": 6 * gb},
                {"rfilename": "Tiny-UD-Q2_K_XL.gguf", "size": 2 * gb},
                {"rfilename": "BF16/Tiny-BF16-00001-of-00002.gguf", "size": 20 * gb},
                {"rfilename": "BF16/Tiny-BF16-00002-of-00002.gguf", "size": 20 * gb},
                {"rfilename": "imatrix_unsloth.gguf_file", "size": gb},
                {"rfilename": "mmproj-F32.gguf", "size": gb // 2},
                {"rfilename": "mmproj-F16.gguf", "size": gb // 4},
            ]
        ),
        **extra,
    }


class _Resp:
    def __init__(self, status, body=None, text=""):
        self.status_code = status
        self._body = body
        self.text = text

    def json(self):
        return self._body


class _FileResp:
    """A streamed GGUF download; counts the bytes read from it."""

    def __init__(self, status, data, error=None):
        self.status_code, self._data, self._error = status, data, error
        self.read, self.closed = 0, False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def iter_content(self, chunk_size):
        for i in range(0, len(self._data), chunk_size):
            chunk = self._data[i : i + chunk_size]
            self.read += len(chunk)
            yield chunk
        if self._error:
            raise self._error


def _gguf_str(text):
    raw = text.encode()
    return struct.pack("<Q", len(raw)) + raw


def _gguf_file(arch="qwen3", template=TEMPLATE, context=40960, tokens=50_000):
    """A GGUF header laid out as llama.cpp writes it: token lists, then template."""
    kv = []
    if arch:
        kv.append(_gguf_str("general.architecture") + struct.pack("<I", 8))
        kv[-1] += _gguf_str(arch)
    if context:
        kv.append(_gguf_str(f"{arch}.context_length"))
        kv[-1] += struct.pack("<II", 4, context)
    kv.append(_gguf_str("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, tokens))
    kv[-1] += b"".join(_gguf_str(f"token{i}") for i in range(tokens))
    kv.append(_gguf_str("tokenizer.ggml.token_type"))
    kv[-1] += struct.pack("<IIQ", 9, 5, tokens) + bytes(4 * tokens)
    kv.append(_gguf_str("tokenizer.ggml.add_bos_token") + struct.pack("<I?", 7, True))
    if template:
        kv.append(_gguf_str("tokenizer.chat_template") + struct.pack("<I", 8))
        kv[-1] += _gguf_str(template)
    return b"GGUF" + struct.pack("<IQQ", 3, 10, len(kv)) + b"".join(kv)


@pytest.fixture
def web(monkeypatch, tmp_path):
    """Hugging Face and GitHub, faked; records every URL fetched."""
    state = {"repo": _repo(), "repo_status": 200, "arch": ARCH_SOURCE, "urls": []}

    def get(url, headers=None, *, stream=False):
        state["urls"].append(url)
        if "/resolve/main/" in url and "file" in state:
            # Unstreamed, or without a range, this would download the whole model.
            assert stream and headers["Range"].startswith("bytes=0-")
            return state["file"]
        if url.startswith("https://huggingface.co/api/models/"):
            return _Resp(state["repo_status"], state["repo"])
        if url.startswith("https://raw.githubusercontent.com/ggml-org/llama.cpp/"):
            return _Resp(200, text=state["arch"])
        raise AssertionError(f"unexpected fetch {url}")

    monkeypatch.setattr(cm, "_http_get", get)
    monkeypatch.setattr(cm, "_arch_cache_path", lambda tag: tmp_path / f"{tag}.json")
    return state


@pytest.fixture
def config_file(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", path)
    return path


def _inspect(url="https://huggingface.co/unsloth/Tiny-GGUF", **kw):
    return cm.inspect_link(url, system_info=kw.pop("system_info", SYSTEM_INFO), **kw)


# ── Links ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text, repo, variant",
    [
        (
            "https://huggingface.co/unsloth/flint-GGUF?_sm_nck=1&controls_id=7c0a",
            "unsloth/flint-GGUF",
            None,
        ),
        ("https://www.huggingface.co/unsloth/flint-GGUF/", "unsloth/flint-GGUF", None),
        ("huggingface.co/unsloth/flint-GGUF", "unsloth/flint-GGUF", None),
        ("https://hf.co/unsloth/flint-GGUF", "unsloth/flint-GGUF", None),
        (
            "https://huggingface.co/unsloth/flint-GGUF/tree/main",
            "unsloth/flint-GGUF",
            None,
        ),
        (
            "https://huggingface.co/unsloth/flint-GGUF/blob/main/flint-Q8_0.gguf",
            "unsloth/flint-GGUF",
            "flint-Q8_0.gguf",
        ),
        (
            "https://huggingface.co/unsloth/flint-GGUF/resolve/main/BF16/a-00001-of-00002.gguf?download=true",
            "unsloth/flint-GGUF",
            "BF16/a-00001-of-00002.gguf",
        ),
        ("unsloth/flint-GGUF", "unsloth/flint-GGUF", None),
        ("unsloth/flint-GGUF:UD-Q4_K_XL", "unsloth/flint-GGUF", "UD-Q4_K_XL"),
    ],
)
def test_parse_link_accepts_the_forms_people_paste(text, repo, variant):
    assert cm.parse_link(text) == cm.HFLink(repo, variant)


@pytest.mark.parametrize(
    "suffix",
    [
        "",
        "/",
        "?_sm_nck=1&controls_id=7c0ac82e-9d82-4c1b-b635-a9a736428b70",
        "/tree/main",
        "/tree/main/BF16",
        "/discussions",
        "/discussions/3",
        "/commits/main",
        "/blob/main/README.md",
        "/blob/main/README.md?code=true",
        "/settings",
        "#model-card",
        "/tree/main?_sm_nck=1#files",
    ],
)
def test_every_page_of_a_repo_names_that_repo(suffix):
    url = f"https://huggingface.co/unsloth/flint-GGUF{suffix}"
    assert cm.parse_link(url) == cm.HFLink("unsloth/flint-GGUF")


@pytest.mark.parametrize(
    "text, says",
    [
        ("", "Paste a Hugging Face link"),
        ("https://example.com/unsloth/flint-GGUF", "example.com"),
        ("https://huggingface.co/datasets/a/b", "not a model page"),
        ("https://huggingface.co/spaces/a/b", "not a model page"),
        ("https://huggingface.co/collections/unsloth/flint-123", "not a model page"),
        ("https://huggingface.co/models?search=flint", "not a model page"),
        ("https://huggingface.co/docs/hub/gguf", "not a model page"),
        ("https://huggingface.co/unsloth", "not a model page"),
        ("not a link at all", "not a Hugging Face link"),
    ],
)
def test_parse_link_refuses_with_the_reason(text, says):
    with pytest.raises(cm.CustomModelError, match=says):
        cm.parse_link(text)


@pytest.mark.parametrize(
    "path, quant",
    [
        ("flint-UD-Q4_K_XL.gguf", "UD-Q4_K_XL"),
        ("gemma-4-E4B-it-Q4_K_M.gguf", "Q4_K_M"),
        ("gpt-oss-20b-MXFP4.gguf", "MXFP4"),
        ("BF16/flint-BF16-00001-of-00003.gguf", "BF16"),
        ("Qwen3-0.6B-IQ4_XS.gguf", "IQ4_XS"),
        ("model.q8_0.gguf", "Q8_0"),
        ("weird-name.gguf", "weird-name"),
    ],
)
def test_quant_of(path, quant):
    assert cm.quant_of(path) == quant


def test_variants_group_shards_and_set_aside_projectors_and_imatrix():
    variants, projectors = cm.gguf_variants(_repo()["siblings"])
    assert [v.quant for v in variants] == ["UD-Q2_K_XL", "Q4_K_M", "Q8_0", "BF16"]
    bf16 = variants[-1]
    assert len(bf16.files) == 2 and bf16.size_gb == 40
    assert bf16.checkpoint_variant == "BF16"
    assert variants[1].checkpoint_variant == "Tiny-Q4_K_M.gguf"
    assert [p["file"] for p in projectors] == ["mmproj-F32.gguf", "mmproj-F16.gguf"]


def _shards(stem):
    return [f"{stem}-0000{n}-of-00002.gguf" for n in (1, 2)]


@pytest.mark.parametrize(
    "files, others, expected",
    [
        (_shards("unsloth/UD-Q2_K_XL/M-UD-Q2_K_XL"), [], "unsloth/UD-Q2_K_XL"),
        (_shards("UD-IQ4_XS/M-UD-IQ4_XS"), [], "UD-IQ4_XS"),
        (_shards("weights/M-Q8_0"), [], "weights"),
        (_shards("M-Q8_0"), [], "Q8_0"),
        (["unsloth/M-Q8_0.gguf"], [], "unsloth/M-Q8_0.gguf"),
        # A projector is never loaded as the weights, so it can share the folder.
        (_shards("a/Q8_0/M-Q8_0"), ["a/Q8_0/mmproj-F16.gguf"], "a/Q8_0"),
        (_shards("a/Q8_0/M-Q8_0"), _shards("a/Q4_0/M-Q4_0"), "a/Q8_0"),
        # The folder would bring these along, and could load them instead.
        (_shards("a/M-Q8_0"), _shards("a/M-Q4_0"), "Q8_0"),
        (_shards("a/M-Q8_0"), _shards("A/low/M-Q4_0"), "Q8_0"),
        (_shards("a/M-Q8_0"), ["a/imatrix.gguf"], "Q8_0"),
    ],
)
def test_checkpoint_variant_names_only_the_variants_own_files(files, others, expected):
    siblings = [{"rfilename": f, "size": 1} for f in [*others, *files]]
    variants, _ = cm.gguf_variants(siblings)
    chosen = next(v for v in variants if v.files == tuple(files))
    assert chosen.checkpoint_variant == expected


def test_nested_shards_are_saved_with_their_folder_path(web, config_file):
    files = _shards("unsloth/UD-Q2_K_XL/Tiny-UD-Q2_K_XL")
    web["repo"] = _repo(siblings=[{"rfilename": f, "size": 10**9} for f in files])
    report = _inspect()
    assert report["ok"], report["error"]
    entry = cm.add_custom_model(report)
    checkpoint = "unsloth/Tiny-GGUF:unsloth/UD-Q2_K_XL"
    assert entry["checkpoint"] == checkpoint
    assert find_model_requirement(entry["id"]).checkpoint == checkpoint


# ── Checking a link ────────────────────────────────────────────────────────


def test_supported_model_passes_and_describes_its_registration(web, config_file):
    report = _inspect()
    assert report["ok"], report["error"]
    assert [c["id"] for c in report["checks"]] == [
        "link",
        "repo",
        "gguf",
        "chat",
        "architecture",
        "fit",
    ]
    assert report["model_id"] == "user.Tiny-Q4_K_M-GGUF"
    assert report["checkpoint"] == "unsloth/Tiny-GGUF:Tiny-Q4_K_M.gguf"
    assert report["recipe"] == "llamacpp"
    # F16 projector preferred, and counted in the size.
    assert report["mmproj"] == "mmproj-F16.gguf" and report["vision"] is True
    assert report["size_gb"] == 3.2
    assert report["reasoning"] is True and report["tool_calling"] is True
    assert report["llamacpp_version"] == "b10825"
    assert report["warnings"] == []


def test_architecture_missing_from_the_installed_llamacpp_is_refused(web, config_file):
    """The pasted flint repo: a real GGUF whose architecture b10825 predates."""
    web["repo"] = _repo(arch="flint")
    report = _inspect("https://huggingface.co/unsloth/flint-GGUF?_sm_nck=1")
    assert report["ok"] is False
    assert report["checks"][-1]["id"] == "architecture"
    assert "'flint'" in report["error"] and "llama.cpp b10825" in report["error"]
    assert "gaia init" in report["error"]
    # Checked against the release Lemonade runs, not llama.cpp master.
    assert any("/llama.cpp/b10825/" in u for u in web["urls"])


def test_architecture_is_checked_for_the_backend_gaia_prefers(web, config_file):
    _inspect(preferred_backend="rocm")
    assert any("/llama.cpp/b10820/" in u for u in web["urls"])


def test_architecture_list_is_cached_per_release(web, config_file):
    _inspect()
    _inspect()
    assert sum("githubusercontent" in u for u in web["urls"]) == 1


def test_no_llamacpp_version_is_an_error_not_a_pass(web, config_file):
    info = {**SYSTEM_INFO, "recipes": {}}
    report = _inspect(system_info=info)
    assert report["ok"] is False and "llama.cpp release" in report["error"]


@pytest.mark.parametrize(
    "version", ["../../etc", "b1/../x", "master", "b10825 ", "b10825\n"]
)
def test_a_version_that_is_not_a_release_tag_is_refused(web, config_file, version):
    info = json.loads(json.dumps(SYSTEM_INFO))
    info["recipes"]["llamacpp"]["backends"]["vulkan"]["version"] = version
    report = _inspect(system_info=info)
    assert report["ok"] is False and "release tag" in report["error"]
    assert not any("githubusercontent" in u for u in web["urls"])


def test_default_quant_falls_back_to_the_largest_that_fits(web, config_file):
    info = {**SYSTEM_INFO, "Physical Memory": "4.00 GB"}
    report = _inspect(system_info=info)
    assert report["ok"], report["error"]
    assert report["quant"] == "UD-Q2_K_XL"
    fits = {v["quant"]: v["fits"] for v in report["variants"]}
    assert fits == {"UD-Q2_K_XL": True, "Q4_K_M": False, "Q8_0": False, "BF16": False}


def test_nothing_fits_names_the_memory_needed(web, config_file):
    info = {**SYSTEM_INFO, "Physical Memory": "2.00 GB"}
    report = _inspect(system_info=info)
    assert report["ok"] is False and report["checks"][-1]["id"] == "fit"
    assert "smaller quantization" in report["error"]


def test_explicit_quant_and_unknown_quant(web, config_file):
    assert _inspect(variant="q8_0")["checkpoint"].endswith(":Tiny-Q8_0.gguf")
    assert _inspect(variant="BF16")["checkpoint"] == "unsloth/Tiny-GGUF:BF16"
    bad = _inspect(variant="Q3_K_S")
    assert bad["ok"] is False and "Q4_K_M" in bad["error"]


def test_file_link_picks_that_file(web, config_file):
    url = "https://huggingface.co/unsloth/Tiny-GGUF/blob/main/Tiny-Q8_0.gguf"
    assert _inspect(url)["quant"] == "Q8_0"


@pytest.mark.parametrize(
    "repo, status, check, says",
    [
        (_repo(gated="auto"), 200, "repo", "gated"),
        (_repo(), 404, "repo", "no public model"),
        (_repo(siblings=[{"rfilename": "model.safetensors"}]), 200, "gguf", "no GGUF"),
    ],
)
def test_refusals_name_the_failed_check(web, config_file, repo, status, check, says):
    web["repo"], web["repo_status"] = repo, status
    report = _inspect()
    assert report["ok"] is False
    assert report["checks"][-1] == {
        "id": check,
        "label": report["checks"][-1]["label"],
        "ok": False,
        "detail": report["error"],
    }
    assert says in report["error"]


#: What Hugging Face reports for a repo whose GGUF files sit in subfolders.
SIZES_ONLY = {"total": 19105054720, "totalFileSize": 13131253408}
NESTED = "unsloth/UD-Q2_K_XL/Tiny UD-Q2_K_XL-00001-of-00002.gguf"


def _nested_repo(gguf=None):
    second = NESTED.replace("00001-of", "00002-of")
    siblings = [{"rfilename": f, "size": 10**9} for f in (second, NESTED)]
    return _repo(siblings=siblings, gguf=gguf or SIZES_ONLY)


def test_metadata_hugging_face_omits_is_read_from_the_file(web, config_file):
    web["repo"] = _nested_repo()
    web["file"] = _FileResp(206, _gguf_file() + bytes(5_000_000))
    report = _inspect()
    assert report["ok"], report["error"]
    assert report["architecture"] == "qwen3" and report["context_length"] == 40960
    assert report["reasoning"] is True and report["tool_calling"] is True
    # The first shard holds the header; only its start is read.
    assert web["urls"][1] == (
        "https://huggingface.co/unsloth/Tiny-GGUF/resolve/main/"
        "unsloth/UD-Q2_K_XL/Tiny%20UD-Q2_K_XL-00001-of-00002.gguf"
    )
    assert web["file"].read < 3_000_000 and web["file"].closed


@pytest.mark.parametrize("missing", ["chat_template", "architecture", "context_length"])
def test_any_one_missing_field_is_read_from_the_file(web, config_file, missing):
    gguf = dict(_repo()["gguf"])
    del gguf[missing]
    web["repo"] = _nested_repo(gguf)
    # The file differs in every field, so a value shows where it came from.
    web["file"] = _FileResp(206, _gguf_file("llama", "<|user|>", 8192))
    report = _inspect()
    assert report["ok"], report["error"]
    from_file = {
        "chat_template": report["tool_calling"] is False,
        "architecture": report["architecture"] == "llama",
        "context_length": report["context_length"] == 8192,
    }
    assert [k for k, v in from_file.items() if v] == [missing]


@pytest.mark.parametrize("reported", [None, True, 0, -1, "40960", 4096.0])
def test_an_unusable_context_length_is_read_from_the_file(web, config_file, reported):
    web["repo"] = _nested_repo({**_repo()["gguf"], "context_length": reported})
    web["file"] = _FileResp(206, _gguf_file(context=8192))
    report = _inspect()
    assert report["ok"], report["error"]
    assert report["context_length"] == 8192 and report["warnings"] == []


@pytest.mark.parametrize(
    "resp",
    [_FileResp(503, b""), _FileResp(206, _gguf_file(context=0))],
    ids=["unreadable header", "not in the header"],
)
def test_an_unknown_context_length_only_warns(web, config_file, resp):
    web["repo"] = _nested_repo({**_repo()["gguf"], "context_length": None})
    web["file"] = resp
    report = _inspect()
    assert report["ok"], report["error"]
    assert report["context_length"] is None
    assert len(report["warnings"]) == 1 and "context length" in report["warnings"][0]
    assert cm.requirement_for(cm.add_custom_model(report)).min_ctx_size == 32768


@pytest.mark.parametrize("missing", ["chat_template", "architecture"])
def test_an_unreadable_header_refuses_without_template_or_architecture(
    web, config_file, missing
):
    web["repo"] = _nested_repo({**_repo()["gguf"], missing: ""})
    web["file"] = _FileResp(503, b"")
    report = _inspect()
    assert report["ok"] is False and "HTTP 503" in report["error"]


def _header(*pairs):
    """A GGUF header of these (key, value) pairs, in this order."""
    data = b"GGUF" + struct.pack("<IQQ", 3, 0, len(pairs))
    for key, value in pairs:
        data += _gguf_str(key)
        if isinstance(value, str):
            data += struct.pack("<I", 8) + _gguf_str(value)
        elif isinstance(value, bool):
            data += struct.pack("<I?", 7, value)
        else:
            data += struct.pack("<Ii", 5, value)
    return data


ARCH = ("general.architecture", "qwen3")
WINDOW = ("qwen3.context_length", 40960)
CHAT = ("tokenizer.chat_template", TEMPLATE)
OTHER = ("clip.context_length", 77)


@pytest.mark.parametrize(
    "pairs",
    [
        (ARCH, OTHER, WINDOW, CHAT),
        (OTHER, WINDOW, ARCH, CHAT),
        (CHAT, OTHER, WINDOW, ARCH),
    ],
)
def test_header_keys_are_read_in_any_order(pairs):
    assert cm.parse_gguf_header(iter([_header(*pairs)])) == {
        "architecture": "qwen3",
        "chat_template": TEMPLATE,
        "context_length": 40960,
    }


@pytest.mark.parametrize("value", [True, 0, -1, "40960"])
def test_a_header_context_length_must_be_a_positive_int(value):
    data = _header(ARCH, ("qwen3.context_length", value), CHAT)
    assert cm.parse_gguf_header(iter([data]))["context_length"] is None


@pytest.mark.parametrize("suffix", ["junk", "context_length"])
def test_header_keys_gaia_does_not_need_are_not_kept(suffix):
    data = _header(*((f"a{i}.{suffix}", i + 1) for i in range(20_000)), ARCH, CHAT)
    tracemalloc.start()
    try:
        found = cm.parse_gguf_header(iter([data]))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert found["architecture"] == "qwen3" and found["context_length"] is None
    # The header itself is buffered; keeping every key would take several times it.
    assert peak < 2 * len(data)


def test_complete_hugging_face_metadata_needs_no_file_read(web, config_file):
    assert _inspect()["ok"]
    assert not any("/resolve/" in u for u in web["urls"])


def test_the_header_read_is_of_the_quantization_asked_for(web, config_file):
    web["repo"] = _repo(gguf=SIZES_ONLY)
    web["file"] = _FileResp(200, _gguf_file())
    assert _inspect(variant="Q8_0")["ok"]
    assert web["urls"][1].endswith("/resolve/main/Tiny-Q8_0.gguf")


@pytest.mark.parametrize(
    "header, check, says",
    [
        ({"template": ""}, "chat", "base model"),
        ({"arch": "", "context": 0}, "architecture", "doesn't name its architecture"),
        ({"arch": "flint"}, "architecture", "'flint'"),
    ],
)
def test_a_fully_read_header_can_still_refuse(web, config_file, header, check, says):
    web["repo"] = _nested_repo()
    web["file"] = _FileResp(206, _gguf_file(**header))
    report = _inspect()
    assert report["ok"] is False and report["checks"][-1]["id"] == check
    assert says in report["error"]


@pytest.mark.parametrize(
    "resp, says",
    [
        (_FileResp(503, b""), "HTTP 503"),
        (_FileResp(206, _gguf_file()[:300_000]), "ended inside its header"),
        (_FileResp(206, b"<html>not a model</html>"), "not a GGUF file"),
        (_FileResp(206, b"GGUF" + struct.pack("<I", 1)), "GGUF version 1"),
        (
            _FileResp(206, b"GGUF" + struct.pack("<IQQQ", 3, 0, 1, 2**60)),
            "over 64 MB",
        ),
        (
            _FileResp(206, _gguf_file()[:300_000], requests.ConnectionError("cut")),
            "internet connection",
        ),
    ],
)
def test_an_unreadable_header_is_not_called_a_base_model(web, config_file, resp, says):
    web["repo"], web["file"] = _nested_repo(), resp
    report = _inspect()
    assert report["ok"] is False and report["checks"][-1]["id"] == "chat"
    assert says in report["error"] and "base model" not in report["error"]


def test_no_tool_support_is_a_warning(web, config_file):
    web["repo"] = _repo(template="<|user|>{{ m.content }}")
    report = _inspect()
    assert report["ok"] and report["tool_calling"] is False
    assert "can't use tools" in report["warnings"][0]


def test_a_model_gaia_already_ships_is_refused(web, config_file):
    web["repo"] = _repo(
        siblings=[{"rfilename": "gpt-oss-20b-MXFP4.gguf", "size": 12 * 10**9}]
    )
    report = _inspect("ggml-org/gpt-oss-20b-GGUF")
    assert report["ok"] is False and "already offers" in report["error"]


# ── The saved list ─────────────────────────────────────────────────────────


def test_added_model_resolves_with_its_registration(web, config_file):
    entry = cm.add_custom_model(_inspect())
    assert entry["source_url"] == "https://huggingface.co/unsloth/Tiny-GGUF"
    # Lemonade lists a registered user model without its namespace.
    req = find_model_requirement("Tiny-Q4_K_M-GGUF")
    assert req is not None and req.model_id == "user.Tiny-Q4_K_M-GGUF"
    assert req.pull_kwargs() == {
        "checkpoint": "unsloth/Tiny-GGUF:Tiny-Q4_K_M.gguf",
        "recipe": "llamacpp",
        "embedding": None,
        "mmproj": "mmproj-F16.gguf",
        "vision": True,
        "reasoning": True,
    }
    # Its KV cache per token is unknown, so it loads at the 32K floor.
    assert req.min_ctx_size == 32768 and not req.scales_with_memory
    # Re-checking the same link now says it is already added.
    again = _inspect()
    assert again["ok"] is False and "already added" in again["error"]


def test_a_name_lemonade_uses_for_another_model_is_refused(web, config_file):
    catalog = [{"id": "Tiny-Q4_K_M-GGUF", "checkpoint": "someone/Tiny-GGUF:Q4_K_M"}]
    report = _inspect(catalog=catalog)
    assert report["ok"] is False and report["checks"][-1]["id"] == "new"
    assert (
        "Lemonade already has another model named Tiny-Q4_K_M-GGUF" in report["error"]
    )
    # The same registration (re-adding after forgetting) is not a clash.
    same = [
        {"id": "Tiny-Q4_K_M-GGUF", "checkpoint": "unsloth/Tiny-GGUF:Tiny-Q4_K_M.gguf"}
    ]
    assert _inspect(catalog=same)["ok"]


def test_a_checkpoint_lemonade_lists_under_another_name_is_refused(web, config_file):
    # Matches built-ins like Gemma-4-E4B-it-GGUF whose MODELS entry omits checkpoint
    # and whose Lemonade catalog entry uses the short quantization spelling.
    catalog = [
        {
            "id": "Tiny-GGUF",
            "checkpoint": "unsloth/Tiny-GGUF:Q4_K_M",
            "downloaded": True,
        }
    ]
    report = _inspect(catalog=catalog)
    assert report["ok"] is False and report["checks"][-1]["id"] == "new"
    assert "Lemonade already offers this model as Tiny-GGUF" in report["error"]

    # Case-insensitive filename match against a GAIA-known model is also refused.
    filename_catalog = [
        {
            "id": "Gemma-4-E4B-it-GGUF",
            "checkpoint": "UNSLOTH/tiny-gguf:tiny-q4_k_m.gguf",
            "downloaded": False,
        }
    ]
    filename_report = _inspect(catalog=filename_catalog)
    assert (
        filename_report["ok"] is False
        and filename_report["checks"][-1]["id"] == "new"
        and "Lemonade already offers this model as Gemma-4-E4B-it-GGUF"
        in filename_report["error"]
    )


def test_a_hidden_lemonade_entry_is_not_a_dead_end_refusal(web, config_file):
    # show_all=true includes models neither downloaded nor offered by GAIA's
    # model lists, including legacy entries kept in MODELS (e.g. Qwen3-VL-4B).
    for listed_id in ("Hidden-Tiny-GGUF", "Qwen3-VL-4B-Instruct-GGUF"):
        catalog = [
            {
                "id": listed_id,
                "checkpoint": "unsloth/Tiny-GGUF:Q4_K_M",
                "downloaded": False,
            }
        ]
        assert _inspect(catalog=catalog)["ok"] is True


def test_a_genuinely_new_checkpoint_still_passes_with_catalog(web, config_file):
    catalog = [
        {
            "id": "Tiny-Q8_0-GGUF",
            "checkpoint": "unsloth/Tiny-GGUF:Q8_0",
            "downloaded": True,
        },
        {
            "id": "Other-GGUF",
            "checkpoint": "someone/Other-GGUF:Q4_K_M",
            "downloaded": True,
        },
        {"id": "Empty-Checkpoint-GGUF", "checkpoint": "", "downloaded": True},
    ]
    report = _inspect(catalog=catalog)
    assert report["ok"] is True


def test_another_owners_copy_under_the_same_name_is_refused(web, config_file):
    cm.add_custom_model(_inspect())
    report = _inspect("https://huggingface.co/lmstudio-community/Tiny-GGUF")
    assert report["ok"] is False
    assert (
        "Remove it first" in report["error"] and "unsloth/Tiny-GGUF" in report["error"]
    )


def test_listed_entry_needs_the_name_and_the_checkpoint():
    entry = {"id": "user.Tiny-Q4_K_M-GGUF", "checkpoint": "unsloth/Tiny-GGUF:a.gguf"}
    other = {"id": "Tiny-Q4_K_M-GGUF", "checkpoint": "someone/Tiny-GGUF:a.gguf"}
    mine = {"id": "Tiny-Q4_K_M-GGUF", "checkpoint": "unsloth/Tiny-GGUF:a.gguf"}
    assert cm.listed_entry([other], entry) is None
    assert cm.listed_entry([other, mine], entry) == "Tiny-Q4_K_M-GGUF"


def test_a_repo_answer_that_is_not_an_object_is_a_refusal(web, config_file):
    web["repo"] = ["not", "a", "model"]
    report = _inspect()
    assert report["ok"] is False and "not a model description" in report["error"]


def test_dot_segments_are_not_a_repo():
    for text in ("unsloth/..", "https://huggingface.co/unsloth/../x"):
        with pytest.raises(cm.CustomModelError):
            cm.parse_link(text)


def test_variants_carry_their_first_file_for_picking(web, config_file):
    report = _inspect(variant="BF16/Tiny-BF16-00001-of-00002.gguf")
    assert report["quant"] == "BF16" and report["file"].startswith("BF16/")
    assert {v["file"] for v in report["variants"]} >= {"Tiny-Q4_K_M.gguf"}


def test_add_keeps_other_config_keys(web, config_file):
    config_file.write_text(json.dumps({"default_device": "gpu", "x": 1}))
    cm.add_custom_model(_inspect())
    doc = json.loads(config_file.read_text())
    assert doc["x"] == 1 and len(doc[cm.CONFIG_KEY]) == 1


def test_add_refuses_a_report_that_failed(config_file):
    with pytest.raises(cm.CustomModelError, match="nope"):
        cm.add_custom_model({"ok": False, "error": "nope"})


def test_remove_deletes_the_download_and_forgets_the_choice(web, config_file):
    entry = cm.add_custom_model(_inspect())
    doc = json.loads(config_file.read_text())
    doc.update(default_model=entry["id"], last_model="Tiny-Q4_K_M-GGUF")
    doc["last_provider"] = "local"
    config_file.write_text(json.dumps(doc))
    deleted = []
    result = cm.remove_custom_model("Tiny-Q4_K_M-GGUF", deleted.append)
    assert [e["id"] for e in deleted] == ["user.Tiny-Q4_K_M-GGUF"]
    assert result["cleared"] == ["default_model", "last_model"]
    doc = json.loads(config_file.read_text())
    assert cm.CONFIG_KEY not in doc and "last_provider" not in doc
    assert find_model_requirement("user.Tiny-Q4_K_M-GGUF") is None


def test_remove_keeps_the_entry_when_the_server_delete_fails(web, config_file):
    cm.add_custom_model(_inspect())

    def refuse(_):
        raise RuntimeError("busy")

    with pytest.raises(RuntimeError):
        cm.remove_custom_model("user.Tiny-Q4_K_M-GGUF", refuse)
    assert cm.find_custom_model("user.Tiny-Q4_K_M-GGUF") is not None


def test_remove_refuses_a_model_the_user_did_not_add(config_file):
    with pytest.raises(cm.CustomModelError, match="not a model you added"):
        cm.remove_custom_model("Gemma-4-E4B-it-GGUF", lambda _: None)


def test_a_malformed_saved_list_fails_config_load(config_file):
    config_file.write_text(json.dumps({cm.CONFIG_KEY: "nope"}))
    with pytest.raises(config_mod.GaiaConfigError, match="custom_models"):
        config_mod.GaiaConfig.load()


def test_malformed_saved_list_fails_loudly(config_file):
    config_file.write_text(json.dumps({cm.CONFIG_KEY: [{"id": "no-namespace"}]}))
    with pytest.raises(config_mod.GaiaConfigError, match="custom_models"):
        cm.list_custom_models()


@pytest.mark.parametrize(
    "text",
    [
        "https://huggingface.co/owner/repo%0A",
        "https://huggingface.co/owner/repo%0D%0Ax",
        "owner/repo\n:Q4_K_M",
        "https://huggingface.co/owner/repo?x=%1B]8;;evil%07",
        "https://huggingface.co/owner/repo\x1b[31m",
    ],
)
def test_control_characters_are_refused(text):
    with pytest.raises(cm.CustomModelError, match="control characters"):
        cm.parse_link(text)


@pytest.mark.parametrize(
    "text",
    [
        "https://huggingface.co/own%C3%A9r/r%C3%A9po",
        "ownér/répo",
        "https://huggingface.co/owner/a%2F..%2Fx",
        "https://huggingface.co/owner/a%2Fb",
    ],
)
def test_non_ascii_and_encoded_slashes_are_not_a_repo(text):
    with pytest.raises(cm.CustomModelError, match="repository name|not a Hugging Face"):
        cm.parse_link(text)


@pytest.mark.parametrize(
    "text, says",
    [
        ("file://huggingface.co/a/b", "https://"),
        ("ftp://huggingface.co/a/b", "https://"),
        ("https://huggingface.co@evil.com/a/b", "points at evil.com"),
        ("https://huggingface.co%2F@evil.com/a/b", "points at evil.com"),
        ("https://huggingface.co.evil.com/a/b", "points at huggingface.co.evil.com"),
        ("huggingface.com/a/b", "points at huggingface.com"),
    ],
)
def test_only_huggingface_web_links_are_read(text, says):
    with pytest.raises(cm.CustomModelError, match=says):
        cm.parse_link(text)


def test_only_the_repo_name_reaches_huggingface(web, config_file):
    # The pasted host, port and credentials are never fetched; only the repo is.
    _inspect("https://user:pw@huggingface.co:8443/unsloth/Tiny-GGUF/tree/main")
    hf = [u for u in web["urls"] if "huggingface.co" in u]
    assert hf == ["https://huggingface.co/api/models/unsloth/Tiny-GGUF?blobs=true"]


def test_first_pull_registers_the_added_model_under_its_user_name(
    web, config_file, monkeypatch
):
    """A fresh pull sends the full registration Lemonade needs for a user. model."""
    import responses

    from gaia.llm.lemonade_client import LemonadeClient

    cm.add_custom_model(_inspect())
    client = LemonadeClient(host="127.0.0.1", port=13305)
    monkeypatch.setattr(client, "cloud_model_provider", lambda name: None)
    with responses.RequestsMock() as rsps:
        rsps.add(
            responses.POST,
            f"{client.base_url}/pull",
            body=b"event: complete\ndata: {}\n\n",
            content_type="text/event-stream",
        )
        # Asked for by the name Lemonade lists it under, without user.
        next(client.pull_model_stream("Tiny-Q4_K_M-GGUF"))
        body = json.loads(rsps.calls[0].request.body)
    assert body["model_name"] == "user.Tiny-Q4_K_M-GGUF"
    assert body["checkpoint"] == "unsloth/Tiny-GGUF:Tiny-Q4_K_M.gguf"
    assert body["recipe"] == "llamacpp"
    assert body["mmproj"] == "mmproj-F16.gguf"
    assert body["vision"] is True and body["reasoning"] is True
    assert "embedding" not in body


def _added_client(monkeypatch):
    from gaia.llm.lemonade_client import LemonadeClient

    cm.add_custom_model(_inspect())
    client = LemonadeClient(host="127.0.0.1", port=13305)
    monkeypatch.setattr(client, "cloud_model_provider", lambda name: None)
    return client


def test_ensure_model_downloaded_registers_the_added_model_by_id_alone(
    web, config_file, monkeypatch
):
    """Named by id with no checkpoint or recipe, the plain (unstreamed) pull
    still carries the registration; without it Lemonade answers 500 "not
    registered with Lemonade Server"."""
    import responses

    client = _added_client(monkeypatch)
    monkeypatch.setattr("gaia.llm.lemonade_client.time.sleep", lambda s: None)
    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, f"{client.base_url}/models", json={"data": []})
        rsps.add(
            responses.GET,
            f"{client.base_url}/models",
            json={"data": [{"id": "user.Tiny-Q4_K_M-GGUF", "downloaded": True}]},
        )
        rsps.add(responses.POST, f"{client.base_url}/pull", json={"status": "ok"})
        assert client.ensure_model_downloaded(
            "user.Tiny-Q4_K_M-GGUF", show_progress=False
        )
        (pull,) = [c for c in rsps.calls if c.request.url.endswith("/pull")]
    assert json.loads(pull.request.body) == {
        "model_name": "user.Tiny-Q4_K_M-GGUF",
        "checkpoint": "unsloth/Tiny-GGUF:Tiny-Q4_K_M.gguf",
        "recipe": "llamacpp",
        "reasoning": True,
        "mmproj": "mmproj-F16.gguf",
        "vision": True,
    }


def test_pull_model_fills_in_only_what_the_caller_left_out(
    web, config_file, monkeypatch
):
    import responses

    client = _added_client(monkeypatch)
    with responses.RequestsMock() as rsps:
        rsps.add(responses.POST, f"{client.base_url}/pull", json={"status": "ok"})
        client.pull_model("Tiny-Q4_K_M-GGUF", reasoning=False, mmproj="other.gguf")
        # A caller that brings its own checkpoint registers the model itself.
        client.pull_model("user.Tiny-Q4_K_M-GGUF", checkpoint="me/Mine:Q8", recipe="x")
        filled, own = (json.loads(c.request.body) for c in rsps.calls)
    assert filled == {
        "model_name": "user.Tiny-Q4_K_M-GGUF",
        "checkpoint": "unsloth/Tiny-GGUF:Tiny-Q4_K_M.gguf",
        "recipe": "llamacpp",
        "reasoning": False,
        "mmproj": "other.gguf",
        "vision": True,
    }
    assert own == {
        "model_name": "user.Tiny-Q4_K_M-GGUF",
        "checkpoint": "me/Mine:Q8",
        "recipe": "x",
    }


def test_an_added_model_reports_the_size_it_was_added_with(
    web, config_file, monkeypatch
):
    """Lemonade lists no size for a model it has not pulled yet."""
    import responses

    client = _added_client(monkeypatch)
    size = cm.find_custom_model("user.Tiny-Q4_K_M-GGUF")["size_gb"]
    assert size
    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, f"{client.base_url}/models", json={"data": []})
        rsps.add(
            responses.GET,
            f"{client.base_url}/models",
            json={"data": [{"id": "user.Tiny-Q4_K_M-GGUF", "downloaded": False}]},
        )
        unlisted = client.get_model_info("user.Tiny-Q4_K_M-GGUF")
        listed = client.get_model_info("user.Tiny-Q4_K_M-GGUF")
    assert unlisted["size_gb"] == size and unlisted["listed"] is False
    assert listed["size_gb"] == size and listed["listed"] is True
