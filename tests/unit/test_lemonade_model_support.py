# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Adding a model works while GitHub is down, on the Lemonade GAIA pins.

A real local server stands in for Hugging Face and GitHub, and GitHub answers
503 throughout.
"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from gaia import config as config_mod
from gaia.llm import custom_models as cm
from gaia.llm import lemonade_model_support as support
from gaia.version import LEMONADE_VERSION

pytestmark = pytest.mark.allow_network  # a server on 127.0.0.1

GGUF_REPO = b"""{
  "siblings": [{"rfilename": "Tiny-Q4_K_M.gguf", "size": 1000000000}],
  "gguf": {"architecture": "%s", "context_length": 40960,
           "chat_template": "{%% if tools %%}{%% endif %%}"}
}"""
NPU_REPO = b'{"siblings": [{"rfilename": "model.q4nx"}]}'


@pytest.fixture
def github_down(monkeypatch, tmp_path):
    """The URLs GitHub was asked for; ``.repo`` is what Hugging Face answers."""

    class Asked(list):
        repo = GGUF_REPO % b"qwen3"

    asked = Asked()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hugging_face = self.path.startswith("/hf/")
            if not hugging_face:
                asked.append(self.path)
            self.send_response(200 if hugging_face else 503)
            self.end_headers()
            self.wfile.write(asked.repo if hugging_face else b"unavailable")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(cm, "HF_API", base + "/hf/{repo}")
    monkeypatch.setattr(cm, "LLAMA_ARCH_SOURCE", base + "/llama.cpp/{tag}")
    monkeypatch.setattr(cm, "FLM_MODEL_LIST", base + "/FastFlowLM/{tag}")
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia"))
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
    yield asked
    server.shutdown()
    server.server_close()


def _system_info(llamacpp=None, flm=None):
    return {
        "Physical Memory": "64.00 GB",
        "model_storage": {"free_bytes": 500e9},
        "devices": {"amd_npu": {"available": True}},
        "recipes": {
            "llamacpp": {
                "default_backend": "vulkan",
                "backends": {
                    "vulkan": {
                        "version": llamacpp or max(support.LLAMACPP_ARCHITECTURES)
                    }
                },
            },
            "flm": {
                "backends": {
                    "npu": {
                        "state": "installable",
                        "version": flm or max(support.FLM_BUILDS),
                    }
                }
            },
        },
    }


def test_the_lists_are_the_pinned_lemonades():
    assert support.LEMONADE_VERSION == LEMONADE_VERSION, (
        "LEMONADE_VERSION changed: run python util/gen_lemonade_model_support.py "
        "and commit the result"
    )
    assert support.LLAMACPP_ARCHITECTURES and support.FLM_BUILDS


def test_a_gguf_model_is_added_while_github_is_down(github_down):
    report = cm.inspect_link("unsloth/Tiny-GGUF", system_info=_system_info())
    assert report["ok"], report["error"]
    assert github_down == []


def test_an_unknown_architecture_is_still_refused(github_down):
    github_down.repo = GGUF_REPO % b"not-in-llama-cpp"
    report = cm.inspect_link("unsloth/Tiny-GGUF", system_info=_system_info())
    assert not report["ok"]
    assert "'not-in-llama-cpp', is not supported" in report["error"]


def test_an_npu_model_is_recognised_while_github_is_down(github_down):
    github_down.repo = NPU_REPO
    build = next(
        b
        for b in support.FLM_BUILDS[max(support.FLM_BUILDS)]
        if not cm._FLM_NOT_CHAT & set(b["labels"])
    )
    report = cm.inspect_link(build["repo"], system_info=_system_info())
    assert "GitHub" not in (report["error"] or "")
    assert report["flm_version"] in support.FLM_BUILDS
    assert github_down == []


@pytest.mark.parametrize(
    "repo, info",
    [
        (GGUF_REPO % b"qwen3", _system_info(llamacpp="b1")),
        (NPU_REPO, _system_info(flm="v0.0.1")),
    ],
)
def test_a_release_gaia_did_not_ship_a_list_for_says_github_failed(
    github_down, repo, info
):
    github_down.repo = repo
    report = cm.inspect_link("unsloth/Tiny-GGUF", system_info=info)
    assert not report["ok"] and "GitHub answered HTTP 503" in report["error"]
    assert len(github_down) == 1


def test_a_caller_cannot_change_the_shipped_npu_list():
    tag = max(support.FLM_BUILDS)
    cm.flm_builds(tag)[0]["tag"] = "changed"
    assert cm.flm_builds(tag)[0]["tag"] != "changed"
