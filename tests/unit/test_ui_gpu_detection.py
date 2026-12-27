# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""GPU detection in the Agent UI against real captured Lemonade payloads.

The UI's two GPU probes (`/api/system/status` and the onboarding preflight)
both used `isinstance(dev, dict)` and a `"gpu" in key` substring test. Live
Lemonade reports `amd_gpu`/`nvidia_gpu` as *lists*, and Apple Silicon reports
its GPU under `metal` — so on real hardware both probes silently reported a
blank GPU name and blank VRAM (#2244 fixed the same shape mismatch in the CLI).

These tests stub only the HTTP boundary and feed the *real* captured payloads
from tests/fixtures/hardware/, so they pin the shapes rather than a mock's idea
of them.
"""

import json
import os

import pytest
from fastapi.testclient import TestClient

from gaia.llm.lemonade_manager import gpu_display_info, system_info_has_gpu
from gaia.ui.routers import onboarding as onboarding_mod
from gaia.ui.server import create_app

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "..", "fixtures", "hardware")


def load_devices(name: str):
    with open(os.path.join(FIXTURES_DIR, name), "r", encoding="utf-8") as f:
        return json.load(f)["devices"]


# Real captured payloads -> the GPU the UI should name.
# amd_dgpu_windows lists the APU's integrated graphics *first* and the discrete
# RX 7900 XTX second, with neither reporting vram_gb or `integrated` — the
# discrete card must still win, or a 7900 XTX owner is told they have
# "AMD Radeon(TM) Graphics".
REAL_PAYLOADS = [
    ("lemonade11_amd_dgpu_windows.json", "AMD Radeon RX 7900 XTX", None),
    ("lemonade11_amd_igpu_linux.json", "110501", 0.5),
    ("lemonade11_metal_macos.json", "Apple M3 Max", 51.84),
]


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class _FakeAsyncClient:
    """Routes Lemonade GETs by path suffix; unknown paths 404."""

    def __init__(self, routes):
        self._routes = routes

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def get(self, url, **_kwargs):
        for suffix, payload in self._routes.items():
            if url.endswith(suffix):
                return _FakeResponse(payload)
        return _FakeResponse({}, status_code=404)


@pytest.fixture
def stub_lemonade(monkeypatch):
    """Patch httpx.AsyncClient so the routers' real parsing runs on a fixture."""

    def _apply(routes):
        import httpx

        monkeypatch.setattr(
            httpx, "AsyncClient", lambda *a, **k: _FakeAsyncClient(routes)
        )
        monkeypatch.setattr(
            "gaia.llm.lemonade_client.LemonadeClient.get_system_info",
            lambda self, **_: routes.get("/system-info", {}),
        )

    return _apply


# ── the shared helper ────────────────────────────────────────────────────


@pytest.mark.parametrize("fixture,expected_name,expected_vram", REAL_PAYLOADS)
def test_gpu_display_info_reads_real_payloads(fixture, expected_name, expected_vram):
    name, vram = gpu_display_info(load_devices(fixture))

    assert name == expected_name
    assert vram == expected_vram


def test_gpu_display_info_no_gpu_reports_none_not_blank():
    name, vram = gpu_display_info(load_devices("cpu_only.json"))

    # None means "not detected"; "" would render as success in the UI.
    assert name is None
    assert vram is None


def test_gpu_display_info_legacy_dict_shape_still_works():
    """The pre-Lemonade-11 dict-keyed shape must keep working."""
    name, vram = gpu_display_info(load_devices("dgpu_only.json"))

    assert name == "AMD Radeon RX 7900 XTX"
    # The legacy fixtures report `memory_mb`, not `vram_gb`. We deliberately
    # don't read it: it is a synthetic shape real Lemonade 11 no longer emits,
    # and an undetected VRAM is honest where a unit-guess would not be.
    assert vram is None


def test_gpu_display_info_agrees_with_system_info_has_gpu_on_list_payload():
    """Both helpers must accept the top-level-list shape, or UI and CLI disagree."""
    with open(
        os.path.join(FIXTURES_DIR, "hardware_list.json"), "r", encoding="utf-8"
    ) as f:
        devices = json.load(f)["devices"]

    assert system_info_has_gpu(devices) is True
    assert gpu_display_info(devices) == ("Radeon Vega", None)


def test_gpu_display_info_skips_unavailable_gpu():
    """An entry present but available:false is not a detected GPU."""
    devices = {
        "nvidia_gpu": [{"available": False, "error": "no NVIDIA GPU", "name": ""}],
        "cpu": {"available": True},
    }

    assert gpu_display_info(devices) == (None, None)


def test_gpu_display_info_prefers_larger_vram():
    devices = {
        "amd_gpu": [
            {"available": True, "name": "iGPU", "vram_gb": 0.5, "integrated": True},
            {"available": True, "name": "dGPU", "vram_gb": 24.0},
        ]
    }

    assert gpu_display_info(devices) == ("dGPU", 24.0)


def test_gpu_display_info_non_numeric_vram_is_undetected_not_zero(caplog):
    devices = {"amd_gpu": [{"available": True, "name": "GPU", "vram_gb": "lots"}]}

    name, vram = gpu_display_info(devices)

    assert name == "GPU"
    assert vram is None  # never a silently-wrong 0.0
    assert "vram_gb" in caplog.text


def test_gpu_display_info_rejects_a_byte_count_as_gib(caplog):
    """A malformed server value must not advertise exabytes of VRAM (#6148)."""
    devices = {
        "amd_gpu": [
            {
                "available": True,
                "name": "AMD Radeon RX 5700 XT",
                "vram_gb": 17179869184.0,
            }
        ]
    }

    assert gpu_display_info(devices) == ("AMD Radeon RX 5700 XT", None)
    assert "implausible vram_gb" in caplog.text


@pytest.mark.parametrize(
    "raw",
    [float("nan"), float("inf"), float("-inf"), -1.0, 1024.5, True, False, "1e30"],
)
def test_gpu_display_info_rejects_non_finite_negative_and_oversized_vram(raw):
    devices = {"amd_gpu": [{"available": True, "name": "GPU", "vram_gb": raw}]}

    assert gpu_display_info(devices) == ("GPU", None)


@pytest.mark.parametrize("raw,expected", [(0, 0.0), (1024, 1024.0), ("8", 8.0)])
def test_gpu_display_info_keeps_plausible_vram_at_the_boundaries(raw, expected):
    devices = {"amd_gpu": [{"available": True, "name": "GPU", "vram_gb": raw}]}

    assert gpu_display_info(devices) == ("GPU", expected)


def test_a_bogus_vram_report_cannot_outrank_a_real_card():
    devices = {
        "amd_gpu": [
            {"available": True, "name": "Bogus", "vram_gb": 17179869184.0},
            {"available": True, "name": "AMD Radeon RX 7900 XTX", "vram_gb": 24.0},
        ]
    }

    assert gpu_display_info(devices) == ("AMD Radeon RX 7900 XTX", 24.0)


# ── /api/system/status ───────────────────────────────────────────────────


@pytest.mark.parametrize("kind,source", [("modern", "env"), ("modern", "probe")])
@pytest.mark.allow_network
def test_system_status_renders_the_complete_context_remedy(
    kind, source, stub_lemonade, monkeypatch
):
    from gaia.llm.lemonade_launcher import LemonadeTooling

    # A system install GAIA doesn't own, with no other server chosen.
    monkeypatch.setattr(
        "gaia.llm.lemonade_client.configured_lemonade_url", lambda: None
    )
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.gaia_runs_lemonade", lambda base_url=None: False
    )
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        lambda: LemonadeTooling(
            found=True,
            kind=kind,
            source=source,
            client_path="/usr/bin/lemonade",
            server_launcher="/usr/bin/lemond",
        ),
    )
    stub_lemonade(
        {
            "/health": {"model_loaded": "Gemma-4-E4B-it-GGUF"},
            "/models": {"data": []},
            "/system-info": {"devices": {}},
        }
    )
    body = TestClient(create_app(db_path=":memory:")).get("/api/system/status").json()

    if source == "env":
        assert body["start_command"] == "/usr/bin/lemond"
        assert body["start_instruction"] == "Run: /usr/bin/lemond"
        assert body["start_hint_key"] == "run_command"
        assert body["start_hint_params"] == {"command": "/usr/bin/lemond"}
    else:
        assert body["start_command"] is None
        assert "32768" in body["start_instruction"]
        assert "reload the model" in body["start_instruction"]
        # Additive structured hint for the Agent UI; the English sentence
        # above stays as the fallback for the CLI and TUI (#8080).
        assert body["start_hint_key"] == "service_context"
        assert body["start_hint_params"] == {
            "context_size": 32768,
            "command": "systemctl --user start lemond",
        }


@pytest.mark.allow_network
def test_system_status_names_the_chosen_server_not_the_tray(stub_lemonade, monkeypatch):
    """The tray starts the default server, not the one GAIA is pointed at."""
    from gaia.llm.lemonade_launcher import OTHER_SERVER_START_HINT, LemonadeTooling

    monkeypatch.setenv("LEMONADE_BASE_URL", "http://127.0.0.1:4328/api/v1")
    monkeypatch.setattr("platform.system", lambda: "Windows")
    tray = r"C:\lemonade_server\bin\LemonadeServer.exe"
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        lambda: LemonadeTooling(
            found=True, kind="modern", client_path=tray, server_launcher=tray
        ),
    )
    stub_lemonade({"/health": {}, "/models": {"data": []}, "/system-info": {}})
    body = TestClient(create_app(db_path=":memory:")).get("/api/system/status").json()

    assert body["start_command"] is None
    assert body["start_instruction"] == (
        f"The model server GAIA uses is at 127.0.0.1:4328. {OTHER_SERVER_START_HINT}"
    )
    assert body["start_hint_key"] == "chosen_server"
    assert body["start_hint_params"] == {"address": "127.0.0.1:4328"}


@pytest.mark.allow_network
def test_system_status_gives_no_start_command_for_gaias_own_server(
    stub_lemonade, monkeypatch
):
    """The app has no command to show: GAIA starts its own server by itself."""
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.gaia_runs_lemonade", lambda base_url=None: True
    )
    stub_lemonade({"/health": {}, "/models": {"data": []}, "/system-info": {}})
    body = TestClient(create_app(db_path=":memory:")).get("/api/system/status").json()

    assert body["start_command"] is None
    assert body["start_instruction"] is None


def _no_lemonade_found(monkeypatch):
    """A PC where GAIA finds no Lemonade install and runs no server of its own."""
    from gaia.llm.lemonade_launcher import LemonadeTooling

    monkeypatch.setattr(
        "gaia.llm.lemonade_client.configured_lemonade_url", lambda: None
    )
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.gaia_runs_lemonade", lambda base_url=None: False
    )
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher._macos_app_installed", lambda: False
    )
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        lambda: LemonadeTooling(found=False, kind="modern"),
    )
    monkeypatch.setattr("gaia.ui.routers.system._answered_urls", set())


@pytest.mark.allow_network
def test_a_stopped_server_that_answered_before_is_not_called_not_installed(
    stub_lemonade, monkeypatch
):
    """A server the user runs themselves stopped: it is installed, so no setup."""
    from gaia.llm.lemonade_launcher import OTHER_SERVER_START_HINT

    _no_lemonade_found(monkeypatch)
    client = TestClient(create_app(db_path=":memory:"))
    stub_lemonade({"/health": {}, "/models": {"data": []}, "/system-info": {}})
    assert client.get("/api/system/status").json()["lemonade_running"] is True

    stub_lemonade({})  # every probe 404s: the server stopped
    body = client.get("/api/system/status").json()

    assert body["lemonade_running"] is False
    assert body["start_command"] is None
    assert "gaia init" not in body["start_instruction"]
    assert "not installed" not in body["start_instruction"]
    assert body["start_instruction"].endswith(OTHER_SERVER_START_HINT)


@pytest.mark.allow_network
def test_a_server_never_seen_still_gets_setup(stub_lemonade, monkeypatch):
    """Nothing answered and nothing is installed: setup is the right remedy."""
    from gaia.llm.lemonade_launcher import NOT_INSTALLED_START_HINT

    _no_lemonade_found(monkeypatch)
    stub_lemonade({})
    body = TestClient(create_app(db_path=":memory:")).get("/api/system/status").json()

    assert body["lemonade_running"] is False
    assert body["start_instruction"] == NOT_INSTALLED_START_HINT
    assert body["start_hint_key"] == "not_installed"
    assert body["start_hint_params"] == {}


@pytest.mark.allow_network
def test_a_server_seen_at_another_address_does_not_count(stub_lemonade, monkeypatch):
    """Only the address GAIA uses now proves an install."""
    from gaia.llm.lemonade_launcher import NOT_INSTALLED_START_HINT

    _no_lemonade_found(monkeypatch)
    monkeypatch.setattr(
        "gaia.ui.routers.system._answered_urls", {"http://10.0.0.9:9000/api/v1"}
    )
    stub_lemonade({})
    body = TestClient(create_app(db_path=":memory:")).get("/api/system/status").json()

    assert body["start_instruction"] == NOT_INSTALLED_START_HINT


@pytest.mark.parametrize("fixture,expected_name,expected_vram", REAL_PAYLOADS)
@pytest.mark.allow_network
def test_system_status_reports_gpu(
    fixture, expected_name, expected_vram, stub_lemonade
):
    stub_lemonade(
        {
            "/health": {"model_loaded": "Gemma-4-E4B-it-GGUF"},
            "/models": {"data": []},
            "/system-info": {"devices": load_devices(fixture)},
        }
    )

    body = TestClient(create_app(db_path=":memory:")).get("/api/system/status").json()

    assert body["gpu_name"] == expected_name
    assert body["gpu_vram_gb"] == expected_vram


@pytest.mark.allow_network
def test_system_status_no_gpu_reports_null(stub_lemonade):
    stub_lemonade(
        {
            "/health": {"model_loaded": "Gemma-4-E4B-it-GGUF"},
            "/models": {"data": []},
            "/system-info": {"devices": load_devices("cpu_only.json")},
        }
    )

    body = TestClient(create_app(db_path=":memory:")).get("/api/system/status").json()

    assert body["gpu_name"] is None
    assert body["gpu_vram_gb"] is None


@pytest.mark.allow_network
def test_system_status_detects_npu_from_real_payload(stub_lemonade):
    """NPU detection must survive the GPU refactor (linux fixture has an NPU)."""
    stub_lemonade(
        {
            "/health": {"model_loaded": "Gemma-4-E4B-it-GGUF"},
            "/models": {"data": []},
            "/system-info": {"devices": load_devices("lemonade11_amd_igpu_linux.json")},
        }
    )

    body = TestClient(create_app(db_path=":memory:")).get("/api/system/status").json()

    assert "npu" in body["detected_devices"]


@pytest.mark.allow_network
def test_system_status_no_npu_on_macos(stub_lemonade):
    stub_lemonade(
        {
            "/health": {"model_loaded": "Gemma-4-E4B-it-GGUF"},
            "/models": {"data": []},
            "/system-info": {"devices": load_devices("lemonade11_metal_macos.json")},
        }
    )

    body = TestClient(create_app(db_path=":memory:")).get("/api/system/status").json()

    assert "npu" not in body["detected_devices"]


@pytest.mark.allow_network
def test_system_status_reports_health_query_failure(stub_lemonade):
    """A failed health/catalog probe must not masquerade as a confirmed outage."""
    stub_lemonade({})

    body = TestClient(create_app(db_path=":memory:")).get("/api/system/status").json()

    assert body["lemonade_running"] is False
    assert body["lemonade_error"] == "Lemonade health query failed"


@pytest.mark.allow_network
def test_system_status_connection_refused_keeps_not_running_state(monkeypatch):
    import httpx

    class _FailingClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def get(self, *_args, **_kwargs):
            raise httpx.ConnectError(
                "connection refused",
                request=httpx.Request("GET", "http://localhost:13305"),
            )

    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: _FailingClient())

    body = TestClient(create_app(db_path=":memory:")).get("/api/system/status").json()

    assert body["lemonade_running"] is False
    assert body["lemonade_error"] is None


# ── onboarding preflight probe ───────────────────────────────────────────


@pytest.mark.parametrize("fixture,expected_name,expected_vram", REAL_PAYLOADS)
@pytest.mark.asyncio
@pytest.mark.allow_network
async def test_onboarding_probe_reports_gpu(
    fixture, expected_name, expected_vram, stub_lemonade
):
    stub_lemonade({"/system-info": {"devices": load_devices(fixture)}})

    result = await onboarding_mod._probe_lemonade_devices()

    assert result["lemonade_running"] is True
    assert result["gpu_name"] == expected_name
    assert result["gpu_vram_gb"] == expected_vram


@pytest.mark.asyncio
@pytest.mark.allow_network
async def test_onboarding_probe_no_gpu_reports_none(stub_lemonade):
    stub_lemonade({"/system-info": {"devices": load_devices("cpu_only.json")}})

    result = await onboarding_mod._probe_lemonade_devices()

    assert result["gpu_name"] is None
    assert result["gpu_vram_gb"] is None


@pytest.mark.asyncio
@pytest.mark.allow_network
async def test_onboarding_probe_npu_flags_from_real_payloads(stub_lemonade):
    stub_lemonade(
        {"/system-info": {"devices": load_devices("lemonade11_amd_igpu_linux.json")}}
    )

    result = await onboarding_mod._probe_lemonade_devices()

    assert result["npu_detected"] is True


@pytest.mark.asyncio
@pytest.mark.allow_network
async def test_onboarding_probe_npu_absent_is_false_not_unknown(stub_lemonade):
    """Lemonade answered, so a missing NPU is a definite False (not None)."""
    stub_lemonade(
        {"/system-info": {"devices": load_devices("lemonade11_metal_macos.json")}}
    )

    result = await onboarding_mod._probe_lemonade_devices()

    assert result["npu_detected"] is False


@pytest.mark.asyncio
@pytest.mark.allow_network
async def test_onboarding_probe_reports_query_failure(monkeypatch):
    class _FailingClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def get(self, *_args, **_kwargs):
            raise RuntimeError("connection refused")

    import httpx

    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: _FailingClient())

    result = await onboarding_mod._probe_lemonade_devices()

    assert result["lemonade_running"] is False
    assert result["npu_detected"] is None
    assert result["lemonade_error"] == "Lemonade system-info query failed"


@pytest.mark.asyncio
@pytest.mark.allow_network
async def test_onboarding_probe_connection_refused_keeps_npu_unknown(monkeypatch):
    import httpx

    class _FailingClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def get(self, *_args, **_kwargs):
            raise httpx.ConnectError(
                "connection refused",
                request=httpx.Request("GET", "http://localhost:13305"),
            )

    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: _FailingClient())

    result = await onboarding_mod._probe_lemonade_devices()

    assert result["lemonade_running"] is False
    assert result["npu_detected"] is None
    assert result["lemonade_error"] is None


@pytest.mark.asyncio
@pytest.mark.allow_network
async def test_onboarding_probe_reports_non_200_query(stub_lemonade):
    stub_lemonade({})

    result = await onboarding_mod._probe_lemonade_devices()

    assert result["lemonade_running"] is False
    assert result["npu_detected"] is None
    assert result["lemonade_error"] == "Lemonade system-info query failed"
