# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Lemonade's Loom engine installs before a Loom model downloads (#10912).

Lemonade installs Loom only on the model's first load, after a 38 GB download,
and that install asks GitHub for a checksum a shared network can be refused.
GAIA installs it first, so a refusal costs seconds and no download.
"""

import pytest

from gaia.llm import lemonade_client as lc
from gaia.llm.lemonade_client import (
    LARGE_DEFAULT_MODEL_NAME,
    LOOM_DEFAULT_MODEL_NAME,
    EngineBackendError,
    LemonadeClient,
    LemonadeClientError,
)

GITHUB_403 = (
    "No published SHA-256 for ROCm/hrx-system@v0.3.0/"
    "hrx_loom-0.3.0-py3-none-win_amd64.whl on GitHub (HTTP 403)"
)


class _Lemonade(LemonadeClient):
    """A Lemonade whose Loom backend starts in *state*; ``/install`` moves it to
    *after_install*, or fails with *install_error*."""

    def __init__(
        self, state="installable", after_install="installed", install_error=None
    ):
        # pylint: disable=super-init-not-called
        self.backend = {"state": state}
        self.after_install, self.install_error = after_install, install_error
        self.sent = []
        self.log = lc.get_logger(__name__)
        self.base_url = "http://localhost:1/api/v1"

    def get_system_info(self, *a, **k):
        self.sent.append(("GET", "system-info", None))
        return {"recipes": {"loom": {"backends": {"hrx": self.backend}}}}

    def _send_request(self, method, url, data=None, timeout=None, **k):
        verb = url.rsplit("/", 1)[-1]
        self.sent.append((method, verb, data))
        if verb == "install":
            if self.install_error:
                raise LemonadeClientError(self.install_error)
            self.backend["state"] = self.after_install
        return {"status": "success"}

    def cloud_model_provider(self, model):
        return None

    def verbs(self):
        return [c[1] for c in self.sent]


class _AudioServer(_Lemonade):
    """Lemonade can have more than one compatible audio backend."""

    def get_system_info(self, *a, **k):
        self.sent.append(("GET", "system-info", None))
        return {
            "recipes": {
                "acestep": {
                    "default_backend": "vulkan",
                    "backends": {
                        "cuda": {"state": "installable"},
                        "vulkan": self.backend,
                    },
                }
            }
        }


def test_music_lane_installs_preferred_backend_once_before_pull():
    client = _AudioServer()
    client.ensure_recipe_backend("ACE-Step-Music", "acestep")
    client.ensure_recipe_backend("ACE-Step-Music", "acestep")
    client.pull_model("ACE-Step-Music")
    installs = [c[2] for c in client.sent if c[1] == "install"]
    assert installs == [{"recipe": "acestep", "backend": "vulkan"}]
    assert client.verbs().index("install") < client.verbs().index("pull")


def test_music_lane_leaves_an_installed_backend_alone():
    client = _AudioServer(state="installed")
    client.ensure_recipe_backend("ACE-Step-Music", "acestep")
    assert client.verbs() == ["system-info"]


def test_music_lane_stops_on_a_refused_install():
    client = _AudioServer(install_error="network refused")
    with pytest.raises(EngineBackendError, match="network refused"):
        client.ensure_recipe_backend("ACE-Step-Music", "acestep")
    assert client.verbs() == ["system-info", "install"]


def test_music_lane_stops_if_the_server_lacks_the_recipe():
    client = _Lemonade()
    with pytest.raises(EngineBackendError, match="no acestep backend"):
        client.ensure_recipe_backend("ACE-Step-Music", "acestep")
    assert client.verbs() == ["system-info"]


def test_a_loom_pull_installs_the_engine_first_with_a_valid_request():
    client = _Lemonade()
    client.pull_model(LOOM_DEFAULT_MODEL_NAME)
    installs = [c for c in client.sent if c[1] == "install"]
    assert installs == [("post", "install", {"recipe": "loom", "backend": "hrx"})]
    verbs = client.verbs()
    assert verbs.index("install") < verbs.index("pull")


def test_listing_on_own_server_allows_a_pull_without_an_install(monkeypatch):
    """A user's 2026.51 server still lists and accepts the built-in."""
    client = _Lemonade()
    monkeypatch.setattr(client, "is_users_server", lambda: True)
    client.pull_model(LOOM_DEFAULT_MODEL_NAME)
    assert client.verbs() == ["pull"]


def test_an_installed_engine_is_not_installed_again():
    client = _Lemonade(state="installed")
    client.pull_model(LOOM_DEFAULT_MODEL_NAME)
    assert "install" not in client.verbs()
    assert "pull" in client.verbs()


def test_a_gguf_pull_installs_no_engine():
    client = _Lemonade()
    client.pull_model(LARGE_DEFAULT_MODEL_NAME)
    assert client.verbs() == ["pull"]


def test_a_refused_install_fails_loudly_before_any_download():
    client = _Lemonade(install_error=GITHUB_403)
    with pytest.raises(EngineBackendError) as raised:
        client.pull_model(LOOM_DEFAULT_MODEL_NAME)
    said = str(raised.value)
    assert "HTTP 403" in said
    assert "nothing was downloaded" in said
    assert "this PC can reach" in said and "try again later" in said
    # Not the untested-engine text: GAIA's evals cover this model.
    assert "hasn't tested" not in said and "Experimental" not in said
    assert "pull" not in client.verbs()


def test_an_engine_still_not_installed_after_install_says_so():
    client = _Lemonade(after_install="update_required")
    with pytest.raises(EngineBackendError) as raised:
        client.ensure_engine_backend(LOOM_DEFAULT_MODEL_NAME)
    assert "update_required" in str(raised.value)
    # Forced once after the plain install, never in a loop.
    assert [c[2].get("force") for c in client.sent if c[1] == "install"] == [
        None,
        True,
    ]


def test_a_lemonade_with_no_installable_loom_backend_is_an_error():
    client = _Lemonade(state="unsupported")
    with pytest.raises(EngineBackendError, match="no loom backend"):
        client.ensure_engine_backend(LOOM_DEFAULT_MODEL_NAME)
    assert "install" not in client.verbs()


def test_the_load_hint_does_not_call_a_verified_models_engine_untested():
    # The engine installs before the download, so a later load failure is
    # neither an untested engine nor a GitHub refusal.
    assert lc._untested_engine_hint("loom", LOOM_DEFAULT_MODEL_NAME) == ""


def test_the_load_hint_still_names_an_untested_engine_for_other_models():
    hint = lc._untested_engine_hint("loom", "user.Some-Other-Loom-Model")
    assert "hasn't tested" in hint and "Experimental backends" in hint
    assert lc._untested_engine_hint("llamacpp", "user.Some-Model") == ""


def test_the_ladder_passes_over_a_model_ruled_out_now(monkeypatch):
    seen = []

    def verdict(client, model_id, capacity, judge_free_memory=True):
        seen.append(model_id)
        return True, None

    monkeypatch.setattr(lc, "ladder_verdict", verdict)
    monkeypatch.setattr(
        "gaia.llm.model_fit.capacity_from_system_info", lambda info: _capacity()
    )

    class _Client:
        def get_system_info(self, timeout=None):
            return {}

    ruled_out = lc.LARGE_DEFAULT_MODEL_NAME
    model_id, skipped, _ = lc.recommend_default_chat_model(
        _Client(), ruled_out={ruled_out: "its engine would not install"}
    )
    assert model_id != ruled_out
    assert ruled_out not in seen
    assert (ruled_out, "its engine would not install") in skipped
    # Qwen4 on Loom is experimental: passed over before any verdict.
    assert LOOM_DEFAULT_MODEL_NAME not in seen


def _capacity():
    from gaia.llm.model_fit import MachineCapacity

    return MachineCapacity(
        memory_gb=96.0,
        memory_source="AMD iGPU",
        disk_free_gb=None,
        installed_ram_gb=128.0,
    )
