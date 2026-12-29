# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every front end honours the "use my Lemonade" choice the same way.

The daemon routes, the Agent UI router, ``gaia init`` and ``gaia config set``.
Probes are mocked at :func:`gaia.llm.lemonade_choice.probe` here; its own
request shape is pinned in ``test_lemonade_choice.py``.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest import mock

import pytest
import requests

from gaia.config import GaiaConfig
from gaia.llm import lemonade_choice as choice

USER_URL = "http://localhost:13305/api/v1"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in ("LEMONADE_BASE_URL", "LEMONADE_API_KEY", "GAIA_LEMONADE_EMBEDDED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))


@pytest.fixture
def keyring(monkeypatch):
    store = {}
    from gaia.connectors import store as store_mod

    monkeypatch.setattr(store_mod, "save_secret", store.__setitem__)
    monkeypatch.setattr(store_mod, "peek_secret", store.get)
    monkeypatch.setattr(store_mod, "delete_secret", lambda n: store.pop(n, None))
    return store


def _ok(url=USER_URL, version="11.8.1"):
    return choice.ProbeResult(url, choice.OK, version=version, minimum="10.9.0")


def _save(**fields):
    cfg = GaiaConfig.load()
    for key, value in fields.items():
        setattr(cfg, key, value)
    cfg.save()


# ---------------------------------------------------------------------------
# Daemon routes
# ---------------------------------------------------------------------------


class TestDaemonRoutes:
    def _client(self, owner):
        from fastapi.testclient import TestClient

        from gaia.daemon.app import create_app

        app = create_app(
            token="tok", port=1, pid=1, started_at=time.time(), lemonade_owner=owner
        )
        return TestClient(app)

    def test_target_hands_the_tui_the_saved_key(self, keyring):
        from gaia.daemon.lemonade import EmbeddedLemonadeOwner

        keyring[choice.API_KEY_SECRET_NAME] = "s3cret"
        _save(
            lemonade_mode="external",
            lemonade_base_url=USER_URL,
            lemonade_api_key_stored=True,
        )
        r = self._client(EmbeddedLemonadeOwner(factory=mock.Mock())).get(
            "/daemon/v1/lemonade/target", headers={"Authorization": "Bearer tok"}
        )
        assert r.status_code == 200
        body = r.json()
        assert (body["source"], body["base_url"], body["api_key"]) == (
            "config",
            USER_URL,
            "s3cret",
        )

    def test_target_never_hands_out_a_key_for_an_env_chosen_server(
        self, keyring, monkeypatch
    ):
        from gaia.daemon.lemonade import EmbeddedLemonadeOwner

        keyring[choice.API_KEY_SECRET_NAME] = "s3cret"
        _save(
            lemonade_mode="external",
            lemonade_base_url=USER_URL,
            lemonade_api_key_stored=True,
        )
        monkeypatch.setenv("LEMONADE_BASE_URL", "http://other:13305")
        r = self._client(EmbeddedLemonadeOwner(factory=mock.Mock())).get(
            "/daemon/v1/lemonade/target", headers={"Authorization": "Bearer tok"}
        )
        assert r.json()["api_key"] is None

    def test_target_needs_the_daemon_token(self):
        from gaia.daemon.lemonade import EmbeddedLemonadeOwner

        r = self._client(EmbeddedLemonadeOwner(factory=mock.Mock())).get(
            "/daemon/v1/lemonade/target"
        )
        assert r.status_code == 401

    def test_reconfigure_route_stops_gaias_own(self):
        from gaia.daemon.lemonade import EmbeddedLemonadeOwner

        _save(lemonade_mode="external", lemonade_base_url=USER_URL)
        embedded = mock.Mock()
        embedded.stop.return_value = True
        r = self._client(EmbeddedLemonadeOwner(factory=lambda: embedded)).post(
            "/daemon/v1/lemonade/reconfigure", headers={"Authorization": "Bearer tok"}
        )
        assert r.status_code == 200
        assert r.json()["action"] == "stopped_gaia_lemonade"
        embedded.stop.assert_called_once()


# ---------------------------------------------------------------------------
# Agent UI router
# ---------------------------------------------------------------------------


class TestAgentUiRouter:
    @pytest.fixture
    def client(self, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from gaia.ui.routers import lemonade as router_mod

        app = FastAPI()
        app.include_router(router_mod.router)
        self.applied = mock.Mock(return_value={"action": "stopped_gaia_lemonade"})
        self.dropped = mock.Mock()
        monkeypatch.setattr(choice, "apply_to_daemon", self.applied)
        monkeypatch.setattr(router_mod, "_drop_cached_agents", self.dropped)
        client = TestClient(app)
        # tests/conftest.py adds the header to every TestClient; opt in per call.
        client.headers.pop("x-gaia-ui", None)
        return client

    H = {"X-Gaia-UI": "1"}

    def test_target_offers_a_switch_until_someone_chooses(self, client):
        body = client.get("/api/lemonade/target", headers=self.H).json()
        assert body["mode"] == "gaia" and body["offer"] is True
        assert "leaves your server's settings" in body["what_gaia_does"]
        _save(lemonade_mode="gaia")
        assert (
            client.get("/api/lemonade/target", headers=self.H).json()["offer"] is False
        )

    def test_detect_says_which_ports_it_could_not_check(self, client, monkeypatch):
        url = "http://localhost:13305/api/v1"
        monkeypatch.setattr(
            choice, "detect_lemonade", lambda: choice.Detection(None, (url,))
        )
        r = client.get("/api/lemonade/detect", headers={"X-Gaia-UI": "1"})
        assert r.json() == {"found": None, "unchecked": [url]}

    def test_reads_need_the_ui_header(self, client):
        assert client.get("/api/lemonade/target").status_code == 403
        assert client.get("/api/lemonade/detect").status_code == 403

    def test_use_mine_saves_switches_the_daemon_and_drops_agents(
        self, client, keyring, monkeypatch
    ):
        probe = mock.Mock(return_value=_ok())
        monkeypatch.setattr(choice, "probe", probe)
        r = client.post(
            "/api/lemonade/target",
            json={
                "mode": "external",
                "base_url": "http://localhost:13305",
                "api_key": "k",
            },
            headers=self.H,
        )
        assert r.status_code == 200, r.text
        assert r.json()["mode"] == "external" and r.json()["base_url"] == USER_URL
        assert "api_key" not in r.json()
        probe.assert_called_once_with(USER_URL, "k")
        self.applied.assert_called_once()
        self.dropped.assert_called_once()

    def test_needs_key_comes_back_as_a_status_the_ui_can_act_on(
        self, client, monkeypatch
    ):
        monkeypatch.setattr(
            choice,
            "probe",
            mock.Mock(return_value=choice.ProbeResult(USER_URL, choice.NEEDS_KEY)),
        )
        r = client.post(
            "/api/lemonade/target",
            json={"mode": "external", "base_url": USER_URL},
            headers=self.H,
        )
        assert r.status_code == 422
        assert r.json()["detail"]["status"] == "needs_key"
        assert GaiaConfig.load().lemonade_mode is None
        self.applied.assert_not_called()

    def test_a_dead_address_is_refused_in_plain_words(self, client, monkeypatch):
        import urllib3

        conn = urllib3.exceptions.NewConnectionError(None, "Failed to establish")
        conn.__cause__ = ConnectionRefusedError(10061, "actively refused")
        refused = requests.exceptions.ConnectionError(
            urllib3.exceptions.MaxRetryError(None, "/api/v1/health", conn)
        )
        monkeypatch.setattr(requests, "get", mock.Mock(side_effect=refused))
        r = client.post(
            "/api/lemonade/target",
            json={"mode": "external", "base_url": "http://127.0.0.1:9"},
            headers=self.H,
        )
        assert r.status_code == 422
        message = r.json()["detail"]["message"]
        assert message == (
            "No Lemonade Server is answering at http://127.0.0.1:9/api/v1: "
            "nothing is listening on that port. Start it, or check the address "
            "and port."
        )
        assert "gaia config set" not in message
        self.applied.assert_not_called()

    def test_malformed_url_is_rejected(self, client):
        r = client.post(
            "/api/lemonade/target",
            json={"mode": "external", "base_url": "file:///etc/passwd"},
            headers=self.H,
        )
        assert r.status_code == 422
        self.applied.assert_not_called()

    def test_not_over_mobile_access(self, client):
        r = client.post(
            "/api/lemonade/target",
            json={"mode": "gaia"},
            headers={**self.H, "X-Forwarded-For": "1.2.3.4"},
        )
        assert r.status_code == 403

    def test_back_to_gaias_own(self, client, monkeypatch):
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded.EmbeddedLemonade.is_installed",
            lambda self: True,
        )
        monkeypatch.setattr("gaia.daemon.client.ensure_lemonade", lambda: {})
        _save(lemonade_mode="external", lemonade_base_url=USER_URL)
        r = client.post("/api/lemonade/target", json={"mode": "gaia"}, headers=self.H)
        assert r.status_code == 200
        assert r.json()["mode"] == "gaia"
        self.applied.assert_called_once()

    def test_a_daemon_that_would_not_switch_is_reported(self, client):
        from gaia.daemon.errors import DaemonError

        self.applied.side_effect = DaemonError("boom")
        r = client.post("/api/lemonade/target", json={"mode": "gaia"}, headers=self.H)
        assert r.status_code == 502
        assert "could not switch" in r.json()["detail"]
        assert GaiaConfig.load().lemonade_mode is None

    ENV_URL = "http://127.0.0.1:59999/api/v1"

    def _installed(self, monkeypatch, installed):
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded.EmbeddedLemonade.is_installed",
            lambda self: installed,
        )

    def test_gaias_own_over_lemonade_base_url_from_settings(self, client, monkeypatch):
        ensured = mock.Mock(return_value={"running": True})
        monkeypatch.setattr("gaia.daemon.client.ensure_lemonade", ensured)
        self._installed(monkeypatch, True)
        monkeypatch.setenv("LEMONADE_BASE_URL", self.ENV_URL)
        assert client.get("/api/lemonade/target", headers=self.H).json()["source"] == (
            "env"
        )
        r = client.post("/api/lemonade/target", json={"mode": "gaia"}, headers=self.H)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["source"] == "gaia" and body["env_url_ignored"] == self.ENV_URL
        assert body["env_override"] is None
        saved = GaiaConfig.load()
        assert saved.lemonade_mode == "gaia"
        assert saved.lemonade_env_url_ignored == self.ENV_URL
        # Leaving a server that wasn't GAIA's is checked end to end.
        ensured.assert_called_once()

    def test_gaias_own_over_lemonade_base_url_before_it_is_installed(
        self, client, monkeypatch
    ):
        monkeypatch.setattr(
            "gaia.daemon.client.ensure_lemonade",
            lambda: pytest.fail("nothing to start yet; setup installs it"),
        )
        self._installed(monkeypatch, False)
        monkeypatch.setenv("LEMONADE_BASE_URL", self.ENV_URL)
        r = client.post("/api/lemonade/target", json={"mode": "gaia"}, headers=self.H)
        assert r.status_code == 200, r.text
        assert r.json()["source"] == "gaia" and r.json()["gaia_installed"] is False

    def test_a_failed_switch_over_lemonade_base_url_changes_nothing(
        self, client, monkeypatch
    ):
        from gaia.daemon.errors import DaemonError

        self._installed(monkeypatch, True)
        self.applied.side_effect = DaemonError("boom")
        monkeypatch.setenv("LEMONADE_BASE_URL", self.ENV_URL)
        r = client.post("/api/lemonade/target", json={"mode": "gaia"}, headers=self.H)
        assert r.status_code == 502
        saved = GaiaConfig.load()
        assert saved.lemonade_mode is None and saved.lemonade_env_url_ignored is None
        assert choice.configured_source() == "env"


# ---------------------------------------------------------------------------
# gaia init
# ---------------------------------------------------------------------------


class TestInit:
    def _cmd(self, **kwargs):
        from gaia.installer.init_command import InitCommand

        cmd = InitCommand(profile="minimal", **kwargs)
        cmd._printed = []
        cmd._print = cmd._printed.append
        cmd._print_error = lambda m: cmd._printed.append(f"ERROR {m}")
        cmd._print_success = lambda m: cmd._printed.append(f"OK {m}")
        return cmd

    @pytest.fixture
    def fresh(self, monkeypatch):
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded.EmbeddedLemonade.is_installed",
            lambda self: False,
        )

    def test_yes_never_adopts_a_found_server_on_its_own(self, fresh, monkeypatch):
        monkeypatch.setattr(choice, "detect_running_lemonade", lambda: _ok())
        cmd = self._cmd(yes=True)
        assert cmd._choose_lemonade() is True
        assert cmd._lemonade_base_url is None
        assert GaiaConfig.load().lemonade_mode is None
        assert any("gaia lemonade connect" in line for line in cmd._printed)

    def test_interactive_yes_saves_external(self, fresh, monkeypatch, keyring):
        monkeypatch.setattr(choice, "detect_running_lemonade", lambda: _ok())
        monkeypatch.setattr(choice, "probe", lambda url, key=None, **k: _ok())
        cmd = self._cmd()
        monkeypatch.setattr(cmd, "_prompt_yes_no", lambda *a, **k: True)
        assert cmd._choose_lemonade() is True
        assert cmd._lemonade_base_url == USER_URL
        assert GaiaConfig.load().lemonade_mode == "external"

    def test_interactive_no_saves_gaia_only_once_it_runs(self, fresh, monkeypatch):
        monkeypatch.setattr(choice, "detect_running_lemonade", lambda: _ok())
        cmd = self._cmd()
        monkeypatch.setattr(cmd, "_prompt_yes_no", lambda *a, **k: False)
        assert cmd._choose_lemonade() is True
        assert GaiaConfig.load().lemonade_mode is None
        assert cmd._lemonade_base_url is None
        assert cmd._gaia_choice_pending is True

    def test_no_offer_once_gaias_own_is_installed(self, monkeypatch):
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded.EmbeddedLemonade.is_installed",
            lambda self: True,
        )
        detect = mock.Mock()
        monkeypatch.setattr(choice, "detect_running_lemonade", detect)
        assert self._cmd()._choose_lemonade() is True
        detect.assert_not_called()

    def test_explicit_url_that_is_too_old_is_refused(self, monkeypatch):
        monkeypatch.setattr(
            choice,
            "probe",
            lambda url, key=None, **k: choice.ProbeResult(
                USER_URL, choice.TOO_OLD, version="10.2.0", minimum="10.9.0"
            ),
        )
        cmd = self._cmd(yes=True, lemonade_url="http://localhost:13305")
        assert cmd._choose_lemonade() is False
        assert any("v10.2.0" in line and "v10.9.0" in line for line in cmd._printed)
        assert GaiaConfig.load().lemonade_mode is None

    def test_explicit_gaia_waits_for_the_server_before_saving(self):
        _save(lemonade_mode="external", lemonade_base_url=USER_URL)
        cmd = self._cmd(yes=True, gaia_lemonade=True)
        assert cmd._choose_lemonade() is True
        assert GaiaConfig.load().lemonade_mode == "external"
        # Setup installs GAIA's own, not the user's server it would check.
        assert cmd._lemonade_base_url is None

    @pytest.mark.parametrize("source", ["blank", "embedded", "ignored"])
    def test_gaia_lemonade_accepts_an_inactive_override(self, monkeypatch, source):
        monkeypatch.setenv("LEMONADE_BASE_URL", USER_URL)
        if source == "blank":
            monkeypatch.setenv("LEMONADE_BASE_URL", "  ")
        elif source == "embedded":
            monkeypatch.setenv("GAIA_LEMONADE_EMBEDDED", "1")
        else:
            _save(lemonade_env_url_ignored="http://localhost:13305")
        cmd = self._cmd(yes=True, gaia_lemonade=True)
        assert cmd._choose_lemonade() is True
        assert cmd._gaia_choice_pending and cmd._lemonade_base_url is None

    def test_gaia_lemonade_refuses_a_new_env_address(self, monkeypatch):
        _save(lemonade_env_url_ignored=USER_URL)
        monkeypatch.setenv("LEMONADE_BASE_URL", "http://localhost:13405/api/v1")
        with pytest.raises(ValueError, match="Unset LEMONADE_BASE_URL"):
            self._cmd(yes=True, gaia_lemonade=True)

    def test_both_flags_conflict(self):
        from gaia.installer.init_command import InitCommand

        with pytest.raises(ValueError, match="Choose one"):
            InitCommand(lemonade_url=USER_URL, gaia_lemonade=True)

    @pytest.mark.parametrize(
        "resident,window,per_request",
        [
            (False, 65536, None),
            (False, 32768, None),
            (True, 32768, None),
            (True, 65536, 32768),
            (True, 65536, 8192),
            (True, 65536, 4096),
        ],
    )
    def test_init_does_not_clobber_the_users_server(
        self, monkeypatch, resident, window, per_request
    ):
        """Only a missing model needs a load, and it must not save options."""
        from gaia.installer.init_command import WindowTooSmall

        _save(lemonade_mode="external", lemonade_base_url=USER_URL)
        monkeypatch.setenv("GAIA_CTX_SIZE", "65536")
        model = "Gemma-4-E4B-it-GGUF"
        cmd = self._cmd(yes=True)
        cmd.profile = "chat"
        client = mock.Mock()
        client.check_model_loaded.return_value = resident
        entry = {"model_name": model, "recipe_options": {"ctx_size": window}}
        if per_request:
            entry["parallel"] = {
                "requests": window // per_request,
                "context_tokens": per_request,
            }
        client.health_check.return_value = {"all_models_loaded": [entry]}
        client.chat_completions.return_value = {
            "choices": [{"message": {"content": "ok"}}]
        }
        ok, error = cmd._test_model_inference(client, model)
        available = per_request or window
        if (not resident and window < 65536) or available < 8192:
            assert not ok and isinstance(error, WindowTooSmall)
            client.chat_completions.assert_not_called()
        else:
            assert ok and error is None
            client.chat_completions.assert_called_once()
            assert cmd._ctx_verified == available
            if available < 65536:
                assert f"{available}-token window" in cmd._ctx_warning
        client.unload_model.assert_not_called()
        if resident:
            client.load_model.assert_not_called()
        else:
            client.load_model.assert_called_once_with(
                model,
                auto_download=False,
                prompt=False,
                ctx_size=65536,
                save_options=False,
            )


# ---------------------------------------------------------------------------
# gaia config set lemonade_*
# ---------------------------------------------------------------------------


class TestConfigSet:
    def _run(self, key, value):
        from gaia.cli import handle_config_command

        handle_config_command(
            SimpleNamespace(config=None, config_action="set", key=key, value=value)
        )

    def test_back_to_gaia_tells_the_daemon(self, monkeypatch, capsys):
        monkeypatch.setattr(
            "gaia.llm.lemonade_embedded.EmbeddedLemonade.is_installed",
            lambda self: True,
        )
        monkeypatch.setattr("gaia.daemon.client.ensure_lemonade", lambda: {})
        _save(lemonade_mode="external", lemonade_base_url=USER_URL)
        applied = mock.Mock(return_value={"action": "starting_gaia_lemonade"})
        monkeypatch.setattr(choice, "apply_to_daemon", applied)
        self._run("lemonade_mode", "gaia")
        assert GaiaConfig.load().lemonade_mode == "gaia"
        applied.assert_called_once()
        assert "Starting GAIA's own" in capsys.readouterr().out

    def test_external_with_a_down_server_changes_nothing(self, monkeypatch):
        _save(lemonade_mode="gaia", lemonade_base_url=USER_URL)
        monkeypatch.setattr(
            choice,
            "probe",
            lambda url, key=None, **k: choice.ProbeResult(USER_URL, choice.UNREACHABLE),
        )
        applied = mock.Mock()
        monkeypatch.setattr(choice, "apply_to_daemon", applied)
        with pytest.raises(SystemExit):
            self._run("lemonade_mode", "external")
        assert GaiaConfig.load().lemonade_mode == "gaia"
        applied.assert_not_called()

    def test_the_key_flag_is_not_settable_by_hand(self):
        with pytest.raises(SystemExit):
            self._run("lemonade_api_key_stored", "true")


class TestInitReviewRegressions:
    def _cmd(self, **kwargs):
        return TestInit._cmd(TestInit(), **kwargs)

    def test_gaias_own_exported_key_is_never_sent_to_the_users_server(
        self, monkeypatch, keyring
    ):
        monkeypatch.setenv("LEMONADE_API_KEY", "gaias-own-key")
        monkeypatch.setenv("GAIA_LEMONADE_EMBEDDED", "1")
        seen = []
        monkeypatch.setattr(
            choice, "probe", lambda url, key=None, **k: seen.append(key) or _ok()
        )
        monkeypatch.setattr(choice, "apply_to_daemon", lambda: None)
        cmd = self._cmd(yes=True, lemonade_url="http://localhost:13305")
        assert cmd._choose_lemonade() is True
        assert seen and all(k is None for k in seen)
        assert choice.API_KEY_SECRET_NAME not in keyring

    def test_an_explicit_choice_tells_the_daemon(self, monkeypatch, keyring):
        applied = mock.Mock(return_value=None)
        monkeypatch.setattr(choice, "apply_to_daemon", applied)
        monkeypatch.setattr(choice, "probe", lambda url, key=None, **k: _ok())
        cmd = self._cmd(yes=True, lemonade_url="http://localhost:13305")
        assert cmd._choose_lemonade() is True
        applied.assert_called_once()

    def test_a_daemon_that_will_not_switch_fails_init(self, monkeypatch, keyring):
        from gaia.daemon.errors import DaemonError

        monkeypatch.setattr(
            choice, "apply_to_daemon", mock.Mock(side_effect=DaemonError("stuck"))
        )
        monkeypatch.setattr(choice, "probe", lambda url, key=None, **k: _ok())
        cmd = self._cmd(yes=True, lemonade_url="http://localhost:13305")
        assert cmd._choose_lemonade() is False
        assert any("did not switch" in line for line in cmd._printed)

    def test_gaia_lemonade_flag_repairs_a_broken_setting(self, monkeypatch):
        _save(lemonade_mode="external")  # no URL: unusable
        cmd = self._cmd(yes=True, gaia_lemonade=True)
        assert cmd._choose_lemonade() is True
        assert cmd._lemonade_base_url is None

    @pytest.mark.parametrize("starts", [True, False])
    def test_gaias_own_is_saved_only_once_it_runs(self, monkeypatch, starts):
        from gaia.llm import lemonade_embedded as emb

        _save(lemonade_mode="external", lemonade_base_url=USER_URL)
        cmd = self._cmd(yes=True, gaia_lemonade=True)
        assert cmd._choose_lemonade() is True
        embedded = mock.Mock()
        embedded.status.return_value = mock.Mock(
            unresponsive_pid=None, running=False, version="1"
        )
        embedded.version = "1"
        embedded.is_installed.return_value = True
        if starts:
            embedded.start.return_value = mock.Mock(version="1", port=1)
        else:
            embedded.start.side_effect = emb.EmbeddedLemonadeError("would not start")
        monkeypatch.setattr(emb, "EmbeddedLemonade", lambda **k: embedded)
        monkeypatch.setattr(cmd, "_hand_server_to_daemon", lambda: None)
        assert cmd._start_embedded_server() is starts
        assert GaiaConfig.load().lemonade_mode == ("gaia" if starts else "external")

    @pytest.mark.parametrize(
        "failure", ["exited immediately", OSError(193, "not a valid Win32 application")]
    )
    def test_a_damaged_install_is_reinstalled_once(self, monkeypatch, failure):
        # Its lemond exists, so it counts as installed, but it won't start.
        from gaia.llm import lemonade_embedded as emb

        cmd = self._cmd(yes=True, gaia_lemonade=True)
        assert cmd._choose_lemonade() is True
        embedded = mock.Mock()
        embedded.status.return_value = mock.Mock(
            unresponsive_pid=None, running=False, version="1"
        )
        embedded.version = "1"
        embedded.is_installed.return_value = True
        error = (
            emb.EmbeddedLemonadeExitedError(failure)
            if isinstance(failure, str)
            else failure
        )
        embedded.start.side_effect = [error, mock.Mock(version="1", port=1)]
        monkeypatch.setattr(emb, "EmbeddedLemonade", lambda **k: embedded)
        monkeypatch.setattr(cmd, "_hand_server_to_daemon", lambda: None)
        assert cmd._start_embedded_server() is True
        embedded.install.assert_called_once_with(force=True)

    def test_a_port_or_timeout_failure_does_not_reinstall(self, monkeypatch):
        from gaia.llm import lemonade_embedded as emb

        cmd = self._cmd(yes=True, gaia_lemonade=True)
        assert cmd._choose_lemonade() is True
        embedded = mock.Mock()
        embedded.status.return_value = mock.Mock(
            unresponsive_pid=None, running=False, version="1"
        )
        embedded.version = "1"
        embedded.is_installed.return_value = True
        embedded.start.side_effect = emb.EmbeddedLemonadeError(
            "Embedded Lemonade could not bind port 13305"
        )
        monkeypatch.setattr(emb, "EmbeddedLemonade", lambda **k: embedded)
        monkeypatch.setattr(cmd, "_hand_server_to_daemon", lambda: None)
        assert cmd._start_embedded_server() is False
        embedded.install.assert_not_called()

    def test_a_failed_repair_still_names_why_it_would_not_start(self, monkeypatch):
        from gaia.llm import lemonade_embedded as emb

        cmd = self._cmd(yes=True, gaia_lemonade=True)
        assert cmd._choose_lemonade() is True
        embedded = mock.Mock()
        embedded.status.return_value = mock.Mock(
            unresponsive_pid=None, running=False, version="1"
        )
        embedded.version = "1"
        embedded.is_installed.return_value = True
        embedded.start.side_effect = emb.EmbeddedLemonadeExitedError("exited: no GPU")
        embedded.install.side_effect = emb.EmbeddedLemonadeError("offline")
        monkeypatch.setattr(emb, "EmbeddedLemonade", lambda **k: embedded)
        monkeypatch.setattr(cmd, "_hand_server_to_daemon", lambda: None)
        assert cmd._start_embedded_server() is False
        said = " ".join(cmd._printed)
        assert "exited: no GPU" in said and "offline" in said

    def test_a_fresh_install_that_will_not_start_is_not_downloaded_again(
        self, monkeypatch
    ):
        from gaia.llm import lemonade_embedded as emb

        cmd = self._cmd(yes=True, gaia_lemonade=True)
        assert cmd._choose_lemonade() is True
        embedded = mock.Mock()
        embedded.status.return_value = mock.Mock(
            unresponsive_pid=None, running=False, version="1"
        )
        embedded.version = "1"
        embedded.is_installed.return_value = False
        embedded.start.side_effect = emb.EmbeddedLemonadeError("port in use")
        monkeypatch.setattr(emb, "EmbeddedLemonade", lambda **k: embedded)
        monkeypatch.setattr(cmd, "_hand_server_to_daemon", lambda: None)
        assert cmd._start_embedded_server() is False
        assert embedded.install.call_count == 1
        assert any("port in use" in line for line in cmd._printed)

    @pytest.mark.parametrize("download_works", [True, False])
    def test_a_new_version_is_downloaded_before_the_old_server_stops(
        self, monkeypatch, download_works
    ):
        from gaia.llm import lemonade_embedded as emb

        _save(lemonade_mode="external", lemonade_base_url=USER_URL)
        cmd = self._cmd(yes=True, gaia_lemonade=True)
        assert cmd._choose_lemonade() is True
        embedded = mock.Mock()
        embedded.status.return_value = mock.Mock(
            unresponsive_pid=None, running=True, version="old"
        )
        embedded.version = "new"
        embedded.is_installed.return_value = False
        embedded.start.return_value = mock.Mock(version="new", port=1)
        if not download_works:
            embedded.install.side_effect = emb.EmbeddedLemonadeError("offline")
        monkeypatch.setattr(emb, "EmbeddedLemonade", lambda **k: embedded)
        monkeypatch.setattr(cmd, "_hand_server_to_daemon", lambda: None)

        assert cmd._start_embedded_server() is download_works

        calls = [c[0] for c in embedded.method_calls]
        if download_works:
            assert calls.index("install") < calls.index("stop")
        else:
            assert "stop" not in calls

    def test_force_models_never_deletes_from_the_users_server(self, monkeypatch):
        _save(lemonade_mode="external", lemonade_base_url=USER_URL)
        cmd = self._cmd(yes=True, force_models=True)
        client = mock.Mock()
        monkeypatch.setattr(
            "gaia.llm.lemonade_client.LemonadeClient", lambda *a, **k: client
        )
        assert cmd._download_models() is False
        client.delete_model.assert_not_called()
        assert any("doesn't delete models" in line for line in cmd._printed)
