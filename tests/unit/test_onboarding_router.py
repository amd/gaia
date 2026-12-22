# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Unit tests for the first-run onboarding router (gaia.ui.routers.onboarding)."""

import pytest
from fastapi.testclient import TestClient

from gaia.hub import compatibility
from gaia.ui.routers import onboarding as onboarding_mod
from gaia.ui.server import create_app


@pytest.fixture
def gaia_home_dir(tmp_path, monkeypatch):
    """Point GAIA_HOME at a temp dir so tests never touch ~/.gaia."""
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def default_model(monkeypatch):
    """The machine's default chat model, never this developer's own config."""
    chosen = {"model": "Gemma-4-E4B-it-GGUF"}
    monkeypatch.setattr(
        onboarding_mod, "resolve_default_chat_model", lambda: chosen["model"]
    )
    return chosen


@pytest.fixture(autouse=True)
def off_mac(monkeypatch):
    """Macs skip the NPU check, so pin a PC platform for the NPU cases."""
    monkeypatch.setattr(compatibility, "detect_platform", lambda: "linux-x64")


@pytest.fixture
def client(gaia_home_dir):  # noqa: ARG001 - fixture applies the env override
    app = create_app(db_path=":memory:")
    return TestClient(app)


def _stub_devices(**overrides):
    base = {
        "lemonade_running": True,
        "npu_detected": True,
        "gpu_name": "Radeon 780M",
        "gpu_vram_gb": 16.0,
    }
    base.update(overrides)
    base.setdefault("gpu_names", [base["gpu_name"]] if base["gpu_name"] else [])

    async def _probe():
        return base

    return _probe


# ── preflight ────────────────────────────────────────────────────────────


@pytest.mark.allow_network
def test_preflight_full_tier_compatible(client, monkeypatch):
    monkeypatch.setattr(onboarding_mod, "_probe_lemonade_devices", _stub_devices())
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 32.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 500.0)

    resp = client.get("/api/onboarding/preflight")
    assert resp.status_code == 200
    body = resp.json()
    assert body["compatible"] is True
    assert body["blockers"] == []
    assert body["tier"] == "full"
    assert body["npu_detected"] is True
    assert body["recommended_model"] == "Gemma-4-E4B-it-GGUF"
    # NPU present ⇒ no NPU warning.
    assert not any("NPU" in w for w in body["warnings"])


def test_preflight_reports_memory_and_disk_in_the_gb_model_sizes_use(
    client, monkeypatch
):
    # The probe reads GiB; setup shows these beside model sizes in decimal GB.
    monkeypatch.setattr(onboarding_mod, "_probe_lemonade_devices", _stub_devices())
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 32.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 631.0)

    body = client.get("/api/onboarding/preflight").json()
    assert body["ram_gb"] == 34.4
    assert body["disk_free_gb"] == 677.5
    assert body["tier"] == "full"


@pytest.mark.allow_network
def test_preflight_recommends_the_model_chat_will_load(
    client, monkeypatch, default_model
):
    """On a machine whose default is Qwen3.6, setup pulls Qwen3.6, not Gemma.

    The wizard said "Gemma-4-E4B is downloaded and ready" on a Strix Halo whose
    chat then asked for the 23 GB Qwen3.6 nobody had pulled.
    """
    default_model["model"] = "Qwen4-35B-A3B-GGUF"
    monkeypatch.setattr(onboarding_mod, "_probe_lemonade_devices", _stub_devices())
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 64.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 500.0)

    body = client.get("/api/onboarding/preflight").json()

    assert body["recommended_model"] == "Qwen4-35B-A3B-GGUF"
    assert body["required_disk_gb"] > 23.3


@pytest.mark.allow_network
def test_preflight_blocks_when_the_default_model_does_not_fit_on_disk(
    client, monkeypatch, default_model
):
    default_model["model"] = "Qwen4-35B-A3B-GGUF"
    monkeypatch.setattr(onboarding_mod, "_probe_lemonade_devices", _stub_devices())
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 64.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 10.0)

    body = client.get("/api/onboarding/preflight").json()

    assert body["compatible"] is False
    assert body["blockers"]


NPU_MODEL = "gemma4-it-e4b-FLM"


@pytest.mark.allow_network
def test_preflight_has_no_npu_notice_for_a_gpu_model_on_a_pc_without_one(
    client, monkeypatch
):
    """#7229: Gemma's GGUF build said it "requests an NPU" on a PC with none."""
    monkeypatch.setattr(
        onboarding_mod,
        "_probe_lemonade_devices",
        _stub_devices(npu_detected=False, gpu_vram_gb=None, gpu_name=None),
    )
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 16.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 500.0)

    body = client.get("/api/onboarding/preflight").json()
    assert body["recommended_model"] == "Gemma-4-E4B-it-GGUF"
    assert not any("NPU" in w for w in body["warnings"])


@pytest.mark.allow_network
def test_preflight_no_npu_with_gpu_is_informational(client, monkeypatch, default_model):
    # No-NPU box with a capable GPU (the #2396 Radeon dGPU case): the Hardware
    # check must read as informational — no "agent" framing, no "install your
    # Ryzen AI NPU driver" CTA.
    default_model["model"] = NPU_MODEL
    monkeypatch.setattr(
        onboarding_mod, "_probe_lemonade_devices", _stub_devices(npu_detected=False)
    )
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 16.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 500.0)

    body = client.get("/api/onboarding/preflight").json()
    assert body["compatible"] is True  # advisory, still runnable
    assert body["tier"] == "standard"
    npu_warnings = [w for w in body["warnings"] if "NPU" in w]
    assert npu_warnings, "expected an informational NPU line"
    joined = " ".join(npu_warnings)
    assert "agent" not in joined.lower()
    assert "install" not in joined.lower()
    assert "optional" in joined.lower()


@pytest.mark.allow_network
def test_preflight_on_mac_has_no_npu_line(client, monkeypatch, default_model):
    default_model["model"] = NPU_MODEL
    monkeypatch.setattr(compatibility, "detect_platform", lambda: "darwin-arm64")
    monkeypatch.setattr(
        onboarding_mod,
        "_probe_lemonade_devices",
        _stub_devices(npu_detected=False, gpu_name="Apple M3", gpu_vram_gb=None),
    )
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 16.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 500.0)

    body = client.get("/api/onboarding/preflight").json()
    assert not any("NPU" in w for w in body["warnings"])


@pytest.mark.allow_network
def test_preflight_no_npu_no_gpu_still_warns_to_remediate(
    client, monkeypatch, default_model
):
    # An NPU model on a box with neither NPU nor GPU keeps the remediation warning.
    default_model["model"] = NPU_MODEL
    monkeypatch.setattr(
        onboarding_mod,
        "_probe_lemonade_devices",
        _stub_devices(npu_detected=False, gpu_vram_gb=None, gpu_name=None),
    )
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 16.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 500.0)

    body = client.get("/api/onboarding/preflight").json()
    assert any("none was detected" in w for w in body["warnings"])
    # Still no "agent" framing in the onboarding context.
    assert not any("agent" in w.lower() for w in body["warnings"])


@pytest.mark.allow_network
def test_preflight_low_disk_is_blocker(client, monkeypatch):
    monkeypatch.setattr(onboarding_mod, "_probe_lemonade_devices", _stub_devices())
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 32.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 0.5)

    body = client.get("/api/onboarding/preflight").json()
    assert body["compatible"] is False
    assert any("disk" in b.lower() for b in body["blockers"])


@pytest.mark.allow_network
def test_preflight_insufficient_ram_warns(client, monkeypatch):
    monkeypatch.setattr(onboarding_mod, "_probe_lemonade_devices", _stub_devices())
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 4.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 500.0)

    body = client.get("/api/onboarding/preflight").json()
    assert body["tier"] == "insufficient"
    assert any("RAM" in w for w in body["warnings"])
    # Low RAM is advisory, not a hard block.
    assert body["compatible"] is True


@pytest.mark.allow_network
def test_preflight_lemonade_down_leaves_npu_unknown(client, monkeypatch, default_model):
    default_model["model"] = NPU_MODEL

    async def _probe():
        return {
            "lemonade_running": False,
            "npu_detected": None,
            "gpu_name": None,
            "gpu_vram_gb": None,
            "gpu_names": [],
        }

    monkeypatch.setattr(onboarding_mod, "_probe_lemonade_devices", _probe)
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 16.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 500.0)

    body = client.get("/api/onboarding/preflight").json()
    assert body["npu_detected"] is None
    assert body["lemonade_running"] is False
    assert body["lemonade_error"] is None
    assert any("cannot verify NPU" in w for w in body["warnings"])


@pytest.mark.allow_network
def test_preflight_checks_disk_under_gaia_home(client, gaia_home_dir, monkeypatch):
    monkeypatch.setattr(onboarding_mod, "_probe_lemonade_devices", _stub_devices())
    real_check = onboarding_mod.check_compatibility
    seen = {}

    def _spy(reqs, **kwargs):
        seen["install_dir"] = kwargs["install_dir"]
        return real_check(reqs, **kwargs)

    monkeypatch.setattr(onboarding_mod, "check_compatibility", _spy)
    assert client.get("/api/onboarding/preflight").status_code == 200
    assert seen["install_dir"] == gaia_home_dir


def test_detected_npu_flows_into_shared_checker():
    """Regression guard: the router feeds detected NPU into check_compatibility."""
    from gaia.hub.manifest import Requirements

    report = compatibility.check_compatibility(
        Requirements(npu=True), detected_npu=False
    )
    assert any("none was detected" in w for w in report.warnings)


@pytest.mark.allow_network
def test_preflight_allows_setup_when_recommended_model_is_already_downloaded(
    client, monkeypatch, default_model
):
    """#11254: a cached model only needs headroom, not its full download size again."""
    default_model["model"] = "Qwen4-35B-A3B-GGUF"
    monkeypatch.setattr(
        onboarding_mod,
        "_probe_lemonade_devices",
        _stub_devices(downloaded_models=["Qwen4-35B-A3B-GGUF"]),
    )
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 64.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 12.0)

    body = client.get("/api/onboarding/preflight").json()

    assert body["compatible"] is True
    assert body["blockers"] == []
    assert body["required_disk_gb"] == onboarding_mod._DOWNLOAD_HEADROOM_GB


@pytest.mark.allow_network
def test_preflight_still_blocks_when_different_model_is_downloaded(
    client, monkeypatch, default_model
):
    default_model["model"] = "Qwen4-35B-A3B-GGUF"
    monkeypatch.setattr(
        onboarding_mod,
        "_probe_lemonade_devices",
        _stub_devices(downloaded_models=["Gemma-4-E4B-it-GGUF"]),
    )
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 64.0)
    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 12.0)

    body = client.get("/api/onboarding/preflight").json()

    assert body["compatible"] is False
    assert body["blockers"]
    assert body["required_disk_gb"] > 23.3


@pytest.mark.allow_network
def test_preflight_checks_disk_at_configured_models_folder(
    client, tmp_path, monkeypatch
):
    """#11254: free space is measured on the configured models folder drive in GAIA mode."""
    from gaia.llm import lemonade_choice

    models_dir = tmp_path / "models-drive"
    models_dir.mkdir()
    monkeypatch.setattr(onboarding_mod, "_probe_lemonade_devices", _stub_devices())
    monkeypatch.setattr(
        lemonade_choice, "describe", lambda: {"mode": lemonade_choice.MODE_GAIA}
    )
    monkeypatch.setattr(
        onboarding_mod.GaiaConfig,
        "load",
        classmethod(lambda cls: cls(lemonade_models_dir=str(models_dir))),
    )
    real_check = onboarding_mod.check_compatibility
    seen = {}

    def _spy(reqs, **kwargs):
        seen["install_dir"] = kwargs["install_dir"]
        return real_check(reqs, **kwargs)

    monkeypatch.setattr(onboarding_mod, "check_compatibility", _spy)
    assert client.get("/api/onboarding/preflight").status_code == 200
    assert seen["install_dir"] == models_dir


@pytest.mark.allow_network
def test_preflight_uses_lemonade_store_path_in_external_mode(
    client, tmp_path, monkeypatch
):
    """#11254: external Lemonade mode ignores saved GAIA models dir and uses Lemonade's store."""
    from gaia.llm import lemonade_choice

    stale_dir = tmp_path / "stale-gaia-models"
    stale_dir.mkdir()
    external_dir = tmp_path / "external-lemonade-models"
    external_dir.mkdir()
    monkeypatch.setattr(
        onboarding_mod,
        "_probe_lemonade_devices",
        _stub_devices(model_store_path=str(external_dir)),
    )
    monkeypatch.setattr(
        lemonade_choice, "describe", lambda: {"mode": lemonade_choice.MODE_EXTERNAL}
    )
    monkeypatch.setattr(
        onboarding_mod.GaiaConfig,
        "load",
        classmethod(lambda cls: cls(lemonade_models_dir=str(stale_dir))),
    )
    real_check = onboarding_mod.check_compatibility
    seen = {}

    def _spy(reqs, **kwargs):
        seen["install_dir"] = kwargs["install_dir"]
        return real_check(reqs, **kwargs)

    monkeypatch.setattr(onboarding_mod, "check_compatibility", _spy)
    assert client.get("/api/onboarding/preflight").status_code == 200
    assert seen["install_dir"] == external_dir
