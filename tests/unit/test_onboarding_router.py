# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Unit tests for the first-run onboarding router (gaia.ui.routers.onboarding)."""

import pytest
from fastapi.testclient import TestClient

from gaia.hub import compatibility
from gaia.llm.lemonade_client import LemonadeClientError
from gaia.ui import setup_plan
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


QWEN4 = "Qwen4-35B-A3B-GGUF"


class ModelsDrive:
    """The Lemonade setup uses, and the drive it keeps models on."""

    base_url = "http://127.0.0.1:13305/api/v1"

    def __init__(self, path):
        self.path = path
        self.free_gb = 500.0
        self.running = True
        self.downloaded = []
        self.list_error = None

    def get_system_info(self, **_kwargs):
        return {
            "model_storage": {
                "path": str(self.path),
                "free_bytes": self.free_gb * 1e9,
            }
        }

    def list_models(self, **_kwargs):
        if self.list_error:
            raise LemonadeClientError(self.list_error)
        return {
            "data": [
                {
                    "id": m,
                    "downloaded": m in self.downloaded,
                    "checkpoint": f"org/{m}:Q4",
                }
                for m in (QWEN4, "Gemma-4-E4B-it-GGUF")
            ]
        }


@pytest.fixture(autouse=True)
def models_drive(tmp_path, monkeypatch):
    drive = ModelsDrive(tmp_path / "models")
    monkeypatch.setattr(
        setup_plan,
        "_lemonade",
        lambda: {"mode": "gaia", "url": drive.base_url if drive.running else None},
    )
    monkeypatch.setattr(
        setup_plan, "_client", lambda url: drive if url is not None else None
    )
    # The same drive, read by GAIA itself while no server is up to report it.
    monkeypatch.setattr(setup_plan.model_choice, "_hf_hub_cache", lambda: drive.path)
    monkeypatch.setattr(
        setup_plan.model_choice, "_free_gb_at", lambda _p: drive.free_gb
    )
    return drive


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
    client, monkeypatch, models_drive
):
    # A server on another PC that doesn't report its drive leaves only this PC's.
    models_drive.free_gb = None
    monkeypatch.setattr(models_drive, "get_system_info", lambda **_k: {})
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
    qwen4_pc, models_drive
):
    # GAIA's own drive has room; the one the model goes to doesn't.
    models_drive.free_gb = 10.0

    body = qwen4_pc(home_free_gib=500.0)

    assert body["compatible"] is False
    [blocker] = body["blockers"]
    assert QWEN4 in blocker
    assert "10.0 GB is free" in blocker
    assert str(models_drive.path) in blocker
    assert body["disk_free_gb"] == 10.0
    short = body["disk_short"]
    assert short["need_gb"] == body["required_disk_gb"]
    assert short["free_gb"] == 10.0
    assert short["free_up_gb"] == pytest.approx(short["need_gb"] - 10.0, abs=0.11)
    assert short["path"] == str(models_drive.path)
    assert short["model"] == QWEN4


@pytest.fixture
def qwen4_pc(client, monkeypatch, default_model):
    """Read the preflight on a PC whose chat model is Qwen4."""
    default_model["model"] = QWEN4
    monkeypatch.setattr(compatibility, "detect_total_memory_gb", lambda: 64.0)

    def read(home_free_gib, **devices):
        monkeypatch.setattr(
            onboarding_mod, "_probe_lemonade_devices", _stub_devices(**devices)
        )
        monkeypatch.setattr(
            compatibility, "detect_free_disk_gb", lambda _p: home_free_gib
        )
        resp = client.get("/api/onboarding/preflight")
        assert resp.status_code == 200
        return resp.json()

    return read


@pytest.mark.allow_network
def test_preflight_asks_no_model_sized_space_for_a_downloaded_model(
    qwen4_pc, models_drive
):
    models_drive.downloaded = [QWEN4]
    models_drive.free_gb = 14.0

    body = qwen4_pc(home_free_gib=13.0)

    assert body["blockers"] == []
    assert body["compatible"] is True
    assert body["required_disk_gb"] < 6
    assert body["disk_short"] is None
    assert body["warnings"] == []


@pytest.mark.allow_network
def test_preflight_still_blocks_a_full_gaia_drive_with_the_model_downloaded(
    qwen4_pc, models_drive, gaia_home_dir
):
    models_drive.downloaded = [QWEN4]

    body = qwen4_pc(home_free_gib=0.5)

    assert body["compatible"] is False
    assert any("disk" in b.lower() for b in body["blockers"])
    assert body["disk_short"] == {
        "need_gb": 2.1,
        "free_gb": 0.5,
        "free_up_gb": 1.6,
        "path": str(gaia_home_dir),
        "model": None,
    }


@pytest.mark.allow_network
def test_preflight_names_gaias_own_drive_first_when_both_are_short(
    qwen4_pc, models_drive, gaia_home_dir
):
    # No other model helps while GAIA's own drive is full.
    models_drive.free_gb = 10.0

    body = qwen4_pc(home_free_gib=0.5)

    assert len(body["blockers"]) == 2
    assert body["disk_short"]["path"] == str(gaia_home_dir)
    assert body["disk_short"]["model"] is None


@pytest.mark.allow_network
def test_preflight_blocks_a_full_models_drive_with_the_model_downloaded(
    qwen4_pc, models_drive
):
    models_drive.downloaded = [QWEN4]
    models_drive.free_gb = 0.5

    body = qwen4_pc(home_free_gib=500.0)

    assert body["compatible"] is False
    [blocker] = body["blockers"]
    assert "Not enough disk space" in blocker
    assert "0.5 GB is free" in blocker
    assert str(models_drive.path) in blocker
    assert body["disk_short"] == {
        "need_gb": 2.0,
        "free_gb": 0.5,
        "free_up_gb": 1.5,
        "path": str(models_drive.path),
        "model": None,
    }


@pytest.mark.allow_network
def test_preflight_still_blocks_when_different_model_is_downloaded(
    qwen4_pc, models_drive
):
    models_drive.downloaded = ["Gemma-4-E4B-it-GGUF"]
    models_drive.free_gb = 10.0

    body = qwen4_pc(home_free_gib=500.0)

    assert body["compatible"] is False
    [blocker] = body["blockers"]
    assert QWEN4 in blocker
    assert body["required_disk_gb"] > onboarding_mod._DOWNLOAD_HEADROOM_GB


@pytest.mark.allow_network
def test_preflight_lets_a_model_go_to_a_roomy_drive_when_gaias_own_is_small(
    qwen4_pc, models_drive
):
    models_drive.free_gb = 500.0
    assert qwen4_pc(home_free_gib=10.0)["blockers"] == []


@pytest.mark.allow_network
def test_preflight_counts_a_partial_download_only_for_the_bytes_it_has(
    qwen4_pc, models_drive, monkeypatch
):
    full = qwen4_pc(home_free_gib=500.0)["required_disk_gb"]
    monkeypatch.setattr(
        "gaia.installer.init_command.bytes_already_on_disk",
        lambda _client, ids, _store: {m: 10_000_000_000 for m in ids},
    )
    models_drive.free_gb = full - 11

    body = qwen4_pc(home_free_gib=500.0)
    assert body["required_disk_gb"] == pytest.approx(full - 10, abs=0.11)
    assert body["compatible"] is False

    models_drive.free_gb = full - 9
    assert qwen4_pc(home_free_gib=500.0)["compatible"] is True


@pytest.mark.parametrize("why", ["not running", "list failed"])
@pytest.mark.allow_network
def test_preflight_warns_when_it_cannot_tell_if_the_model_is_downloaded(
    qwen4_pc, models_drive, why
):
    if why == "not running":
        models_drive.running = False
    else:
        models_drive.list_error = "500"
    models_drive.free_gb = 14.0

    body = qwen4_pc(home_free_gib=13.0, lemonade_running=False)

    assert body["compatible"] is True
    [warning] = [w for w in body["warnings"] if QWEN4 in w]
    assert "can't tell yet" in warning
    assert "14.0 GB" in warning


@pytest.mark.allow_network
def test_preflight_blocks_a_full_models_drive_before_the_server_is_up(
    qwen4_pc, models_drive
):
    models_drive.running = False
    models_drive.free_gb = 0.4

    body = qwen4_pc(home_free_gib=500.0, lemonade_running=False)

    assert body["compatible"] is False
    assert any(str(models_drive.path) in b for b in body["blockers"])


@pytest.mark.allow_network
def test_preflight_warns_when_the_lemonade_choice_cannot_be_read(qwen4_pc, monkeypatch):
    def broken():
        raise setup_plan.SetupPlanError("config.json is not valid JSON")

    monkeypatch.setattr(setup_plan, "_lemonade", broken)

    body = qwen4_pc(home_free_gib=13.0)

    assert body["compatible"] is True
    assert any("not valid JSON" in w for w in body["warnings"])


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
