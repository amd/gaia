# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for GAIA Agent UI FastAPI server.

Tests all API endpoints using TestClient with an in-memory database.
LLM and RAG calls are mocked - these tests validate HTTP layer behavior.
"""

import asyncio
import hashlib
import logging
import os
import re
import tempfile
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from gaia.ui.server import _sanitize_static_path, create_app
from gaia.ui.utils import ALLOWED_EXTENSIONS
from gaia.ui.utils import compute_file_hash as _compute_file_hash

logger = logging.getLogger(__name__)


@pytest.fixture
def app():
    """Create FastAPI app with in-memory database."""
    return create_app(db_path=":memory:")


@pytest.fixture
def client(app):
    """Create test client for the app."""
    return TestClient(app)


@pytest.fixture
def db(app):
    """Access the database from app state."""
    return app.state.db


def _seed_cloud_catalog(monkeypatch, model_id):
    """Register *model_id* as cloud the way ``/models`` reports it; undone after."""
    from gaia.llm import lemonade_client as lc

    monkeypatch.setattr(lc, "_CLOUD_MODELS", lc._CLOUD_MODELS)
    monkeypatch.setattr(lc, "_CLOUD_PROVIDERS", lc._CLOUD_PROVIDERS)
    lc.record_cloud_models({"data": [{"id": model_id, "recipe": "cloud"}]})


class TestHealthEndpoint:
    """Tests for /api/health endpoint."""

    def test_health_returns_ok(self, client):
        resp = client.get("/api/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert data["service"] == "gaia-agent-ui"

    def test_health_reveals_no_user_data(self, client, db):
        db.create_session(title="Test")
        resp = client.get("/api/health")
        assert resp.json() == {"status": "ok", "service": "gaia-agent-ui"}


class TestSystemStatus:
    """Tests for /api/system/status endpoint."""

    @patch("httpx.AsyncClient")
    def test_system_status_names_this_pcs_default_even_with_nothing_loaded(
        self, mock_httpx_cls, client
    ):
        """The UI's load and download actions target default_model_name, so it
        must name the machine's default, not the Gemma floor, when no model is
        loaded (a Strix Halo whose gaia init recorded Qwen3.8 Flash)."""
        import httpx

        from gaia.config import GaiaConfig

        cfg = GaiaConfig()
        cfg.default_model = "user.Qwen3.8-Flash-Next-GGUF"
        cfg.save()
        mock_httpx_cls.side_effect = httpx.ConnectError("down")
        data = client.get("/api/system/status").json()
        assert data["default_model_name"] == "user.Qwen3.8-Flash-Next-GGUF"
        assert data["default_model_is_cloud"] is False

    @patch("httpx.AsyncClient")
    def test_system_status_flags_a_cloud_model(self, mock_httpx_cls, client, db):
        """Settings hides download/load/context controls for a cloud model."""
        import httpx

        db.set_setting("custom_model", "amd.DeepSeek-V4.1-Flash")
        mock_httpx_cls.side_effect = httpx.ConnectError("down")
        data = client.get("/api/system/status").json()
        assert data["default_model_name"] == "amd.DeepSeek-V4.1-Flash"
        assert data["default_model_is_cloud"] is True

    @patch("httpx.AsyncClient")
    def test_system_status_flags_a_discovered_cloud_model(
        self, mock_httpx_cls, client, db, monkeypatch
    ):
        """A cloud provider known only from the catalog is still cloud."""
        import httpx

        _seed_cloud_catalog(monkeypatch, "opencode.big-model")
        db.set_setting("custom_model", "opencode.big-model")
        mock_httpx_cls.side_effect = httpx.ConnectError("down")

        data = client.get("/api/system/status").json()

        assert data["default_model_is_cloud"] is True

    def test_system_status_returns_200(self, client):
        resp = client.get("/api/system/status")
        assert resp.status_code == 200
        data = resp.json()
        assert "lemonade_running" in data
        assert "model_loaded" in data
        assert "disk_space_gb" in data
        assert "version" in data

    def test_system_status_names_the_real_data_folder(self, tmp_path):
        """Privacy showed a hard-coded ~/.gaia/chat/, wrong under GAIA_HOME."""
        db_file = tmp_path / "home" / "chat" / "gaia_chat.db"
        data = (
            TestClient(create_app(db_path=str(db_file)))
            .get("/api/system/status")
            .json()
        )
        assert data["data_dir"] == str(db_file.parent)

    def test_system_status_reports_no_folder_for_an_in_memory_database(self, client):
        assert client.get("/api/system/status").json()["data_dir"] is None

    def test_system_status_lemonade_field_is_boolean(self, client):
        """lemonade_running should be a boolean regardless of server state."""
        resp = client.get("/api/system/status")
        data = resp.json()
        assert isinstance(data["lemonade_running"], bool)

    def test_system_status_has_version(self, client):
        resp = client.get("/api/system/status")
        data = resp.json()
        from gaia.version import __version__

        assert data["version"] == __version__

    def test_unreadable_config_is_reported_not_hidden(
        self, client, tmp_path, monkeypatch, gaia_owned_lemonade
    ):
        bad = tmp_path / "config.json"
        bad.write_text("{not json", encoding="utf-8")
        monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", bad)

        data = client.get("/api/system/status").json()

        assert data["config_error"] is not None
        assert str(bad) in data["config_error"]
        assert "not valid JSON" in data["config_error"]
        # The config names the model, so an unreadable one leaves it unknown.
        assert data["default_model_name"] is None
        # It names the Lemonade server too, so that is unknown as well.
        assert data["lemonade_url"] is None

    def test_valid_config_reports_its_profile_and_no_error(
        self, client, tmp_path, monkeypatch
    ):
        good = tmp_path / "config.json"
        good.write_text('{"profile": "npu"}', encoding="utf-8")
        monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", good)

        data = client.get("/api/system/status").json()

        assert data["config_error"] is None
        assert data["active_profile"] == "npu"

    def test_system_status_has_all_fields(self, client):
        resp = client.get("/api/system/status")
        data = resp.json()
        expected_fields = [
            "lemonade_running",
            "model_loaded",
            "embedding_model_loaded",
            "disk_space_gb",
            "memory_available_gb",
            "initialized",
            "version",
        ]
        for field in expected_fields:
            assert field in data, f"Missing field: {field}"

    def test_system_status_reports_a_failed_desktop_setup(
        self, client, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("GAIA_HOME", str(tmp_path))
        assert client.get("/api/system/status").json()["setup_error"] is None

        reason = "Gemma-4-E4B-it-GGUF - Not enough free memory to load it."
        (tmp_path / "electron-install-state.json").write_text(
            f'{{"state": "ready", "init": "failed", "initError": "{reason}"}}',
            encoding="utf-8",
        )
        assert client.get("/api/system/status").json()["setup_error"] == reason

    def test_system_status_disk_space_non_negative(self, client):
        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["disk_space_gb"] >= 0

    def test_system_status_names_the_processor_without_a_support_verdict(self, client):
        """No machine is flagged unsupported: Settings shows the CPU for info only."""
        with patch("gaia.device.get_processor_name", return_value="Apple M3 Max"):
            resp = client.get("/api/system/status")
        data = resp.json()
        assert data["processor_name"] == "Apple M3 Max"
        assert "device_supported" not in data

    @patch("httpx.AsyncClient")
    def test_system_status_llm_health_fields_have_safe_defaults(
        self, mock_httpx_cls, client
    ):
        """New LLM health fields are present with safe defaults when Lemonade is down."""
        # Simulate Lemonade being unreachable
        mock_client = AsyncMock()
        mock_client.get.side_effect = Exception("Connection refused")
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        # Ensure default localhost URL is used regardless of env
        env_override = {"LEMONADE_BASE_URL": "http://localhost:13305/api/v1"}
        with patch.dict(os.environ, env_override, clear=False):
            resp = client.get("/api/system/status")
        data = resp.json()
        # Fields must be present
        assert "context_size_sufficient" in data
        assert "model_downloaded" in data
        assert "default_model_name" in data
        assert "lemonade_url" in data
        # Safe defaults: don't warn when server is simply unreachable
        assert data["context_size_sufficient"] is True  # Don't block on unknown
        assert data["model_downloaded"] is None  # Unknown when server not running
        assert data["default_model_name"] == "Gemma-4-E4B-it-GGUF"
        assert data["lemonade_url"] == "http://localhost:13305"

    @patch("httpx.AsyncClient")
    def test_system_status_lemonade_url_parsed_from_env(self, mock_httpx_cls, client):
        """lemonade_url is the scheme+host origin extracted from LEMONADE_BASE_URL."""
        # Simulate Lemonade being unreachable (focus: URL parsing only)
        mock_client = AsyncMock()
        mock_client.get.side_effect = Exception("Connection refused")
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        with patch.dict(
            os.environ,
            {"LEMONADE_BASE_URL": "http://my-server:9000/api/v1"},
            clear=False,
        ):
            resp = client.get("/api/system/status")
        data = resp.json()
        assert data["lemonade_url"] == "http://my-server:9000"

    @patch("httpx.AsyncClient")
    def test_system_status_context_size_insufficient(self, mock_httpx_cls, client):
        """context_size_sufficient is False when loaded context < 32768 tokens."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": "Gemma-4-E4B-it-GGUF",
            "version": "9.2.0",
            "all_models_loaded": [
                {
                    "model_name": "Gemma-4-E4B-it-GGUF",
                    "type": "llm",
                    "device": "amd_npu",
                    "recipe_options": {"ctx_size": 4096},  # Way too small
                }
            ],
        }
        models_data = {"data": [{"id": "Gemma-4-E4B-it-GGUF", "downloaded": True}]}

        # Map URL suffix → response
        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            if "/stats" in url:
                return make_response(404, {})
            if "/system-info" in url:
                return make_response(404, {})
            return make_response(200, models_data)

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["lemonade_running"] is True
        assert data["model_loaded"] == "Gemma-4-E4B-it-GGUF"
        assert data["model_context_size"] == 4096
        assert data["context_size_sufficient"] is False

    @patch("httpx.AsyncClient")
    def test_a_cloud_model_is_never_called_too_small(self, mock_httpx_cls, client):
        """Lemonade reports ctx_size 4096 for every cloud model — a placeholder."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": "fireworks.deepseek-v4p1-flash-1214",
            "version": "2026.39.1",
            "all_models_loaded": [
                {
                    "model_name": "fireworks.deepseek-v4p1-flash-1214",
                    "recipe": "cloud",
                    "device": "none",
                    "recipe_options": {"ctx_size": 4096},
                }
            ],
        }

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            return make_response(404, {})

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        data = client.get("/api/system/status").json()
        assert data["model_loaded"] == "fireworks.deepseek-v4p1-flash-1214"
        assert data["model_context_size"] is None
        assert data["context_size_sufficient"] is True

    @patch("httpx.AsyncClient")
    def test_system_status_context_size_sufficient(self, mock_httpx_cls, client):
        """context_size_sufficient is True when loaded context >= 32768 tokens."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": "Qwen3.5-35B-A3B-GGUF",
            "version": "9.2.0",
            "all_models_loaded": [
                {
                    "model_name": "Qwen3.5-35B-A3B-GGUF",
                    "type": "llm",
                    "device": "amd_npu",
                    "recipe_options": {"ctx_size": 32768},
                }
            ],
        }
        models_data = {"data": [{"id": "Qwen3.5-35B-A3B-GGUF", "downloaded": True}]}

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            if "/stats" in url:
                return make_response(404, {})
            if "/system-info" in url:
                return make_response(404, {})
            return make_response(200, models_data)

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["lemonade_running"] is True
        assert data["model_context_size"] == 32768
        assert data["context_size_sufficient"] is True

    @patch("httpx.AsyncClient")
    def test_system_status_ctx_size_clamped_to_model_ceiling(
        self, mock_httpx_cls, client
    ):
        """recipe_options.ctx_size is Lemonade's config echo of what was
        REQUESTED, not a measurement — it can report the request even after
        silently capping the real window lower (#2992). The reported
        model_context_size must be clamped to max_context_window, matching
        the CLI's LemonadeManager clamp, so the UI never shows a different
        (higher, wrong) context than the CLI for the same running server."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": "Gemma-4-E4B-it-GGUF",
            "version": "9.2.0",
            "all_models_loaded": [
                {
                    "model_name": "Gemma-4-E4B-it-GGUF",
                    "type": "llm",
                    "device": "amd_npu",
                    # Requested 65536 (echoed back as "sufficient"), but the
                    # model's real trained ceiling is 16384 — below GAIA's
                    # 32768 minimum.
                    "recipe_options": {"ctx_size": 65536},
                    "max_context_window": 16384,
                }
            ],
        }
        models_data = {"data": [{"id": "Gemma-4-E4B-it-GGUF", "downloaded": True}]}

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            if "/stats" in url:
                return make_response(404, {})
            if "/system-info" in url:
                return make_response(404, {})
            return make_response(200, models_data)

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["lemonade_running"] is True
        assert data["model_context_size"] == 16384, (
            "Must report the real ceiling, not the raw recipe_options echo "
            "that merely repeats the 65536 that was requested."
        )
        assert data["context_size_sufficient"] is False, (
            "The echo alone (65536) would read as sufficient — only the "
            "clamped real ceiling (16384 < 32768) reveals it is not."
        )

    @patch("httpx.AsyncClient")
    def test_system_status_model_not_downloaded(self, mock_httpx_cls, client):
        """model_downloaded is False when no model is loaded and default not in catalog."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": None,  # No model loaded
            "version": "9.2.0",
            "all_models_loaded": [],
        }
        # show_all=true catalog: default model present but NOT downloaded
        catalog_data = {
            "data": [
                {
                    "id": "Qwen3.5-35B-A3B-GGUF",
                    "downloaded": False,
                }
            ]
        }

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            if "/stats" in url:
                return make_response(404, {})
            if "/system-info" in url:
                return make_response(404, {})
            # Both /models and /models?show_all=true return catalog_data
            return make_response(200, catalog_data)

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["lemonade_running"] is True
        assert data["model_loaded"] is None
        assert data["model_downloaded"] is False

    @patch("httpx.AsyncClient")
    def test_system_status_model_downloaded_but_not_loaded(
        self, mock_httpx_cls, client
    ):
        """model_downloaded is True when default model is in catalog and downloaded."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": None,  # No model currently loaded
            "version": "9.2.0",
            "all_models_loaded": [],
        }
        catalog_data = {
            "data": [
                {
                    "id": "Gemma-4-E4B-it-GGUF",
                    "downloaded": True,  # Model IS downloaded, just not loaded yet
                }
            ]
        }

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            if "/stats" in url:
                return make_response(404, {})
            if "/system-info" in url:
                return make_response(404, {})
            return make_response(200, catalog_data)

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["lemonade_running"] is True
        assert data["model_loaded"] is None
        assert data["model_downloaded"] is True

    @patch("httpx.AsyncClient")
    def test_system_status_context_size_zero_is_unknown(self, mock_httpx_cls, client):
        """ctx_size=0 means "not yet measured" — treat as unknown, don't warn.

        Lemonade reports ctx_size=0/absent until the model's real context is
        populated, so a 0 on load must NOT flip context_size_sufficient to
        False and fire a false "context too small" banner (issue #2400).
        """
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": "Qwen3.5-35B-A3B-GGUF",
            "version": "9.2.0",
            "all_models_loaded": [
                {
                    "model_name": "Qwen3.5-35B-A3B-GGUF",
                    "type": "llm",
                    "device": "cpu",
                    "recipe_options": {"ctx_size": 0},  # Explicitly zero
                }
            ],
        }

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            return make_response(404, {})

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["model_context_size"] == 0
        # Unknown ctx (0) keeps the safe default — no false "too small" warning.
        assert data["context_size_sufficient"] is True

    @patch("httpx.AsyncClient")
    def test_system_status_model_downloaded_unknown_when_catalog_fails(
        self, mock_httpx_cls, client
    ):
        """model_downloaded stays None when the /models?show_all call raises."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": None,
            "version": "9.2.0",
            "all_models_loaded": [],
        }

        call_count = {"n": 0}

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            if "/stats" in url or "/system-info" in url:
                return make_response(404, {})
            # First /models call (regular catalog) succeeds with empty list;
            # second call (?show_all=true) raises to simulate a network failure.
            call_count["n"] += 1
            if call_count["n"] == 1:
                return make_response(200, {"data": []})
            import httpx

            raise httpx.ReadTimeout("catalog timeout")

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["lemonade_running"] is True
        assert data["model_loaded"] is None
        # Should stay None — don't report False when we couldn't check
        assert data["model_downloaded"] is None
        assert any("catalog timeout" in w for w in data["probe_warnings"])

    @patch("httpx.AsyncClient")
    def test_system_status_model_name_case_insensitive_match(
        self, mock_httpx_cls, client
    ):
        """Context size is extracted even when model name casing differs."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        # health returns lowercase model name, model_loaded uses mixed case
        health_data = {
            "status": "ok",
            "model_loaded": "Qwen3.5-35B-A3B-GGUF",
            "version": "9.2.0",
            "all_models_loaded": [
                {
                    "model_name": "qwen3.5-35b-a3b-gguf",  # lowercase from server
                    "type": "llm",
                    "device": "amd_npu",
                    "recipe_options": {"ctx_size": 32768},
                }
            ],
        }

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            return make_response(200, {"data": []})

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["model_context_size"] == 32768
        assert data["context_size_sufficient"] is True

    @patch("httpx.AsyncClient")
    def test_system_status_model_loaded_derived_from_all_models_loaded(
        self, mock_httpx_cls, client
    ):
        """model_loaded is derived from all_models_loaded when root field is absent.

        Some Lemonade versions do not include a root-level model_loaded field.
        The UI must still detect the loaded model (and avoid showing the
        'model not downloaded' banner).
        """
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        # health has no root-level model_loaded — only all_models_loaded
        health_data = {
            "status": "ok",
            # model_loaded intentionally absent
            "version": "9.3.0",
            "all_models_loaded": [
                {
                    "model_name": "Qwen3.5-35B-A3B-GGUF",
                    "type": "llm",
                    "device": "amd_npu",
                    "recipe_options": {"ctx_size": 32768},
                }
            ],
        }

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            return make_response(200, {"data": []})

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        # Model should be detected even without root-level model_loaded
        assert data["model_loaded"] == "Qwen3.5-35B-A3B-GGUF"
        assert data["model_context_size"] == 32768
        assert data["context_size_sufficient"] is True
        assert data["model_device"] == "amd_npu"

    @patch("httpx.AsyncClient")
    def test_system_status_wrong_model_loaded(self, mock_httpx_cls, client):
        """expected_model_loaded is False when a different model is running."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": "SomeOtherModel-7B-GGUF",
            "version": "9.3.0",
            "all_models_loaded": [
                {
                    "model_name": "SomeOtherModel-7B-GGUF",
                    "type": "llm",
                    "device": "cpu",
                    "recipe_options": {"ctx_size": 32768},
                }
            ],
        }

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            return make_response(200, {"data": []})

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["model_loaded"] == "SomeOtherModel-7B-GGUF"
        assert data["expected_model_loaded"] is False
        assert data["default_model_name"] == "Gemma-4-E4B-it-GGUF"

    @patch("httpx.AsyncClient")
    def test_system_status_expected_model_loaded(self, mock_httpx_cls, client):
        """expected_model_loaded is True when the default model is running."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": "Gemma-4-E4B-it-GGUF",
            "version": "9.3.0",
            "all_models_loaded": [
                {
                    "model_name": "Gemma-4-E4B-it-GGUF",
                    "type": "llm",
                    "device": "amd_npu",
                    "recipe_options": {"ctx_size": 32768},
                }
            ],
        }

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            return make_response(200, {"data": []})

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["expected_model_loaded"] is True

    @patch("httpx.AsyncClient")
    def test_system_status_other_model_window_is_not_judged(
        self, mock_httpx_cls, client
    ):
        """Indexing's small vision model is not chat's model, so its window can't
        make chat's window "too small"; chat reloads its own model at full size."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": "TinyModel-0.5B-GGUF",
            "version": "9.3.0",
            "all_models_loaded": [
                {
                    "model_name": "TinyModel-0.5B-GGUF",
                    "type": "llm",
                    "device": "cpu",
                    "recipe_options": {"ctx_size": 4096},
                }
            ],
        }

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            return make_response(200, {"data": []})

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["model_loaded"] == "TinyModel-0.5B-GGUF"
        assert data["expected_model_loaded"] is False
        assert data["context_size_sufficient"] is True
        assert data["model_context_size"] == 4096

    @patch("httpx.AsyncClient")
    def test_system_status_picked_model_not_loaded_yet(self, mock_httpx_cls, client):
        """A picked model that another model still holds the slot for is named
        as downloaded, so the UI can load it rather than wait on a send."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": "gemma4-it-e4b-FLM",
            "all_models_loaded": [
                {
                    "model_name": "gemma4-it-e4b-FLM",
                    "type": "llm",
                    "device": "npu",
                    "recipe_options": {"ctx_size": 65536},
                }
            ],
        }
        catalog = {
            "data": [
                {"id": "gemma4-it-e4b-FLM", "downloaded": True, "size": 9.1},
                {"id": "Qwen4-35B-A3B-GGUF", "downloaded": True, "size": 37.1},
            ]
        }

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            if "/models" in url:
                return make_response(200, catalog)
            return make_response(200, {})

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        client.put("/api/settings", json={"custom_model": "Qwen4-35B-A3B-GGUF"})
        data = client.get("/api/system/status").json()
        assert data["model_loaded"] == "gemma4-it-e4b-FLM"
        assert data["default_model_name"] == "Qwen4-35B-A3B-GGUF"
        assert data["expected_model_loaded"] is False
        assert data["model_downloaded"] is True
        assert data["default_model_size_gb"] == 37.1

    @patch("httpx.AsyncClient")
    def test_system_status_sizes_match_setup(self, mock_httpx_cls, client):
        """Lemonade's 34.59 (GiB) for Qwen4 reads as GAIA's 37.1 GB; a model
        GAIA has no figure for keeps Lemonade's."""
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": "TinyModel-0.5B-GGUF",
            "all_models_loaded": [
                {
                    "model_name": "TinyModel-0.5B-GGUF",
                    "type": "llm",
                    "recipe_options": {"ctx_size": 4096},
                }
            ],
        }
        catalog = {
            "data": [
                {"id": "TinyModel-0.5B-GGUF", "downloaded": True, "size": 0.4},
                {"id": "Qwen4-35B-A3B-GGUF", "downloaded": True, "size": 34.59},
            ]
        }

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            if "/models" in url:
                return make_response(200, catalog)
            return make_response(200, {})

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        client.put("/api/settings", json={"custom_model": "Qwen4-35B-A3B-GGUF"})
        data = client.get("/api/system/status").json()
        assert data["model_size_gb"] == 0.4
        assert data["default_model_size_gb"] == 37.1

    @pytest.mark.parametrize(
        "query, expected",
        [("", ("new chat", False)), ("?fresh=true", ("model pick retry", True))],
    )
    def test_warm_up_retry_of_a_pick_is_fresh(
        self, client, monkeypatch, query, expected
    ):
        """Try again on a failed pick queues behind a running warm-up."""
        from gaia.ui import warmup

        asked = []
        monkeypatch.setattr(
            warmup,
            "request_warm_up",
            lambda reason, fresh=False: asked.append((reason, fresh)),
        )
        assert client.post(f"/api/system/warm-up{query}").status_code == 200
        assert asked == [expected]

    @patch("httpx.AsyncClient")
    def test_system_status_custom_model_respected(self, mock_httpx_cls, client):
        """expected_model_loaded is True when the loaded model matches the
        custom_model override stored in settings."""
        # Store a custom model override
        client.put(
            "/api/settings",
            json={"custom_model": "huihui-ai/Huihui-Qwen3.5-35B-A3B-abliterated"},
        )

        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        health_data = {
            "status": "ok",
            "model_loaded": "huihui-ai/Huihui-Qwen3.5-35B-A3B-abliterated",
            "version": "9.3.0",
            "all_models_loaded": [
                {
                    "model_name": "huihui-ai/Huihui-Qwen3.5-35B-A3B-abliterated",
                    "type": "llm",
                    "device": "amd_npu",
                    "recipe_options": {"ctx_size": 32768},
                }
            ],
        }

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            return make_response(200, {"data": []})

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        resp = client.get("/api/system/status")
        data = resp.json()
        assert data["expected_model_loaded"] is True
        assert (
            data["default_model_name"] == "huihui-ai/Huihui-Qwen3.5-35B-A3B-abliterated"
        )

    @staticmethod
    def _serve_health(mock_httpx_cls, health_data, catalog=None):
        mock_client = AsyncMock()

        def make_response(status_code, json_data):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data
            return resp

        async def mock_get(url, **kwargs):
            if "/health" in url:
                return make_response(200, health_data)
            return make_response(200, {"data": catalog or []})

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

    @pytest.mark.parametrize("data", ["x", ["x"], {"id": "a"}])
    @patch("httpx.AsyncClient")
    def test_a_malformed_model_list_is_named_not_reported_as_down(
        self, mock_httpx_cls, client, data
    ):
        """#7219: /health answers and chats work; only /models is malformed."""
        mock_client = AsyncMock()

        async def mock_get(url, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            if "/health" in url:
                resp.json.return_value = {"status": "ok", "all_models_loaded": []}
            elif "/models" in url:
                resp.json.return_value = {"object": "list", "data": data}
            else:
                resp.json.return_value = {}
            return resp

        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        status = client.get("/api/system/status").json()

        assert status["lemonade_running"] is True
        assert status["lemonade_probe"] == "ok"
        assert status["lemonade_error"] is None
        shape_warnings = [
            w
            for w in status["probe_warnings"]
            if "model list came back in an unexpected shape" in w
        ]
        # One fault, one warning: the download check reads the same list.
        assert len(shape_warnings) == 1, status["probe_warnings"]
        assert not any("gaia init" in w for w in status["probe_warnings"])

    _EMBEDDER = {
        "model_name": "nomic-embed-text-v2-moe-GGUF",
        "type": "embedding",
        "device": "cpu",
        "recipe_options": {"ctx_size": 4096},
    }

    @patch("httpx.AsyncClient")
    def test_system_status_embedder_in_root_field_is_not_the_chat_model(
        self, mock_httpx_cls, client
    ):
        """Lemonade's root model_loaded names the last load — often the
        embedder. The chat model running beside it must be the one reported,
        not a 'wrong model' warning."""
        client.put("/api/settings", json={"custom_model": "amd.DeepSeek-V4.1-Flash"})
        self._serve_health(
            mock_httpx_cls,
            {
                "status": "ok",
                "model_loaded": "nomic-embed-text-v2-moe-GGUF",
                "version": "2026.40.0",
                "all_models_loaded": [
                    self._EMBEDDER,
                    {
                        "model_name": "amd.DeepSeek-V4.1-Flash",
                        "type": "llm",
                        "recipe": "cloud",
                        "device": "none",
                        "recipe_options": {"ctx_size": 4096},
                    },
                ],
            },
        )

        data = client.get("/api/system/status").json()
        assert data["model_loaded"] == "amd.DeepSeek-V4.1-Flash"
        assert data["expected_model_loaded"] is True
        assert data["embedding_model_loaded"] is True

    @patch("httpx.AsyncClient")
    def test_system_status_only_embedder_loaded_reports_no_chat_model(
        self, mock_httpx_cls, client
    ):
        """With only the embedder resident there is no chat model, so there is
        no 'wrong model loaded' verdict to give."""
        client.put("/api/settings", json={"custom_model": "amd.DeepSeek-V4.1-Flash"})
        self._serve_health(
            mock_httpx_cls,
            {
                "status": "ok",
                "model_loaded": "nomic-embed-text-v2-moe-GGUF",
                "version": "2026.40.0",
                "all_models_loaded": [self._EMBEDDER],
            },
            catalog=[{"id": "amd.DeepSeek-V4.1-Flash", "downloaded": True}],
        )

        data = client.get("/api/system/status").json()
        assert data["model_loaded"] is None
        assert data["expected_model_loaded"] is not False
        assert data["embedding_model_loaded"] is True


class TestCustomModelIsTheChosenModel:
    """Settings > Advanced's custom model is the model the sidecar warms (#7217)."""

    @pytest.fixture(autouse=True)
    def _private_config(self, monkeypatch, tmp_path):
        monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")

    def test_saving_a_custom_model_records_it_as_the_last_model(self, client):
        from gaia.config import GaiaConfig
        from gaia.llm.lemonade_client import resolve_chat_model

        GaiaConfig.save_keys(
            {
                "last_model": "fireworks.deepseek-v4p1-flash-1214",
                "last_provider": "fireworks",
            }
        )
        resp = client.put(
            "/api/settings", json={"custom_model": " opencode.big-model "}
        )

        assert resp.status_code == 200
        assert GaiaConfig.load().last_model == "opencode.big-model"
        # The flagship sidecar's start-up warm-up loads resolve_chat_model().
        assert resolve_chat_model() == "opencode.big-model"

    def test_clearing_the_custom_model_clears_the_last_model(self, client):
        from gaia.config import GaiaConfig

        client.put("/api/settings", json={"custom_model": "opencode.big-model"})
        client.put("/api/settings", json={"custom_model": ""})

        cfg = GaiaConfig.load()
        assert cfg.last_model is None
        assert cfg.last_provider is None

    def test_omitting_the_custom_model_leaves_the_last_model(self, client):
        from gaia.config import GaiaConfig

        GaiaConfig.save_keys({"last_model": "Qwen4-35B-A3B-GGUF"})
        client.put("/api/settings", json={"agent_mode": "manual"})

        assert GaiaConfig.load().last_model == "Qwen4-35B-A3B-GGUF"

    def test_an_unwritable_config_fails_the_save_and_keeps_the_old_model(
        self, client, db
    ):
        from gaia.config import GaiaConfigError

        db.set_setting("custom_model", "Qwen4-35B-A3B-GGUF")
        read_only = GaiaConfigError("config.json is read-only.")
        with (
            patch("gaia.config.GaiaConfig.save_keys", side_effect=read_only),
            patch("gaia.config.GaiaConfig.edit_doc", side_effect=read_only),
        ):
            resp = client.put(
                "/api/settings", json={"custom_model": "opencode.big-model"}
            )

        assert resp.status_code == 500
        assert "read-only" in resp.json()["detail"]
        assert db.get_setting("custom_model") == "Qwen4-35B-A3B-GGUF"

    def test_a_cloud_model_is_refused_while_local_only_is_on(
        self, client, db, monkeypatch, tmp_path
    ):
        from gaia.config import GaiaConfig
        from gaia.llm import local_only

        monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
        local_only.set_policy("local_ai_only")
        GaiaConfig.save_keys({"last_model": "Qwen4-35B-A3B-GGUF"})

        resp = client.put(
            "/api/settings", json={"custom_model": "fireworks.glm-5p3-flash"}
        )

        assert resp.status_code == 409
        assert "Local only is on" in resp.json()["detail"]
        assert GaiaConfig.load().last_model == "Qwen4-35B-A3B-GGUF"
        assert db.get_setting("custom_model") is None

    def test_a_cloud_model_only_the_server_lists_is_refused_under_local_only(
        self, client, db, monkeypatch, tmp_path
    ):
        from gaia.config import GaiaConfig
        from gaia.llm import lemonade_client, local_only
        from gaia.ui.routers import providers

        monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
        local_only.set_policy("local_ai_only")
        GaiaConfig.save_keys({"last_model": "Qwen4-35B-A3B-GGUF"})
        asked = []

        def model_list(method, path, payload=None):
            asked.append((method, path))
            listed = {"id": "othercloud.big-model", "recipe": "cloud"}
            return 200, {"data": [listed]}

        monkeypatch.setattr(providers, "_lemonade", model_list)
        try:
            resp = client.put(
                "/api/settings", json={"custom_model": "othercloud.big-model"}
            )
        finally:
            lemonade_client.record_cloud_models({"data": []})

        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert (
            "Can't switch to big-model · Othercloud: Local only is on, so it was blocked: it is a cloud model."
            in detail
        )
        assert "Settings > Safety and privacy" in detail and "gaia config" not in detail
        assert asked == [("GET", "models?show_all=true")]
        assert GaiaConfig.load().last_model == "Qwen4-35B-A3B-GGUF"
        assert db.get_setting("custom_model") is None

    def test_a_listed_cloud_model_retyped_in_another_case_is_refused_under_local_only(
        self, client, db, monkeypatch, tmp_path
    ):
        from gaia.llm import lemonade_client, local_only
        from gaia.ui.routers import providers

        monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
        local_only.set_policy("local_ai_only")
        listed = {"id": "othercloud.big-model", "recipe": "cloud"}
        monkeypatch.setattr(
            providers, "_lemonade", lambda *a, **k: (200, {"data": [listed]})
        )
        try:
            resp = client.put(
                "/api/settings", json={"custom_model": "user.OtherCloud.Big-Model"}
            )
        finally:
            lemonade_client.record_cloud_models({"data": []})

        assert resp.status_code == 409
        assert "Local only is on" in resp.json()["detail"]
        assert db.get_setting("custom_model") is None

    def test_a_local_model_is_saved_under_local_only_without_asking_the_server(
        self, client, db, monkeypatch, tmp_path
    ):
        from gaia.llm import local_only
        from gaia.ui.routers import providers

        monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
        local_only.set_policy("local_ai_only")
        monkeypatch.setattr(
            providers, "_lemonade", lambda *a, **k: pytest.fail("asked the server")
        )

        resp = client.put("/api/settings", json={"custom_model": "Qwen3-4B-GGUF"})

        assert resp.status_code == 200
        assert db.get_setting("custom_model") == "Qwen3-4B-GGUF"

    def test_saving_a_custom_model_clears_a_failed_restore_notice(
        self, client, monkeypatch
    ):
        from gaia.ui.routers import providers

        monkeypatch.setattr(
            providers,
            "_restore_result",
            {"status": "failed", "message": "Couldn't restore your last model."},
        )

        resp = client.put("/api/settings", json={"custom_model": "opencode.big-model"})

        assert resp.status_code == 200
        assert providers._restore_result == {"status": "none", "message": None}


class TestDeveloperModeSetting:
    """GET/PUT /api/settings carry the Developer mode switch and why it is not running."""

    @pytest.fixture(autouse=True)
    def _private_config(self, monkeypatch, tmp_path):
        monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
        monkeypatch.delenv("GAIA_DEVELOPER_MODE", raising=False)
        # The test client is not this PC's loopback; one test below puts it back.
        monkeypatch.setattr(
            "gaia.ui.routers.system.security.require_local_pc", lambda _request: None
        )

    @pytest.fixture
    def stopped(self, monkeypatch):
        """Agent ids the settings route asked the daemon to stop."""
        from gaia.ui.sidecar import daemon_client

        calls = []
        monkeypatch.setattr(daemon_client, "stop_sidecar", calls.append)
        return calls

    def test_off_and_unlocked_from_a_clean_home(self, client):
        data = client.get("/api/settings").json()
        assert data["developer_mode"] is False
        assert data["developer_mode_locked"] is False
        assert data["developer_mode_recommended_model"] == (
            "fireworks.deepseek-v4p1-flash-1214"
        )

    def test_turning_it_on_saves_it_and_restarts_the_idle_agent(self, client, stopped):
        from gaia.config import GaiaConfig

        put = client.put("/api/settings", json={"developer_mode": True}).json()
        assert put["developer_mode"] is True
        assert GaiaConfig.load().developer_mode is True
        assert stopped == ["gaia"]
        assert client.get("/api/settings").json()["developer_mode"] is True

    def test_saving_the_same_value_leaves_the_agent_running(self, client, stopped):
        client.put("/api/settings", json={"developer_mode": False})
        assert stopped == []

    def test_a_chat_that_is_answering_is_not_cut_off(
        self, client, stopped, monkeypatch
    ):
        from gaia.config import GaiaConfig
        from gaia.ui.run_manager import run_manager

        monkeypatch.setattr(run_manager, "active_sessions", lambda: ["busy"])
        client.put("/api/settings", json={"developer_mode": True})
        assert GaiaConfig.load().developer_mode is True
        assert stopped == []

    def test_the_coder_starts_as_gaia(self, client):
        assert client.get("/api/settings").json()["developer_coder"] == "gaia"

    def test_choosing_claude_code_saves_it_when_the_cli_is_installed(
        self, client, monkeypatch
    ):
        from gaia.config import GaiaConfig

        monkeypatch.setattr(
            "gaia.engineering.coder.shutil.which", lambda _name: "/bin/claude"
        )
        put = client.put("/api/settings", json={"developer_coder": "claude-code"})
        assert put.json()["developer_coder"] == "claude-code"
        assert put.json()["developer_coder_claude_code_installed"] is True
        assert GaiaConfig.load().developer_coder == "claude-code"

    def test_choosing_claude_code_without_the_cli_is_refused(self, client, monkeypatch):
        from gaia.config import GaiaConfig

        monkeypatch.setattr("gaia.engineering.coder.shutil.which", lambda _name: None)
        put = client.put("/api/settings", json={"developer_coder": "claude-code"})
        assert put.status_code == 409
        assert "claude.com/claude-code" in put.json()["detail"]
        assert GaiaConfig.load().developer_coder == "gaia"

    def test_gaia_fixes_on_the_recommended_model_until_one_is_chosen(self, client):
        data = client.get("/api/settings").json()
        assert data["developer_coder_model"] == "fireworks.deepseek-v4p1-flash-1214"
        assert data["developer_coder_models"] == ["fireworks.deepseek-v4p1-flash-1214"]

    def test_a_coder_model_without_an_eval_result_is_refused(self, client):
        from gaia.config import GaiaConfig

        put = client.put(
            "/api/settings", json={"developer_coder_model": "Gemma-4-E4B-it-GGUF"}
        )
        assert put.status_code == 422
        assert "fireworks.deepseek-v4p1-flash-1214" in put.json()["detail"]
        assert GaiaConfig.load().developer_coder_model is None

    def test_a_proven_coder_model_is_saved(self, client):
        from gaia.config import GaiaConfig

        client.put(
            "/api/settings",
            json={"developer_coder_model": "fireworks.deepseek-v4p1-flash-1214"},
        )
        assert GaiaConfig.load().developer_coder_model == (
            "fireworks.deepseek-v4p1-flash-1214"
        )

    def test_the_feature_tier_follows_the_model_until_one_is_forced(self, client):
        data = client.get("/api/settings").json()
        assert (data["feature_tier"], data["feature_tier_locked"]) == ("", False)

    def test_forcing_a_tier_saves_it_and_restarts_the_idle_agent(self, client, stopped):
        from gaia.agents.base.model_features import FULL, features_for_model
        from gaia.config import GaiaConfig

        assert features_for_model("Gemma-4-E4B-it-GGUF") is not FULL
        client.put("/api/settings", json={"developer_mode": True})
        stopped.clear()
        put = client.put("/api/settings", json={"feature_tier": "full"}).json()
        assert put["feature_tier"] == "full"
        assert GaiaConfig.load().feature_tier == "full"
        assert stopped == ["gaia"]
        assert features_for_model("Gemma-4-E4B-it-GGUF") is FULL

    def test_an_empty_tier_follows_the_model_again(self, client, stopped):
        from gaia.agents.base.model_features import FULL, features_for_model
        from gaia.config import GaiaConfig

        client.put("/api/settings", json={"developer_mode": True})
        client.put("/api/settings", json={"feature_tier": "full"})
        put = client.put("/api/settings", json={"feature_tier": ""}).json()
        assert put["feature_tier"] == ""
        assert GaiaConfig.load().feature_tier is None
        assert features_for_model("Gemma-4-E4B-it-GGUF") is not FULL

    def test_the_environment_decides_and_locks_the_tier(self, client, monkeypatch):
        monkeypatch.setenv("GAIA_FEATURE_TIER", "compact")
        data = client.get("/api/settings").json()
        assert (data["feature_tier"], data["feature_tier_locked"]) == ("compact", True)

    def test_a_tool_set_cannot_be_forced_with_developer_mode_off(self, client, stopped):
        from gaia.config import GaiaConfig

        put = client.put("/api/settings", json={"feature_tier": "full"})
        assert put.status_code == 409
        assert "Turn on Developer mode first" in put.json()["detail"]
        assert GaiaConfig.load().feature_tier is None

    def test_a_saved_tool_set_stops_applying_when_developer_mode_goes_off(
        self, client, stopped
    ):
        from gaia.agents.base.model_features import FULL, features_for_model

        client.put("/api/settings", json={"developer_mode": True})
        client.put("/api/settings", json={"feature_tier": "full"})
        assert features_for_model("Gemma-4-E4B-it-GGUF") is FULL
        client.put("/api/settings", json={"developer_mode": False})
        assert features_for_model("Gemma-4-E4B-it-GGUF") is not FULL

    def test_a_hand_edited_value_gaia_cannot_use_still_opens_settings(
        self, client, tmp_path
    ):
        import json as _json

        (tmp_path / "config.json").write_text(
            _json.dumps({"developer_coder": "cursor", "feature_tier": "huge"})
        )
        data = client.get("/api/settings")
        assert data.status_code == 200
        body = data.json()
        assert body["developer_coder"] == "gaia" and body["feature_tier"] == ""
        assert "cursor" in body["developer_settings_error"]
        assert "huge" in body["developer_settings_error"]

    def test_a_tier_gaia_does_not_have_is_refused(self, client):
        assert (
            client.put("/api/settings", json={"feature_tier": "huge"}).status_code
            == 422
        )

    def test_an_unknown_coder_is_refused(self, client):
        put = client.put("/api/settings", json={"developer_coder": "cursor"})
        assert put.status_code == 422

    def test_it_says_the_chat_model_is_what_stops_it(self, client, stopped):
        from gaia.config import GaiaConfig

        GaiaConfig.save_key("default_model", "Gemma-4-E4B-it-GGUF")
        data = client.put("/api/settings", json={"developer_mode": True}).json()
        assert data["developer_mode_blocked_by"] == "model"
        assert data["developer_mode_chat_model"] == "Gemma-4-E4B-it-GGUF"

    def test_it_runs_on_deepseek_from_fireworks(self, client, stopped):
        from gaia.config import GaiaConfig

        GaiaConfig.save_key("default_model", "fireworks.deepseek-v4p1-flash-1214")
        data = client.put("/api/settings", json={"developer_mode": True}).json()
        assert data["developer_mode_blocked_by"] == ""

    def test_the_native_agent_supports_the_developer_model(self, client, stopped):
        from gaia.config import GaiaConfig

        GaiaConfig.save_keys(
            {
                "default_model": "fireworks.deepseek-v4p1-flash-1214",
                "flagship_agent": "gaiacpp",
                "developer_mode": True,
            }
        )
        data = client.get("/api/settings").json()
        assert data["developer_mode_blocked_by"] == ""

    def test_the_environment_locks_the_switch(self, client, stopped, monkeypatch):
        monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
        data = client.get("/api/settings").json()
        assert data["developer_mode"] is True
        assert data["developer_mode_locked"] is True

    def test_another_device_cannot_turn_it_on(self, client, stopped, monkeypatch):
        from gaia.ui import security

        def refuse(_request):
            raise security.HTTPException(status_code=403, detail="this PC only")

        monkeypatch.setattr(security, "require_local_pc", refuse)
        assert (
            client.put("/api/settings", json={"developer_mode": True}).status_code
            == 403
        )
        assert stopped == []


class TestDynamicToolsSetting:
    """/api/settings round-trip + env lock for dynamic tool loading."""

    @pytest.fixture(autouse=True)
    def _private_config(self, monkeypatch, tmp_path):
        """The setting lives in config.json; one test's PUT must not reach the next."""
        monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")

    def test_cold_state_defaults_to_on(self, client, monkeypatch):
        """No config file + no env var ⇒ on, unlocked."""
        monkeypatch.delenv("GAIA_DYNAMIC_TOOLS", raising=False)
        data = client.get("/api/settings").json()
        assert data["dynamic_tools"] is True
        assert data["dynamic_tools_locked"] is False

    def test_put_true_round_trips(self, client, monkeypatch):
        """PUT {dynamic_tools: true} persists and a fresh GET reflects it."""
        monkeypatch.delenv("GAIA_DYNAMIC_TOOLS", raising=False)
        put = client.put("/api/settings", json={"dynamic_tools": True}).json()
        assert put["dynamic_tools"] is True
        assert put["dynamic_tools_locked"] is False
        get = client.get("/api/settings").json()
        assert get["dynamic_tools"] is True

    def test_put_false_round_trips(self, client, monkeypatch):
        monkeypatch.delenv("GAIA_DYNAMIC_TOOLS", raising=False)
        client.put("/api/settings", json={"dynamic_tools": True})
        client.put("/api/settings", json={"dynamic_tools": False})
        assert client.get("/api/settings").json()["dynamic_tools"] is False

    def test_omitting_field_leaves_persisted_value_unchanged(self, client, monkeypatch):
        """A PUT that omits dynamic_tools must not clobber the persisted value
        (model_fields_set guard, mirroring agent_mode)."""
        monkeypatch.delenv("GAIA_DYNAMIC_TOOLS", raising=False)
        client.put("/api/settings", json={"dynamic_tools": True})
        client.put("/api/settings", json={"custom_model": ""})  # unrelated field
        assert client.get("/api/settings").json()["dynamic_tools"] is True

    def test_env_var_wins_and_locks_regardless_of_persisted(self, client, monkeypatch):
        """GAIA_DYNAMIC_TOOLS set ⇒ GET returns the env value + locked=True,
        even when the persisted setting says otherwise."""
        client.put("/api/settings", json={"dynamic_tools": False})
        monkeypatch.setenv("GAIA_DYNAMIC_TOOLS", "1")
        data = client.get("/api/settings").json()
        assert data["dynamic_tools"] is True
        assert data["dynamic_tools_locked"] is True

    def test_put_persists_intent_even_while_locked(self, client, monkeypatch):
        """While locked, PUT returns the env-won effective value but still
        persists the user's intent for when the env var is later unset."""
        monkeypatch.setenv("GAIA_DYNAMIC_TOOLS", "1")
        put = client.put("/api/settings", json={"dynamic_tools": False}).json()
        # Effective value is env-won (locked); intent is persisted underneath.
        assert put["dynamic_tools"] is True
        assert put["dynamic_tools_locked"] is True
        monkeypatch.delenv("GAIA_DYNAMIC_TOOLS", raising=False)
        # Env gone → the persisted False intent now wins, unlocked.
        unlocked = client.get("/api/settings").json()
        assert unlocked["dynamic_tools"] is False
        assert unlocked["dynamic_tools_locked"] is False


class TestLearningSetting:
    """The native agent and the UI read the same saved preference."""

    @pytest.fixture(autouse=True)
    def _isolated(self, monkeypatch, tmp_path):
        monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
        monkeypatch.delenv("GAIA_LEARNING", raising=False)

    def test_enabled_and_reversible(self, client):
        from gaia.config import GaiaConfig

        data = client.get("/api/settings").json()
        assert data["learning_enabled"] is True
        assert data["learning_locked"] is False
        for enabled in (False, True):
            response = client.put("/api/settings", json={"learning_enabled": enabled})
            assert response.json()["learning_enabled"] is enabled
            assert GaiaConfig.load().learning_enabled is enabled
            client.put("/api/settings", json={"custom_model": ""})
            assert client.get("/api/settings").json()["learning_enabled"] is enabled

    @pytest.mark.parametrize(
        "value,on", [("0", False), ("yes", True), ("invalid", False)]
    )
    def test_operator_override(self, client, monkeypatch, value, on):
        monkeypatch.setenv("GAIA_LEARNING", value)
        data = client.put("/api/settings", json={"learning_enabled": not on}).json()
        assert data["learning_enabled"] is on
        assert data["learning_locked"] is True
        monkeypatch.delenv("GAIA_LEARNING")
        assert client.get("/api/settings").json()["learning_enabled"] is not on


class TestChatSummarySetting:
    """/api/settings round-trip and env lock for chat summaries."""

    @pytest.fixture(autouse=True)
    def _private_config(self, monkeypatch, tmp_path):
        monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
        monkeypatch.delenv("GAIA_HISTORY_COMPACTION", raising=False)

    def test_on_by_default_and_turned_off_by_a_put(self, client):
        data = client.get("/api/settings").json()
        assert data["history_compaction"] is True
        assert data["history_compaction_locked"] is False
        put = client.put("/api/settings", json={"history_compaction": False}).json()
        assert put["history_compaction"] is False
        from gaia.agents.base.history_compaction import compaction_enabled

        assert compaction_enabled() is False, "the agent reads the same file"
        client.put("/api/settings", json={"custom_model": ""})
        assert client.get("/api/settings").json()["history_compaction"] is False

    def test_env_var_wins_and_locks_but_the_choice_is_still_saved(
        self, client, monkeypatch
    ):
        monkeypatch.setenv("GAIA_HISTORY_COMPACTION", "on")
        put = client.put("/api/settings", json={"history_compaction": False}).json()
        assert put["history_compaction"] is True
        assert put["history_compaction_locked"] is True
        monkeypatch.delenv("GAIA_HISTORY_COMPACTION")
        assert client.get("/api/settings").json()["history_compaction"] is False

    def test_a_malformed_env_var_is_an_error_not_a_guess(self, client, monkeypatch):
        monkeypatch.setenv("GAIA_HISTORY_COMPACTION", "maybe")
        response = client.get("/api/settings")
        assert response.status_code == 500
        assert "GAIA_HISTORY_COMPACTION" in response.json()["detail"]


class TestNetworkPolicySetting:
    """The Agent UI writes the same Local only policy and cleanup as the CLI."""

    @pytest.fixture(autouse=True)
    def picks(self, monkeypatch):
        """Record the model Local only picks; the real pick needs a model server."""
        picked = []

        def select_model(body, db):
            picked.append(body.model)
            db.set_setting("custom_model", body.model)

        monkeypatch.setattr("gaia.ui.routers.providers.select_model", select_model)
        return picked

    def test_get_reports_the_default_policy(self, client, monkeypatch, tmp_path):
        monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
        assert client.get("/api/settings").json()["network_policy"] == "cloud_allowed"

    def test_unrecognized_stricter_policy_is_reported_as_local_only(
        self, client, monkeypatch, tmp_path
    ):
        policy = tmp_path / "policy.json"
        policy.write_text('{"network_policy":"offline"}', encoding="utf-8")
        monkeypatch.setenv("GAIA_POLICY_FILE", str(policy))
        response = client.get("/api/settings")
        assert response.status_code == 200
        assert response.json()["network_policy"] == "local_ai_only"

    def test_local_only_picks_local_over_a_cloud_choice_but_keeps_a_local_one(
        self, client, db, monkeypatch, tmp_path, picks
    ):
        monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
        monkeypatch.setattr("gaia.llm.cloud_keys.users_lemonade_url", lambda: None)
        monkeypatch.setattr("gaia.llm.cloud_keys.drop_runtime_keys", lambda: [])
        monkeypatch.setattr(
            "gaia.ui.routers.system.security.require_local_pc", lambda _request: None
        )
        db.set_setting("custom_model", "fireworks.glm-5p3-flash")

        turned_on = client.put(
            "/api/settings", json={"network_policy": "local_ai_only"}
        )

        assert turned_on.status_code == 200
        assert turned_on.json()["network_policy"] == "local_ai_only"
        assert turned_on.json()["policy_notices"] == []
        assert picks and db.get_setting("custom_model") == picks[0]
        assert not picks[0].startswith("fireworks.")
        db.set_setting("custom_model", "Qwen4-35B-A3B-GGUF")
        assert (
            client.put(
                "/api/settings", json={"network_policy": "local_ai_only"}
            ).status_code
            == 200
        )
        assert db.get_setting("custom_model") == "Qwen4-35B-A3B-GGUF"

    def test_local_only_clears_a_discovered_cloud_custom_model(
        self, client, db, monkeypatch, tmp_path
    ):
        """A cloud model known only from the catalog is cleared like any other."""
        monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
        monkeypatch.setattr("gaia.llm.cloud_keys.users_lemonade_url", lambda: None)
        monkeypatch.setattr("gaia.llm.cloud_keys.drop_runtime_keys", lambda: [])
        monkeypatch.setattr(
            "gaia.ui.routers.system.security.require_local_pc", lambda _request: None
        )
        _seed_cloud_catalog(monkeypatch, "opencode.big-model")
        db.set_setting("custom_model", "opencode.big-model")

        response = client.put("/api/settings", json={"network_policy": "local_ai_only"})

        assert response.status_code == 200
        assert db.get_setting("custom_model") != "opencode.big-model"

    def test_local_only_says_so_when_the_local_model_cant_be_picked(
        self, client, db, monkeypatch, tmp_path
    ):
        """Local only still turns on; the user is told chats stay put, not left guessing."""
        from fastapi import HTTPException

        monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
        monkeypatch.setattr("gaia.llm.cloud_keys.users_lemonade_url", lambda: None)
        monkeypatch.setattr("gaia.llm.cloud_keys.drop_runtime_keys", lambda: [])
        monkeypatch.setattr(
            "gaia.ui.routers.system.security.require_local_pc", lambda _request: None
        )

        def refuse(body, db):
            raise HTTPException(status_code=409, detail="Gemma 4 E4B isn't downloaded.")

        monkeypatch.setattr("gaia.ui.routers.providers.select_model", refuse)
        db.set_setting("custom_model", "fireworks.glm-5p3-flash")

        response = client.put("/api/settings", json={"network_policy": "local_ai_only"})

        assert response.status_code == 200
        assert response.json()["network_policy"] == "local_ai_only"
        [notice] = response.json()["policy_notices"]
        assert notice["code"] == "saved_models_not_checked"
        assert "Gemma 4 E4B isn't downloaded." in notice["reason"]
        assert notice["cause"] is None
        assert db.get_setting("custom_model") is None

    def test_local_only_names_a_silent_model_server_as_the_cause(
        self, client, db, monkeypatch, tmp_path
    ):
        """The app words a known cause itself; the raw error stays for its details."""
        from fastapi import HTTPException

        monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
        monkeypatch.setattr(
            "gaia.llm.cloud_keys.users_lemonade_url", lambda: "http://127.0.0.1:59999"
        )
        monkeypatch.setattr(
            "gaia.ui.routers.system.security.require_local_pc", lambda _request: None
        )
        raw = (
            "The local model server is not reachable at http://127.0.0.1:59999/api/v1."
        )

        def unreachable(body, db):
            raise HTTPException(status_code=503, detail=raw)

        monkeypatch.setattr("gaia.ui.routers.providers.select_model", unreachable)
        db.set_setting("custom_model", "fireworks.glm-5p3-flash")

        response = client.put("/api/settings", json={"network_policy": "local_ai_only"})

        assert response.status_code == 200
        notices = response.json()["policy_notices"]
        assert [n["code"] for n in notices] == [
            "users_server_keeps_keys",
            "saved_models_not_checked",
        ]
        assert notices[1]["cause"] == "model_server_down"
        assert raw in notices[1]["reason"]

    def test_policy_cleanup_warnings_are_returned(self, client, monkeypatch, tmp_path):
        monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
        from gaia.llm.cloud_keys import CloudKeyError

        monkeypatch.setattr("gaia.llm.cloud_keys.users_lemonade_url", lambda: None)
        monkeypatch.setattr(
            "gaia.ui.routers.system.security.require_local_pc", lambda _request: None
        )
        monkeypatch.setattr(
            "gaia.llm.cloud_keys.drop_runtime_keys",
            lambda: (_ for _ in ()).throw(CloudKeyError("server refused")),
        )
        response = client.put("/api/settings", json={"network_policy": "local_ai_only"})
        assert response.status_code == 200
        assert "server refused" in response.json()["policy_warnings"][0]
        assert response.json()["policy_notices"] == [
            {
                "code": "runtime_keys_not_dropped",
                "severity": "warning",
                "url": None,
                "reason": "server refused",
                "cause": None,
                "models": None,
            }
        ]

    def test_user_server_notice_is_structured_for_translation(
        self, client, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
        monkeypatch.setattr(
            "gaia.llm.cloud_keys.users_lemonade_url", lambda: "http://127.0.0.1:1234"
        )
        monkeypatch.setattr(
            "gaia.ui.routers.system.security.require_local_pc", lambda _request: None
        )
        response = client.put("/api/settings", json={"network_policy": "local_ai_only"})
        assert response.status_code == 200
        assert response.json()["policy_warnings"] == []
        assert response.json()["policy_notices"] == [
            {
                "code": "users_server_keeps_keys",
                "severity": "info",
                "url": "http://127.0.0.1:1234",
                "reason": None,
                "cause": None,
                "models": None,
            }
        ]

    def test_policy_changes_are_local_pc_only(self, client):
        response = client.put(
            "/api/settings",
            json={"network_policy": "cloud_allowed"},
            headers={"X-Forwarded-For": "203.0.113.7"},
        )
        assert response.status_code == 403
        assert "PC running GAIA" in response.json()["detail"]


class TestAgentModeSetting:
    """/api/settings agent_mode honesty (#2005): 'autonomous' is unshipped —
    reject it on write, default to 'goal_driven', normalize legacy values."""

    def test_default_is_goal_driven(self, client):
        assert client.get("/api/settings").json()["agent_mode"] == "goal_driven"

    def test_put_goal_driven_and_manual_round_trip(self, client):
        for mode in ("manual", "goal_driven"):
            put = client.put("/api/settings", json={"agent_mode": mode})
            assert put.status_code == 200
            assert put.json()["agent_mode"] == mode
            assert client.get("/api/settings").json()["agent_mode"] == mode

    def test_put_autonomous_rejected_with_actionable_error(self, client, db):
        resp = client.put("/api/settings", json={"agent_mode": "autonomous"})
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert "not implemented" in detail
        assert "goal_driven" in detail
        assert "2005" in detail
        # Nothing was persisted
        assert db.get_setting("agent_mode") is None

    def test_put_unknown_mode_rejected(self, client):
        resp = client.put("/api/settings", json={"agent_mode": "bogus"})
        assert resp.status_code == 400
        assert "goal_driven" in resp.json()["detail"]


class TestWithdrawnContextSizeSetting:
    """The old ``context_size`` setting was never applied; a saved one still loads."""

    def test_saved_value_is_ignored_on_read(self, client, db):
        db.set_setting("context_size", "131072")
        resp = client.get("/api/settings")
        assert resp.status_code == 200
        assert "context_size" not in resp.json()

    def test_old_client_sending_it_is_not_refused(self, client, db):
        resp = client.put(
            "/api/settings", json={"context_size": 65536, "agent_mode": "manual"}
        )
        assert resp.status_code == 200
        assert "context_size" not in resp.json()
        assert resp.json()["agent_mode"] == "manual"
        assert db.get_setting("context_size") is None


class TestSessionEndpoints:
    """Tests for /api/sessions/* endpoints."""

    def test_list_sessions_empty(self, client):
        resp = client.get("/api/sessions")
        assert resp.status_code == 200
        data = resp.json()
        assert data["sessions"] == []
        assert data["total"] == 0

    def test_create_session_default(self, client):
        resp = client.post("/api/sessions", json={})
        assert resp.status_code == 200
        data = resp.json()
        assert "id" in data
        assert data["title"] == "New Chat"
        assert "model" in data
        assert data["message_count"] == 0
        assert data["document_ids"] == []

    def test_create_session_custom(self, client):
        resp = client.post(
            "/api/sessions",
            json={
                "title": "Test Chat",
                "model": "Qwen3-0.6B-GGUF",
                "system_prompt": "You are a test assistant.",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["title"] == "Test Chat"
        assert data["model"] == "Qwen3-0.6B-GGUF"
        assert data["system_prompt"] == "You are a test assistant."

    def test_create_session_with_document_ids(self, client, db):
        doc = db.add_document("test.pdf", "/test.pdf", "hash1", 100, 5)
        resp = client.post(
            "/api/sessions",
            json={
                "document_ids": [doc["id"]],
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert doc["id"] in data["document_ids"]

    def test_get_session(self, client):
        create_resp = client.post("/api/sessions", json={"title": "Get Me"})
        session_id = create_resp.json()["id"]

        resp = client.get(f"/api/sessions/{session_id}")
        assert resp.status_code == 200
        assert resp.json()["title"] == "Get Me"

    def test_get_session_includes_all_fields(self, client):
        create_resp = client.post("/api/sessions", json={"title": "Full"})
        data = create_resp.json()
        required_fields = [
            "id",
            "title",
            "created_at",
            "updated_at",
            "model",
            "message_count",
            "document_ids",
        ]
        for field in required_fields:
            assert field in data, f"Missing field: {field}"

    def test_get_session_not_found(self, client):
        resp = client.get("/api/sessions/nonexistent-uuid")
        assert resp.status_code == 404

    def test_session_names_the_custom_model_that_answers(self, client):
        sid = client.post("/api/sessions", json={"model": "Stored-GGUF"}).json()["id"]
        client.put("/api/settings", json={"custom_model": "My-Override-GGUF"})

        got = client.get(f"/api/sessions/{sid}").json()
        assert got["model"] == "Stored-GGUF"
        assert got["effective_model"] == "My-Override-GGUF"
        listed = client.get("/api/sessions").json()["sessions"][0]
        assert listed["effective_model"] == "My-Override-GGUF"

    def test_session_names_the_agents_preferred_model(self, client):
        sid = client.post("/api/sessions", json={"model": "Stored-GGUF"}).json()["id"]
        registry = MagicMock()
        registry.resolve_model.return_value = "Preferred-GGUF"
        with patch(
            "gaia.ui.routers.sessions.get_agent_registry", return_value=registry
        ):
            got = client.get(f"/api/sessions/{sid}").json()
        assert got["effective_model"] == "Preferred-GGUF"

    def test_session_list_resolves_models_off_the_event_loop(self, client):
        # The lookup can block 2 s on an unreachable Lemonade; on the loop it
        # would stall every request, mid-stream chat replies included.
        client.post("/api/sessions", json={"model": "Stored-GGUF"})
        on_loop = []

        def resolve_model(_agent_type):
            try:
                asyncio.get_running_loop()
                on_loop.append(True)
            except RuntimeError:
                on_loop.append(False)
            return "Preferred-GGUF"

        registry = MagicMock()
        registry.resolve_model.side_effect = resolve_model
        with patch(
            "gaia.ui.routers.sessions.get_agent_registry", return_value=registry
        ):
            listed = client.get("/api/sessions").json()["sessions"]
        assert listed[0]["effective_model"] == "Preferred-GGUF"
        assert on_loop == [False]

    def test_create_session_default_mail_provider_is_null(self, client):
        # #1596: no pick → null in the API response, so the UI selector shows
        # "no pick" (scan all) instead of a phantom google selection.
        data = client.post("/api/sessions", json={}).json()
        assert data["mail_provider"] is None

    def test_create_session_microsoft_mail_provider(self, client):
        resp = client.post(
            "/api/sessions",
            json={"mail_provider": "microsoft"},
        )
        assert resp.status_code == 200
        sid = resp.json()["id"]
        assert resp.json()["mail_provider"] == "microsoft"
        # Persists across a fresh GET.
        assert client.get(f"/api/sessions/{sid}").json()["mail_provider"] == "microsoft"

    def test_create_session_invalid_mail_provider_rejected(self, client):
        resp = client.post("/api/sessions", json={"mail_provider": "yahoo"})
        assert resp.status_code == 422  # pattern validation fails loudly

    @pytest.fixture
    def gaia_only_registry(self):
        from gaia.agents.registry import AgentRegistration, AgentRegistry

        registry = AgentRegistry()
        registry._register(
            AgentRegistration(
                id="gaia",
                name="GAIA",
                description="flagship",
                source="installed",
                conversation_starters=[],
                factory=MagicMock(),
                agent_dir=None,
                models=[],
            )
        )
        # Only gaia is "installed": the rescan must not pull in the dev env's wheels.
        registry.refresh_installed = lambda: None
        with patch("gaia.ui._chat_helpers._agent_registry", registry):
            yield registry

    def test_create_session_unknown_agent_type_rejected(
        self, client, gaia_only_registry
    ):
        # #3883: a session for a removed agent could never answer a turn.
        resp = client.post("/api/sessions", json={"agent_type": "data"})
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert "'data'" in detail
        assert "Registered agent ids: gaia." in detail
        assert client.get("/api/sessions").json()["total"] == 0

    def test_a_legacy_chat_id_is_accepted_but_not_listed(
        self, client, gaia_only_registry
    ):
        """``chat`` resolves to the flagship (#6099): a client still sending it
        gets a session, but it is not offered as an id of its own."""
        assert (
            client.post("/api/sessions", json={"agent_type": "chat"}).status_code == 200
        )
        detail = client.post("/api/sessions", json={"agent_type": "data"}).json()[
            "detail"
        ]
        assert "chat" not in detail.split("Registered agent ids:")[1]

    def test_create_session_registered_agent_type_accepted(
        self, client, gaia_only_registry
    ):
        resp = client.post("/api/sessions", json={"agent_type": "gaia"})
        assert resp.status_code == 200
        assert resp.json()["agent_type"] == "gaia"

    def test_update_session_unknown_agent_type_rejected(
        self, client, gaia_only_registry
    ):
        sid = client.post("/api/sessions", json={"agent_type": "gaia"}).json()["id"]
        resp = client.put(f"/api/sessions/{sid}", json={"agent_type": "data"})
        assert resp.status_code == 422
        assert client.get(f"/api/sessions/{sid}").json()["agent_type"] == "gaia"

    def test_rejection_names_why_an_installed_agent_failed_to_load(
        self, client, gaia_only_registry
    ):
        """An agent that is installed but broke on import must not be told to
        install itself; the recorded reason is what the user can act on."""
        gaia_only_registry._record_load_error(
            "my-bot", "ImportError: No module named 'pandas'"
        )
        resp = client.post("/api/sessions", json={"agent_type": "my-bot"})
        assert resp.status_code == 422
        assert "It failed to load: ImportError: No module named 'pandas'." in (
            resp.json()["detail"]
        )

    def test_the_listed_ids_include_every_accepted_one(
        self, client, gaia_only_registry
    ):
        """Every id the endpoint accepts is one it lists, and nothing more."""
        assert (
            client.post("/api/sessions", json={"agent_type": "gaia"}).status_code == 200
        )
        detail = client.post("/api/sessions", json={"agent_type": "data"}).json()[
            "detail"
        ]
        assert "Registered agent ids: gaia." in detail

    def test_update_session_mail_provider(self, client):
        sid = client.post("/api/sessions", json={}).json()["id"]
        resp = client.put(f"/api/sessions/{sid}", json={"mail_provider": "microsoft"})
        assert resp.status_code == 200
        assert resp.json()["mail_provider"] == "microsoft"

    def test_update_session_title(self, client):
        create_resp = client.post("/api/sessions", json={"title": "Original"})
        session_id = create_resp.json()["id"]

        resp = client.put(f"/api/sessions/{session_id}", json={"title": "Updated"})
        assert resp.status_code == 200
        assert resp.json()["title"] == "Updated"

    def test_create_rejects_title_over_cap(self, client):
        """#5257: a title above the cap is a 422, not a stored 100K-char row."""
        from gaia.ui.models import MAX_SESSION_TITLE_CHARS

        resp = client.post(
            "/api/sessions", json={"title": "x" * (MAX_SESSION_TITLE_CHARS + 1)}
        )
        assert resp.status_code == 422
        assert resp.json()["detail"][0]["loc"] == ["body", "title"]

    def test_create_accepts_title_at_cap(self, client):
        from gaia.ui.models import MAX_SESSION_TITLE_CHARS

        title = "x" * MAX_SESSION_TITLE_CHARS
        resp = client.post("/api/sessions", json={"title": title})
        assert resp.status_code == 200
        assert resp.json()["title"] == title

    def test_rename_rejects_title_over_cap(self, client):
        """#5257: the stress test renamed a chat to 100,000 characters."""
        sid = client.post("/api/sessions", json={"title": "Original"}).json()["id"]
        resp = client.put(f"/api/sessions/{sid}", json={"title": "x" * 100_000})
        assert resp.status_code == 422
        assert resp.json()["detail"][0]["loc"] == ["body", "title"]
        assert client.get(f"/api/sessions/{sid}").json()["title"] == "Original"

    def test_create_with_explicit_title_pins_it(self, client):
        """#2165: a title passed by an API caller is explicit → pinned."""
        resp = client.post("/api/sessions", json={"title": "My Research Project"})
        assert resp.json()["title_is_custom"] is True

    def test_create_with_placeholder_title_not_pinned(self, client):
        """The webui creates sessions titled 'New Task' — still auto-titlable."""
        resp = client.post("/api/sessions", json={"title": "New Task"})
        assert resp.json()["title_is_custom"] is False

    def test_rename_pins_title(self, client):
        """#2165: a PUT rename is explicit → pinned."""
        sid = client.post("/api/sessions", json={}).json()["id"]
        resp = client.put(f"/api/sessions/{sid}", json={"title": "Pinned Name"})
        assert resp.status_code == 200
        assert resp.json()["title_is_custom"] is True

    def test_put_can_opt_out_of_pinning(self, client):
        """The webui's client-side auto-title sends title_is_custom=false so
        the server-side LLM titler can still improve it later."""
        sid = client.post("/api/sessions", json={}).json()["id"]
        resp = client.put(
            f"/api/sessions/{sid}",
            json={"title": "what is the capital of fr...", "title_is_custom": False},
        )
        assert resp.status_code == 200
        assert resp.json()["title_is_custom"] is False

    def test_update_session_system_prompt(self, client):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        resp = client.put(
            f"/api/sessions/{session_id}", json={"system_prompt": "Be concise."}
        )
        assert resp.status_code == 200
        assert resp.json()["system_prompt"] == "Be concise."

    def test_update_session_not_found(self, client):
        resp = client.put("/api/sessions/nonexistent", json={"title": "Nope"})
        assert resp.status_code == 404

    def test_delete_session(self, client):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        resp = client.delete(f"/api/sessions/{session_id}")
        assert resp.status_code == 200
        assert resp.json()["deleted"] is True

        # Verify it's gone
        get_resp = client.get(f"/api/sessions/{session_id}")
        assert get_resp.status_code == 404

    def test_delete_session_not_found(self, client):
        resp = client.delete("/api/sessions/nonexistent")
        assert resp.status_code == 404

    def test_list_sessions_with_pagination(self, client):
        # Create 5 sessions
        for i in range(5):
            client.post("/api/sessions", json={"title": f"Session {i}"})

        resp = client.get("/api/sessions?limit=2&offset=0")
        data = resp.json()
        assert len(data["sessions"]) == 2
        assert data["total"] == 5

    def test_list_sessions_ordered_by_recency(self, client):
        client.post("/api/sessions", json={"title": "First"})
        client.post("/api/sessions", json={"title": "Second"})
        client.post("/api/sessions", json={"title": "Third"})

        resp = client.get("/api/sessions")
        data = resp.json()
        assert data["sessions"][0]["title"] == "Third"


class TestMessageEndpoints:
    """Tests for /api/sessions/{id}/messages endpoints."""

    def test_get_messages_empty(self, client):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        resp = client.get(f"/api/sessions/{session_id}/messages")
        assert resp.status_code == 200
        data = resp.json()
        assert data["messages"] == []
        assert data["total"] == 0

    def test_get_messages_session_not_found(self, client):
        resp = client.get("/api/sessions/nonexistent/messages")
        assert resp.status_code == 404

    def test_get_messages_after_chat(self, client, db):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        # Add messages directly via db (simulating chat)
        db.add_message(session_id, "user", "Hello!")
        db.add_message(session_id, "assistant", "Hi there!")

        resp = client.get(f"/api/sessions/{session_id}/messages")
        data = resp.json()
        assert data["total"] == 2
        assert len(data["messages"]) == 2
        assert data["messages"][0]["role"] == "user"
        assert data["messages"][1]["role"] == "assistant"

    def test_get_messages_with_pagination(self, client, db):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        for i in range(5):
            db.add_message(session_id, "user", f"Message {i}")

        resp = client.get(f"/api/sessions/{session_id}/messages?limit=2&offset=1")
        data = resp.json()
        assert len(data["messages"]) == 2
        assert data["total"] == 5

    def test_get_messages_includes_rag_sources(self, client, db):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        sources = [
            {
                "document_id": "doc1",
                "filename": "test.pdf",
                "chunk": "some text",
                "score": 0.9,
            }
        ]
        db.add_message(session_id, "assistant", "Answer", rag_sources=sources)

        resp = client.get(f"/api/sessions/{session_id}/messages")
        data = resp.json()
        msg = data["messages"][0]
        assert msg["rag_sources"] is not None
        assert msg["rag_sources"][0]["document_id"] == "doc1"

    def test_message_response_has_all_fields(self, client, db):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]
        db.add_message(session_id, "user", "Hello")

        resp = client.get(f"/api/sessions/{session_id}/messages")
        msg = resp.json()["messages"][0]
        for field in ["id", "session_id", "role", "content", "created_at"]:
            assert field in msg, f"Missing field: {field}"


class TestExportEndpoint:
    """Tests for /api/sessions/{id}/export endpoint."""

    def test_export_markdown(self, client, db):
        create_resp = client.post("/api/sessions", json={"title": "Export Me"})
        session_id = create_resp.json()["id"]

        db.add_message(session_id, "user", "Hello")
        db.add_message(session_id, "assistant", "Hi!")

        resp = client.get(f"/api/sessions/{session_id}/export?format=markdown")
        assert resp.status_code == 200
        data = resp.json()
        assert data["format"] == "markdown"
        assert "# Export Me" in data["content"]
        assert "**User:**" in data["content"]
        assert "**Assistant:**" in data["content"]

    def test_export_markdown_includes_metadata(self, client, db):
        create_resp = client.post("/api/sessions", json={"title": "Meta Test"})
        session_id = create_resp.json()["id"]

        resp = client.get(f"/api/sessions/{session_id}/export?format=markdown")
        content = resp.json()["content"]
        assert "*Created:" in content
        assert "*Model (current setting):" in content

    def test_export_names_the_model_that_answers(self, client, db):
        sid = client.post("/api/sessions", json={"model": "Stored-GGUF"}).json()["id"]
        client.put("/api/settings", json={"custom_model": "My-Override-GGUF"})
        db.add_message(sid, "user", "Hi")
        db.add_message(sid, "assistant", "Hello")
        db.add_message(
            sid, "assistant", "Retried", inference_stats={"model": "Retry-GGUF"}
        )

        md = client.get(f"/api/sessions/{sid}/export?format=markdown").json()
        # "Hello" has no recorded model, so the header can only name the setting.
        assert "*Model (current setting): My-Override-GGUF*" in md["content"]
        assert "Stored-GGUF" not in md["content"]
        assert "**Assistant:**\n\nHello" in md["content"]
        assert "**Assistant (Retry-GGUF):**\n\nRetried" in md["content"]

        js = client.get(f"/api/sessions/{sid}/export?format=json").json()
        assert js["session"]["model"] == "Stored-GGUF"
        assert js["session"]["effective_model"] == "My-Override-GGUF"

    def test_export_names_each_answers_own_model_after_a_switch(self, client, db):
        sid = client.post("/api/sessions", json={"model": "Old-GGUF"}).json()["id"]
        db.add_message(sid, "user", "Q1")
        db.add_message(sid, "assistant", "A1", inference_stats={"model": "Old-GGUF"})
        db.add_message(sid, "user", "Q2")
        db.add_message(sid, "assistant", "A2", inference_stats={"model": "New-GGUF"})
        client.put("/api/settings", json={"custom_model": "Later-GGUF"})

        content = client.get(f"/api/sessions/{sid}/export").json()["content"]
        assert "*Models: Old-GGUF, New-GGUF*" in content
        assert "Later-GGUF" not in content
        assert "**Assistant (Old-GGUF):**\n\nA1" in content
        assert "**Assistant (New-GGUF):**\n\nA2" in content

    def test_export_keeps_distinct_cloud_namespaces(self, client, db):
        sid = client.post("/api/sessions", json={}).json()["id"]
        for name in ("alpha/Maverick", "beta/Maverick", "alpha/Maverick"):
            db.add_message(sid, "user", "Question")
            db.add_message(
                sid, "assistant", "Answer", inference_stats={"model": f"amd.{name}"}
            )

        content = client.get(f"/api/sessions/{sid}/export").json()["content"]
        assert "*Models: alpha/Maverick, beta/Maverick*" in content
        assert content.count("**Assistant (alpha/Maverick):**") == 2
        assert content.count("**Assistant (beta/Maverick):**") == 1

    def test_export_single_recorded_model_is_singular(self, client, db):
        sid = client.post("/api/sessions", json={}).json()["id"]
        db.add_message(sid, "user", "Q")
        db.add_message(sid, "assistant", "A", inference_stats={"model": "Only-GGUF"})

        content = client.get(f"/api/sessions/{sid}/export").json()["content"]
        assert "*Model: Only-GGUF*" in content

    def test_export_reads_like_a_document_not_a_database_dump(self, client, db):
        sid = client.post(
            "/api/sessions", json={"model": "fireworks.deepseek-v4p1-flash-1214"}
        ).json()["id"]
        db.add_message(
            sid,
            "user",
            "What color is it?\n\n"
            "[notes.txt](/api/files/uploads/a23f365ad6b1_notes.txt)\n"
            "![red square.png](/api/files/uploads/5f7e41b718f3_red_square.png)",
        )
        db.add_message(
            sid,
            "assistant",
            "Red.",
            inference_stats={"model": "fireworks.deepseek-v4p1-flash-1214"},
        )

        content = client.get(f"/api/sessions/{sid}/export").json()["content"]

        assert "+00:00" not in content
        assert re.search(
            r"\*Created: [A-Z][a-z]+ \d{1,2}, \d{4}, \d{1,2}:\d{2} [AP]M\*", content
        )
        assert "*Model: deepseek-v4p1-flash-1214*" in content
        assert "**Assistant (deepseek-v4p1-flash-1214):**" in content
        assert "fireworks." not in content
        assert "/api/files/uploads" not in content
        assert "a23f365ad6b1" not in content
        assert "Attached: notes.txt" in content
        assert "Attached: red square.png" in content

    def test_export_json(self, client, db):
        create_resp = client.post("/api/sessions", json={"title": "JSON Export"})
        session_id = create_resp.json()["id"]

        db.add_message(session_id, "user", "Hello")

        resp = client.get(f"/api/sessions/{session_id}/export?format=json")
        assert resp.status_code == 200
        data = resp.json()
        assert data["format"] == "json"
        assert "session" in data
        assert "messages" in data

    def test_export_json_contains_messages(self, client, db):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]
        db.add_message(session_id, "user", "Test export")

        resp = client.get(f"/api/sessions/{session_id}/export?format=json")
        data = resp.json()
        assert len(data["messages"]) == 1
        assert data["messages"][0]["content"] == "Test export"

    def test_export_unsupported_format(self, client):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        resp = client.get(f"/api/sessions/{session_id}/export?format=xml")
        assert resp.status_code == 400

    def test_export_session_not_found(self, client):
        resp = client.get("/api/sessions/nonexistent/export")
        assert resp.status_code == 404


class TestChatSendEndpoint:
    """Tests for /api/chat/send endpoint."""

    def test_send_message_session_not_found(self, client):
        resp = client.post(
            "/api/chat/send",
            json={
                "session_id": "nonexistent",
                "message": "Hello",
                "stream": False,
            },
        )
        assert resp.status_code == 404

    @patch("gaia.ui.server._get_chat_response")
    def test_send_message_non_streaming(self, mock_chat, client):
        mock_chat.return_value = "This is a response."

        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        resp = client.post(
            "/api/chat/send",
            json={
                "session_id": session_id,
                "message": "Hello",
                "stream": False,
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "content" in data
        assert data["content"] == "This is a response."
        assert "message_id" in data

    @patch("gaia.ui.agent_loop.agent_loop.yield_to_user")
    @patch("gaia.ui.routers.chat.turn_takes_the_line", return_value=True)
    @patch("gaia.ui.server._get_chat_response")
    def test_local_chat_request_preempts_a_goal_tick(
        self, mock_chat, mock_takes_line, mock_yield, client
    ):
        mock_chat.return_value = "This is a response."
        session_id = client.post("/api/sessions", json={}).json()["id"]

        response = client.post(
            "/api/chat/send",
            json={"session_id": session_id, "message": "Hello", "stream": False},
        )

        assert response.status_code == 200
        mock_takes_line.assert_called_once()
        mock_yield.assert_called_once_with()

    @patch("gaia.ui.agent_loop.agent_loop.yield_to_user")
    @patch("gaia.ui.routers.chat.turn_takes_the_line", return_value=False)
    @patch("gaia.ui.server._get_chat_response")
    def test_cloud_chat_request_does_not_preempt_a_goal_tick(
        self, mock_chat, mock_takes_line, mock_yield, client
    ):
        mock_chat.return_value = "This is a response."
        session_id = client.post("/api/sessions", json={}).json()["id"]

        response = client.post(
            "/api/chat/send",
            json={"session_id": session_id, "message": "Hello", "stream": False},
        )

        assert response.status_code == 200
        mock_takes_line.assert_called_once()
        mock_yield.assert_not_called()

    @patch("gaia.ui.server._get_chat_response")
    def test_non_streaming_saves_both_messages(self, mock_chat, client, db):
        mock_chat.return_value = "Bot reply"

        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        client.post(
            "/api/chat/send",
            json={
                "session_id": session_id,
                "message": "User says hi",
                "stream": False,
            },
        )

        messages = db.get_messages(session_id)
        roles = [m["role"] for m in messages]
        assert "user" in roles
        assert "assistant" in roles

    def test_send_message_saves_user_message(self, client, db):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        # Send with stream=True but we don't consume the stream
        # The user message should still be saved
        with patch("gaia.ui.server._stream_chat_response") as mock_stream:

            async def fake_stream(*args, **kwargs):
                yield 'data: {"type": "done", "content": "test"}\n\n'

            mock_stream.return_value = fake_stream()

            client.post(
                "/api/chat/send",
                json={
                    "session_id": session_id,
                    "message": "Hello from test",
                    "stream": True,
                },
            )

        # User message should be in the database
        messages = db.get_messages(session_id)
        user_messages = [m for m in messages if m["role"] == "user"]
        assert len(user_messages) >= 1
        assert user_messages[0]["content"] == "Hello from test"

    def test_streaming_response_is_event_stream(self, client):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        with patch("gaia.ui.server._stream_chat_response") as mock_stream:

            async def fake_stream(*args, **kwargs):
                yield 'data: {"type": "chunk", "content": "Hi"}\n\n'
                yield 'data: {"type": "done", "content": "Hi"}\n\n'

            mock_stream.return_value = fake_stream()

            resp = client.post(
                "/api/chat/send",
                json={
                    "session_id": session_id,
                    "message": "Test",
                    "stream": True,
                },
            )
            assert resp.status_code == 200
            assert "text/event-stream" in resp.headers.get("content-type", "")


class TestDocumentEndpoints:
    """Tests for /api/documents/* endpoints."""

    def test_list_documents_empty(self, client):
        resp = client.get("/api/documents")
        assert resp.status_code == 200
        data = resp.json()
        assert data["documents"] == []
        assert data["total"] == 0
        assert data["total_size_bytes"] == 0
        assert data["total_chunks"] == 0

    def test_list_documents_with_data(self, client, db):
        db.add_document(
            "test.pdf", "/test.pdf", "hash1", file_size=5000, chunk_count=10
        )
        db.add_document(
            "test2.pdf", "/test2.pdf", "hash2", file_size=3000, chunk_count=7
        )

        resp = client.get("/api/documents")
        data = resp.json()
        assert data["total"] == 2
        assert data["total_size_bytes"] == 8000
        assert data["total_chunks"] == 17

    def test_list_documents_response_fields(self, client, db):
        db.add_document("test.pdf", "/test.pdf", "hash1", file_size=1000, chunk_count=5)
        resp = client.get("/api/documents")
        doc = resp.json()["documents"][0]
        for field in [
            "id",
            "filename",
            "filepath",
            "file_size",
            "chunk_count",
            "indexed_at",
            "sessions_using",
        ]:
            assert field in doc, f"Missing field: {field}"

    @patch("gaia.ui.server._index_document")
    def test_upload_by_path_file_not_found(self, mock_index, client):
        # safe_open_document checks home-directory confinement before existence,
        # so a path outside home returns 403, not 404.
        resp = client.post(
            "/api/documents/upload-path", json={"filepath": "/nonexistent/file.pdf"}
        )
        assert resp.status_code in (403, 404)

    @patch("gaia.ui.server._index_document")
    def test_upload_by_path_success(self, mock_index, client, mock_home):
        mock_index.return_value = 15

        # Under the (fake) home so the path passes the home-confinement check.
        doc = mock_home / "upload.txt"
        doc.write_bytes(b"test content for hashing")

        resp = client.post("/api/documents/upload-path", json={"filepath": str(doc)})
        assert resp.status_code == 200
        data = resp.json()
        assert data["filename"] == doc.name
        assert data["chunk_count"] == 15
        assert data["file_size"] > 0

    @patch("gaia.ui.server._index_document")
    def test_upload_by_path_directory_returns_400(self, mock_index, client, mock_home):
        # Under the (fake) home so the path passes the home-confinement check.
        folder = mock_home / "a-folder"
        folder.mkdir()
        resp = client.post("/api/documents/upload-path", json={"filepath": str(folder)})
        assert resp.status_code == 400

    def test_delete_document(self, client, db):
        doc = db.add_document("delete.pdf", "/del.pdf", "del_hash")

        resp = client.delete(f"/api/documents/{doc['id']}")
        assert resp.status_code == 200
        assert resp.json()["deleted"] is True

    def test_delete_document_not_found(self, client):
        resp = client.delete("/api/documents/nonexistent")
        assert resp.status_code == 404


class TestSessionDocumentEndpoints:
    """Tests for /api/sessions/{id}/documents/* endpoints."""

    def test_attach_document(self, client, db):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        doc = db.add_document("attach.pdf", "/attach.pdf", "attach_hash")

        resp = client.post(
            f"/api/sessions/{session_id}/documents", json={"document_id": doc["id"]}
        )
        assert resp.status_code == 200
        assert resp.json()["attached"] is True

    def test_attach_document_appears_in_session(self, client, db):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        doc = db.add_document("visible.pdf", "/visible.pdf", "vis_hash")
        client.post(
            f"/api/sessions/{session_id}/documents", json={"document_id": doc["id"]}
        )

        # Get session and verify doc is attached
        resp = client.get(f"/api/sessions/{session_id}")
        data = resp.json()
        assert doc["id"] in data["document_ids"]

    def test_attach_document_session_not_found(self, client):
        resp = client.post(
            "/api/sessions/nonexistent/documents", json={"document_id": "doc123"}
        )
        assert resp.status_code == 404

    def test_attach_document_doc_not_found(self, client):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        resp = client.post(
            f"/api/sessions/{session_id}/documents", json={"document_id": "nonexistent"}
        )
        assert resp.status_code == 404

    def test_attach_document_removed_mid_request_is_not_reported_attached(
        self, client, db, monkeypatch
    ):
        session_id = client.post("/api/sessions", json={}).json()["id"]
        # The document passes the existence check, then is gone when the row is written.
        monkeypatch.setattr(db, "get_document", lambda doc_id: {"id": doc_id})

        resp = client.post(
            f"/api/sessions/{session_id}/documents", json={"document_id": "gone"}
        )

        assert resp.status_code == 409
        assert "try again" in resp.json()["detail"]
        assert client.get(f"/api/sessions/{session_id}").json()["document_ids"] == []

    def test_detach_document(self, client, db):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        doc = db.add_document("detach.pdf", "/detach.pdf", "detach_hash")
        db.attach_document(session_id, doc["id"])

        resp = client.delete(f"/api/sessions/{session_id}/documents/{doc['id']}")
        assert resp.status_code == 200
        assert resp.json()["detached"] is True

    def test_detach_not_attached_document(self, client, db):
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        # Detach something never attached — should still return 200
        resp = client.delete(f"/api/sessions/{session_id}/documents/nonexistent-doc")
        assert resp.status_code == 200
        assert resp.json()["detached"] is True

    def test_detach_document_evicts_agent_cache(self, client, db):
        """detach_document must evict the cached ChatAgent so the next turn
        rebuilds without the removed document (regression guard)."""
        create_resp = client.post("/api/sessions", json={})
        session_id = create_resp.json()["id"]

        doc = db.add_document("evict.pdf", "/evict.pdf", "evict_hash")
        db.attach_document(session_id, doc["id"])

        with patch("gaia.ui.routers.sessions.evict_session_agent") as mock_evict:
            resp = client.delete(f"/api/sessions/{session_id}/documents/{doc['id']}")

        assert resp.status_code == 200
        mock_evict.assert_called_once_with(session_id)


class TestCORSConfiguration:
    """Tests for CORS middleware configuration."""

    def test_cors_headers_present(self, client):
        resp = client.options(
            "/api/health",
            headers={
                "Origin": "http://localhost:4200",
                "Access-Control-Request-Method": "GET",
            },
        )
        # CORS should be configured for local development
        assert resp.status_code in (200, 405)


class TestServerMetadata:
    """Tests for server configuration and metadata."""

    def test_app_title(self, app):
        assert app.title == "GAIA Agent UI API"

    def test_app_version(self, app):
        assert app.version == "0.1.0"

    def test_app_has_db_state(self, app):
        assert hasattr(app.state, "db")
        assert app.state.db is not None

    def test_app_description(self, app):
        assert "privacy" in app.description.lower() or "chat" in app.description.lower()

    def test_default_port_is_4200(self):
        from gaia.ui.server import DEFAULT_PORT

        assert DEFAULT_PORT == 4200


class TestHelperFunctions:
    """Tests for server helper functions."""

    def test_compute_file_hash(self):
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as f:
            f.write(b"hello world")
            tmp_path = f.name

        try:
            from pathlib import Path

            result = _compute_file_hash(Path(tmp_path))
            expected = hashlib.sha256(b"hello world").hexdigest()
            assert result == expected
        finally:
            os.unlink(tmp_path)

    def test_compute_file_hash_empty_file(self):
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as f:
            tmp_path = f.name

        try:
            from pathlib import Path

            result = _compute_file_hash(Path(tmp_path))
            expected = hashlib.sha256(b"").hexdigest()
            assert result == expected
        finally:
            os.unlink(tmp_path)


class TestDocumentAllowlist:
    """The extension allowlist the document endpoints enforce."""

    def test_allows_documents_and_code(self):
        # Only list extensions that have real extractors in
        # src/gaia/rag/sdk.py::_extract_text_from_file.
        for ext in [
            ".pdf",
            ".pptx",
            ".docx",
            ".txt",
            ".md",
            ".csv",
            ".json",
            ".xlsx",
            ".yaml",
            ".py",
            ".js",
            ".ts",
            ".java",
            ".c",
            ".cpp",
        ]:
            assert ext in ALLOWED_EXTENSIONS

    def test_rejects_binaries_and_legacy_office(self):
        """GAIA has no parser for legacy binary .doc/.ppt/.xls, so indexing
        them would produce garbage."""
        for ext in [".exe", ".dll", ".so", ".bin", ".dat", ".doc", ".ppt", ".xls"]:
            assert ext not in ALLOWED_EXTENSIONS

    @patch("gaia.ui.server._index_document")
    def test_upload_rejects_unsafe_extension(self, mock_index, client, mock_home):
        """Integration test: upload endpoint rejects unsafe file types."""
        # Under the (fake) home so the path passes the home-confinement check.
        exe = mock_home / "tool.exe"
        exe.write_bytes(b"fake executable")

        resp = client.post("/api/documents/upload-path", json={"filepath": str(exe)})
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert any(
            phrase in detail
            for phrase in (
                "Unsupported file type",
                "cannot be indexed",
                "File type not allowed",
            )
        )


class TestSanitizeStaticPath:
    """Tests for _sanitize_static_path security sanitization."""

    def test_valid_path_within_base(self):
        from pathlib import Path

        base = Path(tempfile.mkdtemp())
        try:
            # Create a test file
            test_file = base / "test.html"
            test_file.write_text("hello")

            result = _sanitize_static_path(base, "test.html")
            assert result is not None
            assert result == test_file.resolve()
        finally:
            import shutil

            shutil.rmtree(base)

    def test_rejects_traversal_with_dotdot(self):
        from pathlib import Path

        base = Path(tempfile.mkdtemp())
        try:
            result = _sanitize_static_path(base, "../../../etc/passwd")
            assert result is None
        finally:
            import shutil

            shutil.rmtree(base)

    def test_rejects_null_bytes(self):
        from pathlib import Path

        base = Path(tempfile.mkdtemp())
        try:
            result = _sanitize_static_path(base, "file\x00.html")
            assert result is None
        finally:
            import shutil

            shutil.rmtree(base)

    def test_returns_none_for_empty_path(self):
        from pathlib import Path

        result = _sanitize_static_path(Path("/tmp"), "")
        assert result is None

    def test_rejects_absolute_path_escape(self):
        from pathlib import Path

        base = Path(tempfile.mkdtemp())
        try:
            # Even if resolved, must be within base
            result = _sanitize_static_path(base, "/etc/passwd")
            # On Windows this resolves differently, but the relative_to check
            # should still reject paths outside base
            if result is not None:
                assert str(result).startswith(str(base.resolve()))
        finally:
            import shutil

            shutil.rmtree(base)


class TestSpaShellServing:
    """Issue #846 — wheel ships dist/, server must serve it."""

    def test_server_serves_spa_when_dist_present(self, tmp_path):
        """When webui_dist is provided and contains index.html, GET / returns it."""
        dist = tmp_path / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text(
            '<!doctype html><html><body><div id="root"></div>'
            '<script src="/assets/main-abc.js"></script></body></html>'
        )
        (dist / "assets" / "main-abc.js").write_text("// stub")

        app = create_app(db_path=":memory:", webui_dist=str(dist))
        client = TestClient(app)
        r = client.get("/")
        assert r.status_code == 200
        assert 'id="root"' in r.text
        # No-cache header is applied so browsers always pick up new builds
        assert "no-cache" in r.headers.get("cache-control", "").lower()

    def test_server_serves_hashed_asset_when_dist_present(self, tmp_path):
        """Hashed assets under /assets/ are served as static files."""
        dist = tmp_path / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text('<div id="root"></div>')
        (dist / "assets" / "main-abc.js").write_text("const x = 1;")

        app = create_app(db_path=":memory:", webui_dist=str(dist))
        client = TestClient(app)
        r = client.get("/assets/main-abc.js")
        assert r.status_code == 200
        assert "const x = 1" in r.text

    def test_server_falls_back_when_dist_missing(self, tmp_path):
        """When dist/ is absent, server returns the friendly HTML fallback."""
        app = create_app(
            db_path=":memory:",
            webui_dist=str(tmp_path / "nonexistent-dist"),
        )
        client = TestClient(app)
        r = client.get("/")
        assert r.status_code == 200
        # The fallback is HTML (not JSON) and explains the situation
        assert "<html" in r.text.lower()
        assert (
            "frontend" in r.text.lower()
            or "agent ui" in r.text.lower()
            or "backend" in r.text.lower()
        )

    def test_unknown_api_path_is_json_404_not_the_spa(self, tmp_path):
        """#5257: a wrong /api path must not get index.html with a 200."""
        dist = tmp_path / "dist"
        dist.mkdir()
        (dist / "index.html").write_text('<div id="root"></div>')
        client = TestClient(create_app(db_path=":memory:", webui_dist=str(dist)))

        for method, path in [
            ("get", "/api/no-such-endpoint"),
            ("get", "/api/sessions/x/no-such-child"),
            ("get", "/api"),
            ("post", "/api/no-such-endpoint"),
            ("delete", "/api/no-such-endpoint"),
        ]:
            r = client.request(method.upper(), path)
            assert r.status_code == 404, (method, path, r.status_code)
            assert r.headers["content-type"].startswith("application/json")
            assert r.json() == {"detail": "Not Found"}

    def test_unknown_api_path_is_404_without_a_build(self, tmp_path):
        """The no-build fallback page must not answer /api paths either."""
        app = create_app(db_path=":memory:", webui_dist=str(tmp_path / "none"))
        r = TestClient(app).get("/api/no-such-endpoint")
        assert r.status_code == 404
        assert r.json() == {"detail": "Not Found"}

    def test_wrong_method_on_real_api_path_is_405(self, client):
        r = client.delete("/api/health")
        assert r.status_code == 405
        assert "GET" in r.headers["allow"]

    def test_app_routes_near_api_prefix_still_get_the_spa(self, tmp_path):
        """Only /api and /api/... are carved out; /apis or /settings are SPA routes."""
        dist = tmp_path / "dist"
        dist.mkdir()
        (dist / "index.html").write_text('<div id="root"></div>')
        client = TestClient(create_app(db_path=":memory:", webui_dist=str(dist)))

        for path in ("/settings", "/apis", "/apiary/x", "/chat/api/x"):
            r = client.get(path)
            assert r.status_code == 200, path
            assert 'id="root"' in r.text

    def test_default_webui_dist_resolves_under_gaia_apps_webui(self):
        """The default dist/ path must resolve under the gaia.apps.webui package.

        Catches refactors that rename the package, move __init__.py, or break
        the path-math at server.py — any of which would silently land an
        installed wheel in fallback mode.
        """
        from pathlib import Path

        import gaia.apps.webui as webui_pkg

        expected = Path(webui_pkg.__file__).resolve().parent / "dist"
        # server.py:362 computes _default_dist via __file__-relative path math.
        # Re-derive it the same way the server does and assert agreement.
        from gaia.ui import server as server_module

        server_dir = Path(server_module.__file__).resolve().parent
        derived = (server_dir.parent / "apps" / "webui" / "dist").resolve()
        assert derived == expected, (
            f"server.py default dist path ({derived}) drifted from "
            f"gaia.apps.webui location ({expected})"
        )

    def test_server_warns_with_diagnostic_when_dist_missing(self, tmp_path, caplog):
        """The 'no dist' log line names the path so users can act on it."""
        missing = tmp_path / "missing-dist"
        with caplog.at_level(logging.WARNING, logger="gaia.ui.server"):
            create_app(db_path=":memory:", webui_dist=str(missing))
        # The warning must contain the path the server tried (so users can
        # diagnose the wheel install) and a hint pointing to gaia.apps.webui.
        joined = " ".join(rec.getMessage() for rec in caplog.records)
        assert "missing-dist" in joined
        assert "gaia.apps.webui" in joined


class TestLemonadeApiKeyInjection:
    """Issue #1139: every Lemonade-bound HTTP call from the UI must carry
    ``Authorization: Bearer <key>`` when ``LEMONADE_API_KEY`` is set.

    These tests exercise the system_status endpoint which is the broadest
    surface area for httpx calls; per-site tests for the remaining call
    sites (_chat_helpers, server.py startup) are covered by the T13 grep
    sweep + the unit tests of ``lemonade_auth_headers`` in
    ``tests/unit/test_lemonade_client_http.py``.
    """

    @patch("httpx.AsyncClient")
    def test_system_status_sends_authorization_header_when_key_set(
        self, mock_httpx_cls, client
    ):
        captured_headers = []

        async def mock_get(url, **kwargs):
            captured_headers.append(kwargs.get("headers"))
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {
                "status": "ok",
                "model_loaded": None,
                "all_models_loaded": [],
            }
            return resp

        mock_client = AsyncMock()
        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        with patch.dict(
            os.environ,
            {"LEMONADE_API_KEY": "abc-1139"},
            clear=False,
        ):
            resp = client.get("/api/system/status")
        assert resp.status_code == 200
        # At least one (and ideally all) httpx GETs to Lemonade must carry
        # the Authorization header.
        auth_present = [
            h
            for h in captured_headers
            if h and h.get("Authorization") == "Bearer abc-1139"
        ]
        assert auth_present, (
            f"No Lemonade GET carried Authorization: Bearer header. "
            f"Captured headers: {captured_headers}"
        )

    @patch("httpx.AsyncClient")
    def test_system_status_omits_authorization_header_when_no_key(
        self, mock_httpx_cls, client, tmp_path
    ):
        captured_headers = []

        async def mock_get(url, **kwargs):
            captured_headers.append(kwargs.get("headers"))
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {
                "status": "ok",
                "model_loaded": None,
                "all_models_loaded": [],
            }
            return resp

        mock_client = AsyncMock()
        mock_client.get = mock_get
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_httpx_cls.return_value = mock_client

        env_no_key = {k: v for k, v in os.environ.items() if k != "LEMONADE_API_KEY"}
        # Empty GAIA_HOME: otherwise a developer running GAIA's own Lemonade
        # supplies that server's key and "no key" never happens.
        env_no_key["GAIA_HOME"] = str(tmp_path)
        with patch.dict(os.environ, env_no_key, clear=True):
            resp = client.get("/api/system/status")
        assert resp.status_code == 200
        # When unset, no captured header should carry an Authorization key.
        for h in captured_headers:
            if h is None:
                continue
            assert (
                "Authorization" not in h
            ), f"Captured Authorization header without LEMONADE_API_KEY set: {h}"
