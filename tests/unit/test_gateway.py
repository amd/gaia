# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for the AMD LLM gateway manager.

These assert the *shape* of the calls GAIA makes to Lemonade, not merely that
it made them: a stub returning ``{"status": "success"}`` proves nothing about
whether Lemonade would accept the request. The matching contract test lives in
``tests/integration/test_gateway_lemonade.py``.
"""

import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from gaia.llm.gateway import (
    DEFAULT_AUTH_HEADER_NAME,
    DEFAULT_GATEWAY_BASE_URL,
    GATEWAY_ENV_VAR,
    GATEWAY_PROVIDER,
    GatewayError,
    GatewayManager,
    GatewayModel,
    GatewayState,
)
from gaia.llm.lemonade_client import LemonadeClientError
from gaia.llm.surface_hints import TUI_GATEWAY_INSTALL_HINT, surface_wording
from gaia.version import LEMONADE_MIN_VERSION, LEMONADE_VERSION


def _response(status_code=200, body=None):
    """A requests.Response stand-in with a JSON body."""
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = json.dumps(body or {}).encode()
    resp.json.return_value = body or {}
    resp.text = json.dumps(body or {})
    return resp


@pytest.fixture
def manager():
    client = MagicMock()
    client.base_url = "http://localhost:13305/api/v1"
    client.credential_base_url.return_value = client.base_url
    client.health_check.return_value = {"status": "ok", "version": LEMONADE_VERSION}
    return GatewayManager(client=client)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    """Keep every test off the developer's real ~/.gaia/gateway.json."""
    monkeypatch.setenv("GAIA_GATEWAY_FILE", str(tmp_path / "gateway.json"))
    monkeypatch.setattr(
        "gaia.llm.gateway.GATEWAY_STATE_FILE", tmp_path / "gateway.json"
    )
    # A token in the developer's shell would otherwise become GAIA's token.
    monkeypatch.delenv(GATEWAY_ENV_VAR, raising=False)
    monkeypatch.delenv("GAIA_GATEWAY_TOKEN", raising=False)
    return tmp_path / "gateway.json"


# --------------------------------------------------------------------------
# install — the call must be one Lemonade will accept
# --------------------------------------------------------------------------


class TestInstall:
    def test_sends_the_cloud_backend_shape_lemonade_requires(self, manager):
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={"models_discovered": 3})
            manager.install("https://gw.example.com/api/v1")

        _, kwargs = request.call_args
        payload = kwargs["json"]
        # Lemonade routes on backend == "cloud"; without it this registers
        # nothing and silently 400s on the missing model fields.
        assert payload["backend"] == "cloud"
        assert payload["provider"] == GATEWAY_PROVIDER
        assert payload["base_url"] == "https://gw.example.com/api/v1"
        # GAIA's agents speak OpenAI chat completions end to end; the anthropic
        # wire format serves only /v1/messages and would break every agent.
        assert payload["wire_format"] == "openai"

    def test_posts_to_the_install_endpoint(self, manager):
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={})
            manager.install("https://gw.example.com/api/v1")

        args, _ = request.call_args
        assert args[0] == "POST"
        assert args[1] == "http://localhost:13305/api/v1/install"

    def test_trailing_slash_is_normalized(self, manager):
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={})
            manager.install("https://gw.example.com/api/v1/")

        assert request.call_args.kwargs["json"]["base_url"] == (
            "https://gw.example.com/api/v1"
        )

    def test_defaults_to_the_apim_header_the_gateway_checks(self, manager):
        """Verified live: the APIM subscription header alone returns 200, while
        `Authorization: Bearer` alone returns 401 "missing subscription key".

        Lemonade carries exactly one auth header and stores a key without
        validating it, so getting this wrong surfaces only much later as an
        empty model list.
        """
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={})
            manager.install("https://llm-api.amd.com/Unified/v1")

        payload = request.call_args.kwargs["json"]
        assert payload["auth_header_name"] == "Ocp-Apim-Subscription-Key"
        assert payload["auth_header_prefix"] == ""

    def test_an_explicit_auth_header_overrides_the_default(self, manager):
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={})
            manager.install(
                "https://gw.example.com/v1",
                auth_header_name="X-Api-Key",
                auth_header_prefix="Token ",
            )

        payload = request.call_args.kwargs["json"]
        assert payload["auth_header_name"] == "X-Api-Key"
        assert payload["auth_header_prefix"] == "Token "

    def test_empty_auth_header_prefix_is_sent_not_dropped(self, manager):
        """A gateway using `X-Api-Key: <raw>` needs an explicitly empty prefix."""
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={})
            manager.install(
                "https://gw.example.com/api/v1",
                auth_header_name="X-Api-Key",
                auth_header_prefix="",
            )

        payload = request.call_args.kwargs["json"]
        assert payload["auth_header_name"] == "X-Api-Key"
        assert payload["auth_header_prefix"] == ""

    def test_insecure_http_opt_in_is_forwarded(self, manager):
        """Lemonade refuses to hold a token for an http:// endpoint without
        this, so an on-prem gateway without TLS cannot be registered at all."""
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={})
            manager.install("http://gw.internal:8080/v1", allow_insecure_http=True)

        assert request.call_args.kwargs["json"]["allow_insecure_http"] is True

    def test_insecure_flag_is_omitted_for_https(self, manager):
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={})
            manager.install("https://gw.example.com/v1")

        assert "allow_insecure_http" not in request.call_args.kwargs["json"]

    def test_auth_carries_the_insecure_opt_in_for_an_http_provider(self, manager):
        """Caught end to end: install succeeded with the opt-in, then auth
        failed 400 without it, leaving a registered provider that could never
        be given a token."""
        GatewayState(base_url="http://gw.internal:8080/v1").save()
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={})
            manager.set_token("tok")

        assert request.call_args.kwargs["json"]["allow_insecure_http"] is True

    def test_auth_omits_the_insecure_opt_in_for_https(self, manager):
        GatewayState(base_url="https://llm.amd.com/v1").save()
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={})
            manager.set_token("tok")

        assert "allow_insecure_http" not in request.call_args.kwargs["json"]

    def test_remembers_the_base_url(self, manager):
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={})
            manager.install("https://gw.example.com/api/v1")

        assert GatewayState.load().base_url == "https://gw.example.com/api/v1"


# --------------------------------------------------------------------------
# auth — the token must never reach disk, and 409 must be actionable
# --------------------------------------------------------------------------


class TestAuth:
    def test_posts_the_token_to_the_runtime_auth_endpoint(self, manager):
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={"models_discovered": 7})
            manager.set_token("sk-secret-token")

        args, kwargs = request.call_args
        assert args[0] == "POST"
        assert args[1].endswith("/cloud/auth")
        assert kwargs["json"] == {
            "provider": GATEWAY_PROVIDER,
            "api_key": "sk-secret-token",
        }

    def test_token_is_never_written_to_the_state_file(self, manager, isolated_state):
        GatewayState(base_url="https://llm.amd.com/v1").save()
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={})
            manager.set_token("sk-secret-token")

        # The whole design rests on this: GAIA holds no copy of the token.
        assert isolated_state.exists()
        assert "sk-secret-token" not in isolated_state.read_text()

    def test_state_schema_has_no_field_that_could_hold_a_secret(self, isolated_state):
        GatewayState(base_url="https://x", enabled_models=["amd.a"]).save()
        persisted = json.loads(isolated_state.read_text())
        # An exact set, not a subset: a new field has to be added here
        # deliberately, so nobody slips a token-shaped one in unnoticed.
        assert set(persisted) == {
            "base_url",
            "enabled_models",
            "active_model",
            "non_streaming_models",
            "tool_calling_models",
            "no_tool_calling_models",
            "tool_calling_probe_failures",
            "reasoning_models",
            "no_reasoning_models",
            "reasoning_probe_failures",
            "unavailable_models",
        }

    def test_empty_token_is_refused_before_any_request(self, manager):
        with patch("gaia.llm.gateway.requests.request") as request:
            with pytest.raises(GatewayError, match=GATEWAY_ENV_VAR):
                manager.set_token("   ")
        request.assert_not_called()

    def test_409_names_the_env_var_and_the_fix(self, manager):
        conflict = _response(
            status_code=409,
            body={
                "error": {
                    "type": "auth_conflict",
                    "message": "env var is set",
                    "env_var": GATEWAY_ENV_VAR,
                }
            },
        )
        with patch("gaia.llm.gateway.requests.request", return_value=conflict):
            with pytest.raises(GatewayError) as excinfo:
                manager.set_token("sk-other")

        message = str(excinfo.value)
        assert GATEWAY_ENV_VAR in message  # what
        assert "unset" in message.lower()  # what to do
        # Claude models can't use Lemonade's key unless GAIA has it too.
        assert "Claude" in message and "GAIA's environment" in message

    def test_clear_token_deletes_the_provider_key(self, manager):
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={})
            manager.clear_token()

        args, _ = request.call_args
        assert args[0] == "DELETE"
        assert args[1].endswith(f"/cloud/auth/{GATEWAY_PROVIDER}")


# --------------------------------------------------------------------------
# errors must say what failed, what to do, and where to look
# --------------------------------------------------------------------------


class TestErrors:
    def test_unreachable_lemonade_names_the_url_and_the_fix(self, manager):
        import requests as requests_module

        with patch(
            "gaia.llm.gateway.requests.request",
            side_effect=requests_module.exceptions.ConnectionError("refused"),
        ):
            with pytest.raises(GatewayError) as excinfo:
                manager.status()

        message = str(excinfo.value)
        assert "http://localhost:13305/api/v1" in message
        # Names a start method resolved for THIS machine, never the legacy CLI
        # that no longer exists on a modern install.
        assert "lemonade-server serve" not in message
        assert "Lemonade" in message

    @pytest.mark.parametrize(
        "body, shown",
        [
            ({"error": "Unauthorized: invalid API key"}, "invalid API key"),
            ({"error": {"message": "bad provider", "type": "x"}}, "bad provider"),
            ("plain text", "plain text"),
            ([], ""),
        ],
    )
    def test_any_error_body_becomes_a_gateway_error(self, manager, body, shown):
        """Lemonade's 401 (a restarted server holds a new key) says
        {"error": "<text>"}, not an object; reading it once crashed every cloud
        turn's key replay with AttributeError."""
        with patch(
            "gaia.llm.gateway.requests.request",
            return_value=_response(status_code=401, body=body),
        ):
            with pytest.raises(GatewayError, match="HTTP 401") as excinfo:
                manager.status()
        assert shown in str(excinfo.value)

    def test_404_on_a_cloud_route_points_at_the_version_requirement(self, manager):
        with patch(
            "gaia.llm.gateway.requests.request",
            return_value=_response(status_code=404, body={}),
        ):
            with pytest.raises(GatewayError, match="oldest version GAIA supports"):
                manager.clear_token()

    def test_404_for_an_uninstalled_cloud_provider_points_at_gateway_install(
        self, manager
    ):
        """A fresh Lemonade has the cloud API but no provider registered yet, and
        says so in the body. Calling that server too old sends the user to
        `gaia daemon restart`, which cannot register anything."""
        body = {
            "error": {
                "message": "Cloud provider 'amd' is not installed. Call POST "
                "/v1/install with backend=cloud, provider, and base_url first.",
                "type": "invalid_request",
            }
        }
        with patch(
            "gaia.llm.gateway.requests.request",
            return_value=_response(status_code=404, body=body),
        ):
            with pytest.raises(GatewayError) as excinfo:
                manager.clear_token()
        message = str(excinfo.value)
        assert TUI_GATEWAY_INSTALL_HINT in message
        assert "older than" not in message
        assert "daemon restart" not in message
        # The Agent UI relays this text, so the command appears only after the
        # CLI surface swap, never in the raw message.
        assert "gaia gateway install" not in message
        assert "`gaia gateway install`" in surface_wording(message, "cli")

    def test_404_for_a_missing_cloud_endpoint_keeps_the_version_requirement(
        self, manager
    ):
        body = {
            "error": {
                "message": "The requested endpoint does not exist",
                "type": "not_found",
            }
        }
        with patch(
            "gaia.llm.gateway.requests.request",
            return_value=_response(status_code=404, body=body),
        ):
            with pytest.raises(GatewayError, match="oldest version GAIA supports"):
                manager.clear_token()

    def test_404_with_an_unexpected_cloud_body_keeps_lemonades_detail(self, manager):
        body = {
            "error": {
                "message": "the routing table is empty",
                "type": "invalid_request",
            }
        }
        with patch(
            "gaia.llm.gateway.requests.request",
            return_value=_response(status_code=404, body=body),
        ):
            with pytest.raises(
                GatewayError, match="HTTP 404: the routing table is empty"
            ) as excinfo:
                manager.clear_token()
        message = str(excinfo.value)
        assert "`gaia gateway install`" not in message
        assert "older than" not in message

    @pytest.mark.parametrize("status", [401, 403, 301, 302, 303, 307, 308])
    def test_probe_treats_auth_required_as_reachable(self, manager, status):
        """The chicken-and-egg case, caught against the live gateway.

        A token cannot be set until the provider is registered, so an
        unauthenticated probe must not block registration. AMD's gateway
        answers `302 -> /login`; 401/403 mean the same thing.
        """
        with patch(
            "gaia.llm.gateway.requests.get",
            return_value=_response(status_code=status, body={}),
        ):
            assert manager.check_reachable("https://gw.example.com/v1") is None

    def test_probe_does_not_follow_redirects(self, manager):
        """Following the redirect lands on an Okta HTML page — a 200 that
        parses as neither JSON nor a model list, which would report a correct
        URL as 'not an OpenAI-compatible endpoint'."""
        with patch(
            "gaia.llm.gateway.requests.get",
            return_value=_response(status_code=302, body={}),
        ) as get:
            manager.check_reachable("https://gw.example.com/v1")

        assert get.call_args.kwargs["allow_redirects"] is False

    def test_probe_counts_models_when_the_gateway_answers(self, manager):
        with patch(
            "gaia.llm.gateway.requests.get",
            return_value=_response(body={"data": [{"id": "a"}, {"id": "b"}]}),
        ):
            assert manager.check_reachable("https://gw.example.com/v1") == 2

    def test_probe_non_json_body_says_it_is_not_an_openai_endpoint(self, manager):
        html = MagicMock()
        html.status_code = 200
        html.json.side_effect = ValueError("not json")
        with patch("gaia.llm.gateway.requests.get", return_value=html):
            with pytest.raises(GatewayError, match="OpenAI-compatible"):
                manager.check_reachable("https://gw.example.com")


# --------------------------------------------------------------------------
# model discovery
# --------------------------------------------------------------------------


class TestListModels:
    CATALOG = {
        "data": [
            {"id": "Gemma-4-E4B-it-GGUF", "recipe": "llamacpp", "labels": ["hot"]},
            {
                "id": "amd.Claude-Opus-5",
                "recipe": "cloud",
                "labels": ["tool-calling", "vision"],
                "max_context_window": 1000000,
            },
            {
                "id": "amd.zephyr-small",
                "recipe": "cloud",
                "labels": [],
                "max_context_window": 8192,
            },
            {
                "id": "amd.gemma-4-31b-it",
                "recipe": "cloud",
                "labels": ["tool-calling"],
                "max_context_window": 131072,
            },
            {
                "id": "amd.DeepSeek-V4.1-Flash",
                "recipe": "cloud",
                "labels": ["tool-calling"],
                "max_context_window": 131072,
            },
            # The older flash is a different model: it must not win the default.
            {
                "id": "amd.DeepSeek-V4-Flash",
                "recipe": "cloud",
                "labels": ["tool-calling"],
                "max_context_window": 131072,
            },
            # Another provider's cloud model must not leak into the AMD list.
            {"id": "fireworks.kimi", "recipe": "cloud", "labels": []},
        ]
    }

    def test_returns_only_this_provider_s_cloud_models(self, manager):
        manager.client.list_models.return_value = self.CATALOG
        ids = [m.id for m in manager.list_models()]
        assert set(ids) == {
            "amd.Claude-Opus-5",
            "amd.zephyr-small",
            "amd.gemma-4-31b-it",
            "amd.DeepSeek-V4.1-Flash",
            "amd.DeepSeek-V4-Flash",
        }

    def test_recommended_models_sort_first(self, manager):
        manager.client.list_models.return_value = self.CATALOG
        ids = [m.id for m in manager.list_models()]
        # DeepSeek-V4.1-Flash, gemma-4-31b and Claude-Opus-5 are recommended;
        # zephyr and the older DeepSeek-V4-Flash are not.
        assert ids[-1] == "amd.zephyr-small"
        assert ids.index("amd.DeepSeek-V4-Flash") > ids.index("amd.Claude-Opus-5")

    def test_capabilities_come_from_the_gateway(self, manager):
        manager.client.list_models.return_value = self.CATALOG
        by_id = {m.id: m for m in manager.list_models()}
        assert by_id["amd.Claude-Opus-5"].tool_calling is True
        assert by_id["amd.zephyr-small"].tool_calling is False
        assert by_id["amd.Claude-Opus-5"].ctx_size == 1000000

    def test_upstream_id_strips_the_gaia_namespace(self):
        assert GatewayModel(id="amd.Claude-Opus-5").upstream_id == "Claude-Opus-5"

    def test_recommendation_surfaces_the_flagship_and_on_prem_models(self):
        """Ids below are the gateway's real ones, taken from its live catalog.

        The gateway lists seven Opus variants; floating all of them would bury
        the two models this feature exists to reach, so the hints deliberately
        match only the current flagship and the on-prem model.
        """
        for model_id in (
            "amd.Claude-Opus-5",
            "amd.Claude-Sonnet-5",
            "amd.Gemma-4-31B",
            "amd.DeepSeek-V4.1-Flash",
        ):
            assert GatewayModel(id=model_id).recommended, model_id

        for model_id in (
            "amd.claude-opus-4.8",  # superseded — still selectable, just not surfaced
            "amd.claude-haiku-4.5",
            "amd.gpt-oss-20b",
            "amd.DeepSeek-V4-Flash",  # the older flash, not V4.1
        ):
            assert not GatewayModel(id=model_id).recommended, model_id

    def test_deepseek_v4_1_flash_is_the_default(self, manager):
        """The default must stream, and DeepSeek-V4.1-Flash does.

        Alphabetical order once put Claude-Opus-5 first; the explicit hint list
        is what keeps the default deterministic.
        """
        manager.client.list_models.return_value = self.CATALOG
        assert manager.list_models()[0].id == "amd.DeepSeek-V4.1-Flash"
        assert manager.default_model() == "amd.DeepSeek-V4.1-Flash"

    def test_gemma_is_the_default_when_deepseek_is_not_on_the_gateway(self, manager):
        catalog = {
            "data": [
                m for m in self.CATALOG["data"] if "deepseek" not in m["id"].lower()
            ]
        }
        manager.client.list_models.return_value = catalog
        assert manager.default_model() == "amd.gemma-4-31b-it"

    def test_ensure_active_model_does_not_override_a_choice(self, manager):
        manager.client.list_models.return_value = self.CATALOG
        manager.set_active("amd.Claude-Opus-5")
        assert manager.ensure_active_model() == "amd.Claude-Opus-5"

    def test_ensure_active_model_picks_the_preferred_one_when_unset(self, manager):
        manager.client.list_models.return_value = self.CATALOG
        assert manager.ensure_active_model() == "amd.DeepSeek-V4.1-Flash"

    def test_recommendation_is_case_insensitive(self):
        """The gateway mixes casing across ids (`Claude-Opus-5` vs
        `claude-opus-4.8`), so matching cannot depend on it."""
        assert GatewayModel(id="amd.CLAUDE-OPUS-5").recommended
        assert GatewayModel(id="amd.gemma-4-31b").recommended


# --------------------------------------------------------------------------
# status
# --------------------------------------------------------------------------


class TestStatus:
    def test_reads_the_provider_entry_from_system_info(self, manager):
        body = {
            "cloud": {
                "providers": [
                    {"name": "fireworks", "models_discovered": 99},
                    {
                        "name": GATEWAY_PROVIDER,
                        "base_url": "https://gw.example.com/api/v1",
                        "env_var_set": False,
                        "runtime_key_set": True,
                        "models_discovered": 12,
                    },
                ]
            }
        }
        with patch(
            "gaia.llm.gateway.requests.request", return_value=_response(body=body)
        ):
            status = manager.status()

        assert status.installed
        assert status.base_url == "https://gw.example.com/api/v1"
        assert status.runtime_key_set
        assert status.models_discovered == 12
        assert status.authenticated

    def test_not_installed_when_the_provider_is_absent(self, manager):
        with patch(
            "gaia.llm.gateway.requests.request",
            return_value=_response(body={"cloud": {"providers": []}}),
        ):
            status = manager.status()

        assert not status.installed
        assert not status.authenticated


# --------------------------------------------------------------------------
# enabled-model selection
# --------------------------------------------------------------------------


class TestSelection:
    def test_first_enabled_model_becomes_active(self, manager):
        state = manager.enable("amd.gemma-4-31b-it")
        assert state.active_model == "amd.gemma-4-31b-it"

    def test_enabling_a_second_model_does_not_steal_active(self, manager):
        manager.enable("amd.gemma-4-31b-it")
        state = manager.enable("amd.Claude-Opus-5")
        assert state.active_model == "amd.gemma-4-31b-it"
        assert len(state.enabled_models) == 2

    def test_disabling_the_active_model_hands_off_to_the_next(self, manager):
        manager.enable("amd.gemma-4-31b-it")
        manager.enable("amd.Claude-Opus-5")
        state = manager.disable("amd.gemma-4-31b-it")
        assert state.active_model == "amd.Claude-Opus-5"

    def test_disabling_the_last_model_leaves_no_active(self, manager):
        manager.enable("amd.gemma-4-31b-it")
        state = manager.disable("amd.gemma-4-31b-it")
        assert state.active_model is None

    def test_set_active_enables_an_unlisted_model(self, manager):
        state = manager.set_active("amd.Claude-Opus-5")
        assert state.active_model == "amd.Claude-Opus-5"
        assert "amd.Claude-Opus-5" in state.enabled_models

    def test_selection_survives_a_reload(self, manager):
        manager.set_active("amd.Claude-Opus-5")
        assert GatewayState.load().active_model == "amd.Claude-Opus-5"

    def test_uninstall_clears_the_global_default_model(self, manager):
        """`use` writes the choice to two places; removing it cleaned only one,
        leaving `gaia chat` resolving a gateway id that no longer exists."""
        from gaia.config import GaiaConfig

        GaiaConfig(default_model="amd.Claude-Opus-5").save()
        manager.set_active("amd.Claude-Opus-5")
        with patch(
            "gaia.llm.gateway.requests.request", return_value=_response(body={})
        ):
            manager.uninstall()

        assert GaiaConfig.load().default_model == ""

    @pytest.mark.parametrize("active", [None, "amd.other"])
    @pytest.mark.parametrize(
        "default, cheap, strong, classifier, expected",
        [
            ("hybrid", None, None, None, ""),
            ("hybrid", "amd.fast", "local-large", "local-small", ""),
            ("hybrid", "local-small", "amd.strong", None, ""),
            ("hybrid", "local-small", "local-large", "amd.router", ""),
            ("hybrid", "local-small", "local-large", "  amd.router  ", ""),
            ("hybrid", "local-small", "local-large", None, "hybrid"),
            ("hybrid", "amd-local", "local-large", "local-router", "hybrid"),
            ("hybrid", "user.amd.small", "fireworks.big", None, "hybrid"),
            ("local-small", None, None, None, "local-small"),
        ],
    )
    def test_uninstall_only_clears_gateway_dependent_defaults(
        self, manager, active, default, cheap, strong, classifier, expected
    ):
        from gaia.config import GaiaConfig

        GaiaConfig(
            default_model=default,
            hybrid_cheap_model=cheap,
            hybrid_strong_model=strong,
            hybrid_classifier_model=classifier,
        ).save()
        saved = GaiaConfig.load()
        if active:
            manager.set_active(active)
        with patch(
            "gaia.llm.gateway.requests.request", return_value=_response()
        ) as request:
            manager.uninstall()

        request.assert_called_once()
        assert request.call_args.args == ("POST", f"{manager.base_url}/uninstall")
        assert request.call_args.kwargs["json"] == {
            "backend": "cloud",
            "provider": GATEWAY_PROVIDER,
        }
        cfg = GaiaConfig.load()
        assert cfg.default_model == expected
        assert cfg.hybrid_cheap_model == saved.hybrid_cheap_model
        assert cfg.hybrid_strong_model == saved.hybrid_strong_model
        assert cfg.hybrid_classifier_model == saved.hybrid_classifier_model

    @pytest.mark.parametrize("active", [None, "amd.different"])
    @pytest.mark.parametrize(
        "default, recent, provider, expected_default, expected_recent",
        [
            ("local", "hybrid", "hybrid", "local", None),
            ("local", "amd.saved", "amd", "local", None),
            ("local", "  amd.saved  ", "amd", "local", None),
            ("amd.default", "amd.saved", "amd", "", None),
            ("amd.default", "local", "local", "", "local"),
            ("hybrid", "fireworks.other", "fireworks", "", "fireworks.other"),
            ("local", "user.amd.name", "user", "local", "user.amd.name"),
        ],
    )
    def test_uninstall_rechecks_the_default_and_last_choice(
        self,
        manager,
        active,
        default,
        recent,
        provider,
        expected_default,
        expected_recent,
    ):
        from gaia.config import GaiaConfig
        from gaia.print_mode import _resolve_model

        GaiaConfig(
            default_model=default, last_model=recent, last_provider=provider
        ).save()
        if active:
            manager.set_active(active)
        notify = MagicMock()
        with patch(
            "gaia.llm.gateway.requests.request",
            return_value=_response(body={"ok": True}),
        ):
            assert manager.uninstall(on_selection_cleared=notify) == {"ok": True}

        cfg = GaiaConfig.load()
        assert notify.call_count == int(
            (default, recent) != (expected_default, expected_recent)
        )
        assert cfg.default_model == expected_default
        assert cfg.last_model == expected_recent
        assert cfg.last_provider == (provider if expected_recent else None)
        assert _resolve_model(None) == (expected_recent or expected_default or None)

    @pytest.mark.parametrize("classifier", ["amd.route", "local-router"])
    def test_last_hybrid_choice_uses_its_own_routes(self, manager, classifier):
        from gaia.config import GaiaConfig

        GaiaConfig(
            default_model="local",
            last_model="hybrid",
            last_provider="hybrid",
            hybrid_cheap_model="small",
            hybrid_strong_model="large",
            hybrid_classifier_model=classifier,
        ).save()
        with patch("gaia.llm.gateway.requests.request", return_value=_response()):
            manager.uninstall()

        cfg = GaiaConfig.load()
        assert cfg.default_model == "local"
        assert (
            cfg.last_provider
            == cfg.last_model
            == (None if classifier == "amd.route" else "hybrid")
        )
        assert cfg.hybrid_classifier_model == classifier

    def test_failed_uninstall_keeps_hybrid_and_gateway_selection(self, manager):
        from gaia.config import GaiaConfig

        GaiaConfig(
            default_model="hybrid", last_model="amd.saved", last_provider="amd"
        ).save()
        manager.set_active("amd.other")
        with patch("gaia.llm.gateway.requests.request", return_value=_response(500)):
            with pytest.raises(GatewayError, match="HTTP 500"):
                manager.uninstall()

        cfg = GaiaConfig.load()
        assert cfg.default_model == "hybrid"
        assert cfg.last_model == "amd.saved"
        assert cfg.last_provider == "amd"
        assert GatewayState.load().active_model == "amd.other"

    def test_uninstall_reports_invalid_hybrid_settings(self, manager):
        from gaia.config import GaiaConfig

        GaiaConfig(
            default_model="hybrid",
            hybrid_cheap_model="same",
            hybrid_strong_model="same",
        ).save()
        with patch("gaia.llm.gateway.requests.request", return_value=_response()):
            with pytest.raises(GatewayError, match="could not clear"):
                manager.uninstall()

        assert GaiaConfig.load().default_model == "hybrid"

    @pytest.mark.parametrize("pick", ["amd.saved", "hybrid", "  amd.saved  "])
    def test_switching_back_to_cloud_cannot_restore_a_removed_model(
        self, manager, monkeypatch, pick
    ):
        from gaia import run_modes
        from gaia.config import GaiaConfig
        from gaia.llm import cloud_keys, local_only

        kept = {"local": {"chat": "local-small"}}
        GaiaConfig(
            default_model="local-small",
            last_model="local-small",
            last_provider="local",
            run_mode="local",
            run_profiles={**kept, "cloud": {"chat": pick}},
            remote_profiles={"gateway": {"chat": "amd.previous"}},
        ).save()
        with patch("gaia.llm.gateway.requests.request", return_value=_response()):
            manager.uninstall()

        cfg = GaiaConfig.load()
        assert cfg.run_profiles == kept
        assert cfg.remote_profiles == {}
        assert cfg.run_mode == "local"
        assert cfg.last_model == cfg.default_model == "local-small"
        monkeypatch.setattr(local_only, "cloud_blocked", lambda: False)
        monkeypatch.setattr(cloud_keys, "recall_key", lambda provider: "fixture")
        model, changed = run_modes.apply_from_cli("cloud")
        assert changed and model == run_modes.default_chat("cloud")
        assert GaiaConfig.load().last_model == model

    def test_saved_routes_for_other_providers_survive(self, manager):
        from gaia.config import GaiaConfig

        cfg = GaiaConfig(
            default_model="local-small",
            hybrid_cheap_model="local-small",
            hybrid_strong_model="local-large",
            run_profiles={"cloud": {"chat": "hybrid"}},
            remote_profiles={"cloud": {"chat": "fireworks.other"}},
        )
        cfg.save()
        notify = MagicMock()
        with patch("gaia.llm.gateway.requests.request", return_value=_response()):
            manager.uninstall(on_selection_cleared=notify)

        restored = GaiaConfig.load()
        assert restored.run_profiles == cfg.run_profiles
        assert restored.remote_profiles == cfg.remote_profiles
        notify.assert_not_called()

    def test_uninstall_keeps_a_newer_choice_from_another_app(
        self, manager, monkeypatch
    ):
        from gaia.config import GaiaConfig

        GaiaConfig(
            default_model="hybrid", last_model="amd.saved", last_provider="amd"
        ).save()
        update = GaiaConfig.update

        def another_app_first(mutate, *args, **kwargs):
            GaiaConfig.save_keys(
                {
                    "default_model": "local",
                    "last_model": "local",
                    "last_provider": "local",
                }
            )
            return update(mutate, *args, **kwargs)

        monkeypatch.setattr(GaiaConfig, "update", staticmethod(another_app_first))
        with patch("gaia.llm.gateway.requests.request", return_value=_response()):
            manager.uninstall()

        cfg = GaiaConfig.load()
        assert cfg.default_model == cfg.last_model == cfg.last_provider == "local"

    def test_disabling_one_model_keeps_hybrid(self, manager):
        from gaia.config import GaiaConfig

        GaiaConfig(default_model="hybrid").save()
        manager.set_active("amd.other")
        manager.disable("amd.other")
        assert GaiaConfig.load().default_model == "hybrid"

    def test_uninstall_forgets_the_selection(self, manager):
        manager.set_active("amd.Claude-Opus-5")
        with patch(
            "gaia.llm.gateway.requests.request", return_value=_response(body={})
        ):
            manager.uninstall()

        state = GatewayState.load()
        assert state.enabled_models == []
        assert state.active_model is None


class TestState:
    def test_missing_file_yields_defaults_not_an_error(self):
        state = GatewayState.load()
        assert state.base_url == DEFAULT_GATEWAY_BASE_URL
        assert state.enabled_models == []

    def test_corrupt_file_fails_loudly_with_the_path(self, isolated_state):
        isolated_state.parent.mkdir(parents=True, exist_ok=True)
        isolated_state.write_text("{ not json")
        with pytest.raises(GatewayError) as excinfo:
            GatewayState.load()
        assert str(isolated_state) in str(excinfo.value)


class TestRememberedToken:
    """The token is the one thing GAIA persists, so pin down where and how."""

    def test_round_trips_through_the_os_credential_store(self, monkeypatch):
        vault = {}
        monkeypatch.setattr(
            "gaia.connectors.store.save_secret", lambda n, v: vault.__setitem__(n, v)
        )
        monkeypatch.setattr("gaia.connectors.store.peek_secret", lambda n: vault.get(n))
        monkeypatch.setattr(
            "gaia.connectors.store.delete_secret", lambda n: vault.pop(n, None)
        )
        from gaia.llm import gateway as gw

        gw.remember_token("tok-abc")
        assert gw.recall_token() == "tok-abc"
        assert gw.forget_token() is True
        assert gw.recall_token() is None

    def test_never_lands_in_the_state_file(self, manager, isolated_state, monkeypatch):
        """The token must stay out of the gateway settings file."""
        monkeypatch.setattr("gaia.connectors.store.save_secret", lambda n, v: None)
        with patch(
            "gaia.llm.gateway.requests.request", return_value=_response(body={})
        ):
            manager.set_token("tok-secret-xyz")
        manager.set_active("amd.Gemma-4-31B")
        assert "tok-secret-xyz" not in isolated_state.read_text()

    def test_an_unreadable_keyring_means_prompt_me_not_crash(self, monkeypatch):
        """A locked or missing keyring must degrade to asking, never fail hard."""

        def boom(_name):
            raise RuntimeError("keyring locked")

        monkeypatch.setattr("gaia.connectors.store.peek_secret", boom)
        from gaia.llm import gateway as gw

        assert gw.recall_token() is None

    def test_ensure_authenticated_restores_after_a_lemonade_restart(
        self, manager, monkeypatch
    ):
        """Lemonade forgets its token on restart; without this the user
        re-enters it every time."""
        monkeypatch.setattr(
            "gaia.connectors.store.peek_secret", lambda n: "remembered-tok"
        )
        sent = {}

        def fake_request(method, url, **kwargs):
            if url.endswith("/system-info"):
                installed = {
                    "name": GATEWAY_PROVIDER,
                    "base_url": "https://gw/v1",
                    "env_var_set": False,
                    "runtime_key_set": bool(sent),
                    "models_discovered": 76 if sent else 0,
                }
                return _response(body={"cloud": {"providers": [installed]}})
            sent["key"] = kwargs["json"]["api_key"]
            return _response(body={"models_discovered": 76})

        with patch("gaia.llm.gateway.requests.request", side_effect=fake_request):
            assert manager.ensure_authenticated() is True

        assert sent["key"] == "remembered-tok"

    def test_a_no_op_keyring_fails_loudly_instead_of_pretending(self, monkeypatch):
        """keyring's null backend accepts a write and stores nothing.

        A headless Linux box (no gnome-keyring/kwallet) selects it, as does
        PYTHON_KEYRING_BACKEND=null. Without a read-back the user is told the
        token was remembered and is then asked for it again next launch.
        """
        monkeypatch.setattr("gaia.connectors.store.save_secret", lambda n, v: None)
        monkeypatch.setattr("gaia.connectors.store.peek_secret", lambda n: None)
        from gaia.llm.gateway import GatewayError, remember_token

        with pytest.raises(GatewayError) as excinfo:
            remember_token("tok")
        message = str(excinfo.value)
        # The remedy is platform-specific now; what must always be offered is
        # the environment variable and the opt-out.
        assert "LEMONADE_AMD_API_KEY" in message
        assert "--no-remember" in message

    @pytest.mark.parametrize(
        "platform,expected",
        [
            ("linux", "headless Linux"),
            ("darwin", "Keychain"),
            ("win32", "Windows Credential Manager"),
        ],
    )
    def test_the_remedy_matches_the_platform(self, platform, expected):
        """Telling someone on a headless server to unlock gnome-keyring sends
        them to fix something they cannot fix. The env var is the answer
        there, so it leads."""
        from gaia.llm.gateway import GATEWAY_ENV_VAR, _no_credential_store_message

        # Passed in, not monkeypatched onto sys: reassigning the real
        # sys.platform makes stdlib internals reach for a _winapi POSIX lacks.
        message = _no_credential_store_message(platform)
        assert expected in message
        assert GATEWAY_ENV_VAR in message  # always offered

    def test_the_shell_syntax_matches_the_platform(self):
        """A bash export line pasted into PowerShell just fails."""
        from gaia.llm.gateway import _no_credential_store_message

        assert "$env:LEMONADE_AMD_API_KEY = " in _no_credential_store_message("win32")
        assert "export LEMONADE_AMD_API_KEY=" in _no_credential_store_message("linux")


class TestEnsureAuthenticatedReportsRealUsability:
    """Lemonade stores a cloud key without validating it, so "authenticated"
    means "a string was accepted", not "the gateway took it". A revoked token
    reports 200 and discovers nothing — and because the readiness gate replays
    the stored token, calling that success sends the user hunting for a missing
    model instead of an expired key. Observed live against Lemonade 11.5.
    """

    def test_a_stored_token_the_gateway_rejects_is_not_success(
        self, manager, isolated_state
    ):
        with patch("gaia.llm.gateway.recall_token", return_value="revoked"):
            with patch("gaia.llm.gateway.requests.request") as request:
                request.side_effect = [
                    # system-info: registered, no key held yet
                    _response(
                        body={
                            "cloud": {
                                "providers": [
                                    {
                                        "name": GATEWAY_PROVIDER,
                                        "base_url": "https://x/v1",
                                        "env_var_set": False,
                                        "runtime_key_set": False,
                                        "models_discovered": 0,
                                    }
                                ]
                            }
                        }
                    ),
                    # cloud/auth: stored happily, discovered nothing
                    _response(body={"models_discovered": 0}),
                ]
                assert manager.ensure_authenticated() is False

    def test_a_held_key_that_discovered_nothing_is_not_success(
        self, manager, isolated_state
    ):
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(
                body={
                    "cloud": {
                        "providers": [
                            {
                                "name": GATEWAY_PROVIDER,
                                "base_url": "https://x/v1",
                                "env_var_set": False,
                                "runtime_key_set": True,
                                "models_discovered": 0,
                            }
                        ]
                    }
                }
            )
            assert manager.ensure_authenticated() is False

    def test_a_working_token_still_reports_success(self, manager, isolated_state):
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(
                body={
                    "cloud": {
                        "providers": [
                            {
                                "name": GATEWAY_PROVIDER,
                                "base_url": "https://x/v1",
                                "env_var_set": False,
                                "runtime_key_set": True,
                                "models_discovered": 76,
                            }
                        ]
                    }
                }
            )
            assert manager.ensure_authenticated() is True


class TestProbeDoesNotLeakTheTokenOverPlaintext:
    """Registration and token handoff both refuse an ``http://`` gateway
    without an explicit opt-in. The probe runs BEFORE either of them, so
    without the same check it is the one place that puts the credential on the
    wire in the clear.
    """

    def test_plaintext_probe_with_a_token_is_refused(self, manager, monkeypatch):
        monkeypatch.setenv("GAIA_GATEWAY_TOKEN", "sk-secret")
        with patch("gaia.llm.gateway.requests.get") as get:
            with pytest.raises(GatewayError, match="plaintext HTTP"):
                manager.check_reachable("http://gw.example.com/v1")
        # Refused before any request went out, not after.
        get.assert_not_called()

    def test_plaintext_probe_is_allowed_with_the_explicit_opt_in(self, manager):
        with patch.dict(os.environ, {"GAIA_GATEWAY_TOKEN": "sk-secret"}):
            with patch("gaia.llm.gateway.requests.get") as get:
                get.return_value = _response(body={"data": []})
                manager.check_reachable(
                    "http://gw.example.com/v1", allow_insecure_http=True
                )
            assert get.called

    def test_https_probe_still_sends_the_token(self, manager):
        with patch.dict(os.environ, {"GAIA_GATEWAY_TOKEN": "sk-secret"}):
            with patch("gaia.llm.gateway.requests.get") as get:
                get.return_value = _response(body={"data": []})
                manager.check_reachable("https://gw.example.com/v1")
            sent = get.call_args.kwargs["headers"]
            assert sent[DEFAULT_AUTH_HEADER_NAME].endswith("sk-secret")

    def test_plaintext_probe_without_a_token_is_fine(self, manager, monkeypatch):
        """Nothing to leak, so URL validation must still work."""
        monkeypatch.delenv("GAIA_GATEWAY_TOKEN", raising=False)
        monkeypatch.delenv(GATEWAY_ENV_VAR, raising=False)
        with patch("gaia.llm.gateway.requests.get") as get:
            get.return_value = _response(body={"data": []})
            manager.check_reachable("http://gw.example.com/v1")
        assert get.called


class TestAnUnsupportedServerIsRefusedBeforeRegistering:
    """An old Lemonade can answer install 200 and discover nothing, which
    would read as a rejected key; refuse it by version first."""

    @pytest.mark.parametrize(
        "reported,named",
        [("11.5.0", "v11.5.0"), (None, "no version"), ("dev", "'dev'")],
    )
    def test_refused_naming_what_it_reported(self, manager, reported, named):
        manager.client.health_check.return_value = {"status": "ok", "version": reported}
        with patch("gaia.llm.gateway.requests.request") as request:
            with pytest.raises(GatewayError) as excinfo:
                manager.install("https://gw.example.com/v1", api_key="sk-real")

        request.assert_not_called()
        message = str(excinfo.value)
        assert named in message
        assert LEMONADE_MIN_VERSION in message
        assert "rejected the key" not in message

    def test_a_development_build_of_the_floor_is_accepted(self, manager):
        manager.client.health_check.return_value = {
            "status": "ok",
            "version": f"{LEMONADE_MIN_VERSION}~3.abc1234",
        }
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body={"models_discovered": 2})
            manager.install("https://gw.example.com/v1")
        request.assert_called_once()

    def test_an_unreachable_server_registers_nothing(self, manager):
        manager.client.health_check.side_effect = LemonadeClientError("refused")
        with patch("gaia.llm.gateway.requests.request") as request:
            with pytest.raises(GatewayError, match="refused"):
                manager.install("https://gw.example.com/v1")
        request.assert_not_called()


class TestAKeyThatDiscoversNothingIsRejected:
    """Lemonade stores a key without validating it, so registration reports
    success with zero models when the gateway refused the key. That is an
    error, not a working gateway.
    """

    def _install(self, manager, body):
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(body=body)
            return manager.install("https://gw.example.com/v1", api_key="sk-real")

    def test_success_with_zero_models_and_a_key_is_an_error(
        self, manager, isolated_state
    ):
        with pytest.raises(GatewayError, match="rejected the key"):
            self._install(
                manager,
                {
                    "status": "success",
                    "models_discovered": 0,
                    "auth_state": {"runtime_key_set": True, "env_var_set": False},
                },
            )

    def test_a_working_server_is_untouched(self, manager, isolated_state):
        result = self._install(
            manager,
            {
                "status": "success",
                "models_discovered": 76,
                "auth_state": {"runtime_key_set": True, "env_var_set": False},
            },
        )
        assert result["models_discovered"] == 76

    def test_registering_without_a_key_still_reports_zero_models(
        self, manager, isolated_state
    ):
        """Zero models before a token is the normal state, not a bad server."""
        with patch("gaia.llm.gateway.requests.request") as request:
            request.return_value = _response(
                body={
                    "status": "success",
                    "models_discovered": 0,
                    "auth_state": {"runtime_key_set": False, "env_var_set": False},
                }
            )
            assert (
                manager.install("https://gw.example.com/v1")["models_discovered"] == 0
            )


# ── check_reachable (#5604) ────────────────────────────────────────────────


def test_check_reachable_dials_the_gateway_host_on_443(monkeypatch):
    import socket

    from gaia.llm import gateway

    dialed = []

    class _Conn:
        def close(self):
            pass

    def fake_connect(addr, timeout):
        dialed.append((addr, timeout))
        return _Conn()

    monkeypatch.setattr(socket, "create_connection", fake_connect)
    gateway.check_reachable("https://llm-api.amd.com/Unified/v1")
    gateway.check_reachable("http://gw.example.test:8080/v1")
    assert [a for a, _ in dialed] == [
        ("llm-api.amd.com", 443),
        ("gw.example.test", 8080),
    ]
    assert all(t == gateway.REACH_TIMEOUT for _, t in dialed)


def test_check_reachable_names_the_vpn_for_an_unresolvable_host(monkeypatch):
    import socket

    from gaia.llm import gateway

    def fail(addr, timeout):
        raise socket.gaierror(8, "nodename nor servname provided, or not known")

    monkeypatch.setattr(socket, "create_connection", fail)
    with pytest.raises(gateway.GatewayUnreachable) as exc:
        gateway.check_reachable(None)
    assert exc.value.host == "llm-api.amd.com"
    assert (
        str(exc.value) == "Can't reach llm-api.amd.com. It needs AMD's network or VPN"
    )
    assert "key" not in str(exc.value).lower()


def test_check_reachable_refuses_a_url_with_no_host():
    from gaia.llm import gateway

    with pytest.raises(ValueError):
        gateway.check_reachable("not a url")


def test_gateway_install_restores_a_remembered_token_before_reporting_none(
    monkeypatch, capsys
):
    """A saved token must be handed to Lemonade during a fresh registration."""
    from types import SimpleNamespace

    import gaia.cli as cli
    from gaia.llm import gateway as gateway_module

    state = SimpleNamespace(
        base_url="https://gateway.example/v1", enabled_models=[], active_model=None
    )
    calls = []

    class FakeStatus:
        env_var_set = False
        runtime_key_set = True
        authenticated = True
        models_discovered = 3

    class FakeManager:
        def install(self, *args, **kwargs):
            return {
                "models_discovered": 0,
                "auth_state": {"env_var_set": False, "runtime_key_set": False},
            }

        def ensure_authenticated(self, recall=None):
            calls.append(recall())
            return True

        def status(self):
            return FakeStatus()

    monkeypatch.setattr(
        gateway_module, "GatewayState", SimpleNamespace(load=lambda: state)
    )
    monkeypatch.setattr(gateway_module, "GatewayManager", FakeManager)
    monkeypatch.setattr(gateway_module, "recall_token", lambda: "remembered-token")

    args = SimpleNamespace(
        gateway_action="install",
        base_url="https://gateway.example/v1",
        skip_probe=True,
        auth_header_name="Authorization",
        auth_header_prefix="Bearer ",
        allow_insecure_http=False,
    )
    cli.handle_gateway_command(args)

    output = capsys.readouterr().out
    assert calls == ["remembered-token"]
    assert "Models discovered: 3" in output
    assert "Restored the remembered gateway token" in output
    assert "No token yet" not in output


def test_gateway_install_keeps_no_token_hint_without_a_remembered_token(
    monkeypatch, capsys
):
    """A fresh install without saved credentials keeps the existing guidance."""
    from types import SimpleNamespace

    import gaia.cli as cli
    from gaia.llm import gateway as gateway_module

    state = SimpleNamespace(
        base_url="https://gateway.example/v1", enabled_models=[], active_model=None
    )

    class FakeManager:
        def install(self, *args, **kwargs):
            return {
                "models_discovered": 0,
                "auth_state": {"env_var_set": False, "runtime_key_set": False},
            }

        def ensure_authenticated(self, recall=None):
            raise AssertionError("must not restore when no token is remembered")

    monkeypatch.setattr(
        gateway_module, "GatewayState", SimpleNamespace(load=lambda: state)
    )
    monkeypatch.setattr(gateway_module, "GatewayManager", FakeManager)
    monkeypatch.setattr(gateway_module, "recall_token", lambda: None)

    args = SimpleNamespace(
        gateway_action="install",
        base_url="https://gateway.example/v1",
        skip_probe=True,
        auth_header_name="Authorization",
        auth_header_prefix="Bearer ",
        allow_insecure_http=False,
    )
    cli.handle_gateway_command(args)

    output = capsys.readouterr().out
    assert "No token yet" in output
    assert "remembered gateway token was not accepted" not in output
    assert "Restored the remembered gateway token" not in output


def test_gateway_install_reports_when_the_remembered_token_is_rejected(
    monkeypatch, capsys
):
    """A remembered but rejected token must not be described as absent."""
    from types import SimpleNamespace

    import gaia.cli as cli
    from gaia.llm import gateway as gateway_module

    state = SimpleNamespace(
        base_url="https://gateway.example/v1", enabled_models=[], active_model=None
    )
    calls = []

    class FakeManager:
        def install(self, *args, **kwargs):
            return {
                "models_discovered": 0,
                "auth_state": {"env_var_set": False, "runtime_key_set": False},
            }

        def ensure_authenticated(self, recall=None):
            calls.append(recall())
            return False

    monkeypatch.setattr(
        gateway_module, "GatewayState", SimpleNamespace(load=lambda: state)
    )
    monkeypatch.setattr(gateway_module, "GatewayManager", FakeManager)
    monkeypatch.setattr(gateway_module, "recall_token", lambda: "remembered-token")

    args = SimpleNamespace(
        gateway_action="install",
        base_url="https://gateway.example/v1",
        skip_probe=True,
        auth_header_name="Authorization",
        auth_header_prefix="Bearer ",
        allow_insecure_http=False,
    )
    cli.handle_gateway_command(args)

    output = capsys.readouterr().out
    assert calls == ["remembered-token"]
    assert "The remembered gateway token was not accepted" in output
    assert "No token yet" not in output
    assert "Restored the remembered gateway token" not in output


def _run_gateway_install(monkeypatch, *, saved_url, install_url, manager_cls, token):
    from types import SimpleNamespace

    import gaia.cli as cli
    from gaia.llm import gateway as gateway_module

    state = SimpleNamespace(base_url=saved_url, enabled_models=[], active_model=None)
    monkeypatch.setattr(
        gateway_module, "GatewayState", SimpleNamespace(load=lambda: state)
    )
    monkeypatch.setattr(gateway_module, "GatewayManager", manager_cls)
    store = {"token": token} if token else {}
    monkeypatch.setattr(gateway_module, "recall_token", lambda: store.get("token"))
    monkeypatch.setattr(
        gateway_module, "forget_token", lambda: store.pop("token", None) is not None
    )
    cli.handle_gateway_command(
        SimpleNamespace(
            gateway_action="install",
            base_url=install_url,
            skip_probe=True,
            auth_header_name="Authorization",
            auth_header_prefix="Bearer ",
            allow_insecure_http=False,
        )
    )
    return store


class _NoRestoreManager:
    def install(self, *args, **kwargs):
        return {
            "models_discovered": 0,
            "auth_state": {"env_var_set": False, "runtime_key_set": False},
        }

    def ensure_authenticated(self, recall=None):
        raise AssertionError("a token must never be handed to a different gateway")


@pytest.mark.parametrize(
    "install_url",
    [
        "https://evil.example/v1",
        "https://gateway.example/v2",
        "http://gateway.example/v1",
        "https://gateway.example.evil/v1",
    ],
)
def test_gateway_install_never_sends_the_remembered_token_to_a_new_url(
    monkeypatch, capsys, install_url
):
    secret = "sk-remembered-secret-123"
    store = _run_gateway_install(
        monkeypatch,
        saved_url="https://gateway.example/v1",
        install_url=install_url,
        manager_cls=_NoRestoreManager,
        token=secret,
    )
    output = capsys.readouterr().out
    assert "The gateway URL changed, so GAIA forgot the token" in output
    assert "Restored the remembered" not in output
    assert secret not in output
    # Dropped, not merely skipped: a later run against the new URL has nothing
    # to replay, so runtime ensure_authenticated() cannot leak it either.
    assert store == {}


def test_a_second_install_at_the_new_url_cannot_restore_the_old_token(
    monkeypatch, capsys
):
    secret = "sk-remembered-secret-123"
    store = _run_gateway_install(
        monkeypatch,
        saved_url="https://gateway.example/v1",
        install_url="https://evil.example/v1",
        manager_cls=_NoRestoreManager,
        token=secret,
    )
    assert store == {}
    capsys.readouterr()
    _run_gateway_install(
        monkeypatch,
        saved_url="https://evil.example/v1",
        install_url=None,
        manager_cls=_NoRestoreManager,
        token=store.get("token"),
    )
    output = capsys.readouterr().out
    assert "No token yet" in output
    assert secret not in output


def test_a_new_url_with_no_remembered_token_keeps_the_plain_hint(monkeypatch, capsys):
    _run_gateway_install(
        monkeypatch,
        saved_url="https://gateway.example/v1",
        install_url="https://other.example/v1",
        manager_cls=_NoRestoreManager,
        token=None,
    )
    output = capsys.readouterr().out
    assert "No token yet" in output
    assert "forgot" not in output


@pytest.mark.parametrize(
    "install_url", ["https://gateway.example/v1/", "HTTPS://Gateway.Example/v1"]
)
def test_gateway_install_restores_despite_trailing_slash_or_case(
    monkeypatch, capsys, install_url
):
    secret = "sk-remembered-secret-123"
    sent = []

    class Status:
        env_var_set = False
        runtime_key_set = True
        models_discovered = 2

    class Manager(_NoRestoreManager):
        def ensure_authenticated(self, recall=None):
            sent.append(recall())
            return True

        def status(self):
            return Status()

    _run_gateway_install(
        monkeypatch,
        saved_url="https://gateway.example/v1",
        install_url=install_url,
        manager_cls=Manager,
        token=secret,
    )
    output = capsys.readouterr().out
    assert sent == [secret]
    assert "Restored the remembered gateway token" in output
    assert secret not in output


def test_gateway_install_with_env_token_does_not_touch_the_credential_store(
    monkeypatch, capsys
):
    class Manager(_NoRestoreManager):
        def install(self, *args, **kwargs):
            return {
                "models_discovered": 4,
                "auth_state": {"env_var_set": True, "runtime_key_set": False},
            }

    def boom():
        raise AssertionError("credential store must not be read")

    from gaia.llm import gateway as gateway_module

    monkeypatch.setattr(gateway_module, "recall_token", boom)
    from types import SimpleNamespace

    import gaia.cli as cli

    state = SimpleNamespace(
        base_url="https://gateway.example/v1", enabled_models=[], active_model=None
    )
    monkeypatch.setattr(
        gateway_module, "GatewayState", SimpleNamespace(load=lambda: state)
    )
    monkeypatch.setattr(gateway_module, "GatewayManager", Manager)
    cli.handle_gateway_command(
        SimpleNamespace(
            gateway_action="install",
            base_url=None,
            skip_probe=True,
            auth_header_name="Authorization",
            auth_header_prefix="Bearer ",
            allow_insecure_http=False,
        )
    )
    output = capsys.readouterr().out
    assert "Models discovered: 4" in output
    assert "No token yet" not in output


# --------------------------------------------------------------------------
# one gateway token for both routes (#6387)
# --------------------------------------------------------------------------


AMD_GATEWAY = "https://llm-api.amd.com/Unified/v1"


def _lemonade_without_a_key(sent, gateway_url=AMD_GATEWAY):
    """Lemonade with the gateway registered and no key, recording the auth POST."""

    def fake_request(method, url, **kwargs):
        if url.endswith("/system-info"):
            installed = {
                "name": GATEWAY_PROVIDER,
                "base_url": gateway_url,
                "env_var_set": False,
                "runtime_key_set": bool(sent),
                "models_discovered": 76 if sent else 0,
            }
            return _response(body={"cloud": {"providers": [installed]}})
        assert url.endswith("/cloud/auth")
        sent.append(kwargs["json"])
        return _response(body={"models_discovered": 76})

    return fake_request


@pytest.mark.parametrize("env_var", [GATEWAY_ENV_VAR, "GAIA_GATEWAY_TOKEN"])
def test_lemonade_gets_the_token_the_claude_route_sends(manager, monkeypatch, env_var):
    """Replaying only the stored token left Claude on GAIA's env token."""
    from gaia.llm.gateway import resolve_gateway_token_with_source

    monkeypatch.setenv(env_var, "env-token")
    stored = MagicMock(return_value="stored-token")
    sent = []
    with patch(
        "gaia.llm.gateway.requests.request", side_effect=_lemonade_without_a_key(sent)
    ):
        assert manager.ensure_authenticated(recall=stored) is True

    assert sent[0]["api_key"] == "env-token" == resolve_gateway_token_with_source()[0]
    stored.assert_not_called()


def test_lemonade_gets_the_stored_token_when_gaia_s_env_has_none(manager):
    sent = []
    with patch(
        "gaia.llm.gateway.requests.request", side_effect=_lemonade_without_a_key(sent)
    ):
        assert manager.ensure_authenticated(recall=lambda: "stored-token") is True
    assert sent[0]["api_key"] == "stored-token"


OTHER_GATEWAYS = [
    "https://gateway.example/v1",
    "https://llm-api.amd.com.evil.example/v1",
    "https://evil.example/llm-api.amd.com/v1",
    "https://llm-api.amd.co/v1",
]


@pytest.mark.parametrize("env_var", [GATEWAY_ENV_VAR, "GAIA_GATEWAY_TOKEN"])
@pytest.mark.parametrize("registered", OTHER_GATEWAYS)
def test_a_non_amd_gateway_never_receives_gaia_s_env_token(
    manager, monkeypatch, caplog, env_var, registered
):
    """The env token is AMD's; another gateway gets only the token stored for it."""
    GatewayState(base_url=registered).save()
    monkeypatch.setenv(env_var, "env-token")
    sent = []
    with patch(
        "gaia.llm.gateway.requests.request",
        side_effect=_lemonade_without_a_key(sent, gateway_url=registered),
    ):
        assert manager.ensure_authenticated(recall=lambda: "stored-token") is True

    assert [body["api_key"] for body in sent] == ["stored-token"]
    assert "did not give it to Lemonade" in caplog.text
    assert "env-token" not in caplog.text


def test_with_no_stored_token_a_non_amd_gateway_gets_nothing(manager, monkeypatch):
    GatewayState(base_url="https://gateway.example/v1").save()
    monkeypatch.setenv(GATEWAY_ENV_VAR, "env-token")
    sent = []
    with patch(
        "gaia.llm.gateway.requests.request",
        side_effect=_lemonade_without_a_key(
            sent, gateway_url="https://gateway.example/v1"
        ),
    ):
        assert manager.ensure_authenticated(recall=lambda: None) is False

    assert sent == []


def test_the_env_token_follows_the_gateway_lemonade_reports(manager, monkeypatch):
    """GAIA's record says AMD, but Lemonade was pointed elsewhere: no env token."""
    GatewayState(base_url=AMD_GATEWAY).save()
    monkeypatch.setenv(GATEWAY_ENV_VAR, "env-token")
    sent = []
    with patch(
        "gaia.llm.gateway.requests.request",
        side_effect=_lemonade_without_a_key(
            sent, gateway_url="https://gateway.example/v1"
        ),
    ):
        assert manager.ensure_authenticated(recall=lambda: "stored-token") is True

    assert [body["api_key"] for body in sent] == ["stored-token"]


def test_gateway_install_names_the_env_variable_it_restored_from(monkeypatch, capsys):
    """An env token restored at install must not be called the stored one."""
    from types import SimpleNamespace

    import gaia.cli as cli
    from gaia.llm import gateway as gateway_module

    monkeypatch.setenv(GATEWAY_ENV_VAR, "env-token")
    state = SimpleNamespace(base_url=AMD_GATEWAY, enabled_models=[], active_model=None)

    class Status:
        env_var_set = False
        runtime_key_set = True
        models_discovered = 2

    class Manager:
        def install(self, *args, **kwargs):
            return {
                "models_discovered": 0,
                "auth_state": {"env_var_set": False, "runtime_key_set": False},
            }

        def ensure_authenticated(self, recall=None):
            return True

        def status(self):
            return Status()

    monkeypatch.setattr(
        gateway_module, "GatewayState", SimpleNamespace(load=lambda: state)
    )
    monkeypatch.setattr(gateway_module, "GatewayManager", Manager)
    monkeypatch.setattr(gateway_module, "recall_token", lambda: "stored-token")
    cli.handle_gateway_command(
        SimpleNamespace(
            gateway_action="install",
            base_url=None,
            skip_probe=True,
            auth_header_name="Authorization",
            auth_header_prefix="Bearer ",
            allow_insecure_http=False,
        )
    )

    output = capsys.readouterr().out
    assert (
        f"Restored the gateway token from {GATEWAY_ENV_VAR} in GAIA's environment"
        in output
    )
    assert "OS credential store" not in output
    assert "env-token" not in output


class _AuthManager:
    """``gaia gateway auth`` against a Lemonade that accepts the token."""

    def __init__(self):
        self.set_tokens = []

    def set_token(self, token):
        self.set_tokens.append(token)
        return {"models_discovered": 3}

    def ensure_active_model(self):
        return None


def _run_auth(monkeypatch, *, token, no_remember=False, stored=None):
    import gaia.cli as cli
    from gaia.llm import gateway as gateway_module

    store = {"token": stored} if stored else {}

    def remember(value):
        store["token"] = value

    monkeypatch.setattr(gateway_module, "GatewayManager", _AuthManager)
    monkeypatch.setattr(gateway_module, "remember_token", remember)
    monkeypatch.setattr(gateway_module, "recall_token", lambda: store.get("token"))
    monkeypatch.setattr(gateway_module, "read_stored_token", lambda: store.get("token"))
    monkeypatch.setattr(
        gateway_module, "forget_token", lambda: store.pop("token", None) is not None
    )
    cli.handle_gateway_command(
        SimpleNamespace(
            gateway_action="auth",
            token=token,
            token_stdin=False,
            no_remember=no_remember,
        )
    )
    return store


def test_auth_leaves_both_routes_on_the_new_token(monkeypatch, capsys):
    store = _run_auth(monkeypatch, token="new-token", stored="old-token")
    assert store["token"] == "new-token"
    from gaia.llm.gateway import resolve_gateway_token_with_source

    assert resolve_gateway_token_with_source()[0] == "new-token"
    assert "Claude gateway models" not in capsys.readouterr().err


def test_auth_fails_when_gaia_s_env_keeps_claude_on_another_token(monkeypatch, capsys):
    monkeypatch.setenv(GATEWAY_ENV_VAR, "env-token")
    with pytest.raises(SystemExit) as exit_info:
        _run_auth(monkeypatch, token="new-token")
    assert exit_info.value.code == 1
    err = capsys.readouterr().err
    assert f"{GATEWAY_ENV_VAR} from GAIA's environment" in err
    assert "different token" in err
    assert "gaia prompt" in err and "gaia talk" in err and "Python SDK" in err
    assert "env-token" not in err and "new-token" not in err


def test_auth_no_remember_deletes_an_older_stored_token(monkeypatch, capsys):
    store = _run_auth(
        monkeypatch, token="new-token", no_remember=True, stored="old-token"
    )
    assert store == {}
    captured = capsys.readouterr()
    assert "Deleted the older token" in captured.out
    # Claude models now have no token rather than a stale one; that is said.
    assert "GAIA has none" in captured.err
    assert "gaia prompt" in captured.err and "Python SDK" in captured.err


def test_auth_no_remember_keeps_a_matching_stored_token(monkeypatch, capsys):
    store = _run_auth(
        monkeypatch, token="same-token", no_remember=True, stored="same-token"
    )
    assert store == {"token": "same-token"}
    output = capsys.readouterr().out
    assert "already saved" in output
    assert "gaia gateway logout --forget" in output
    assert "memory only" not in output
    assert "same-token" not in output


def test_gateway_token_prompt_without_a_terminal_exits_1_and_names_the_alternatives(
    monkeypatch, capsys
):
    """No terminal to type into (a script, a CI step): getpass raises EOFError."""
    import getpass

    import gaia.cli as cli

    def no_terminal(_prompt):
        raise EOFError

    monkeypatch.delenv("GAIA_GATEWAY_TOKEN", raising=False)
    monkeypatch.setattr("gaia.utils.terminal.stdin_is_interactive", lambda: True)
    monkeypatch.setattr(getpass, "getpass", no_terminal)
    args = SimpleNamespace(token_stdin=False, token=None)

    with pytest.raises(SystemExit) as excinfo:
        cli._resolve_gateway_token(args, prompt="Gateway API token (input hidden): ")

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "needs a terminal" in captured.err
    assert "--token-stdin" in captured.err
    assert "GAIA_GATEWAY_TOKEN" in captured.err


def test_gateway_token_prompt_never_calls_getpass_when_stdin_is_not_a_terminal(
    monkeypatch, capsys
):
    """On Windows getpass reads the console and would block, so check first."""
    import getpass

    import gaia.cli as cli

    def must_not_prompt(_prompt):
        raise AssertionError("getpass was called with no terminal")

    monkeypatch.delenv("GAIA_GATEWAY_TOKEN", raising=False)
    monkeypatch.setattr("gaia.utils.terminal.stdin_is_interactive", lambda: False)
    monkeypatch.setattr(getpass, "getpass", must_not_prompt)
    args = SimpleNamespace(token_stdin=False, token=None)

    with pytest.raises(SystemExit) as excinfo:
        cli._resolve_gateway_token(args, prompt="Gateway API token (input hidden): ")

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "needs a terminal" in captured.err
    assert "--token-stdin" in captured.err
    assert "GAIA_GATEWAY_TOKEN" in captured.err


def test_gateway_token_prompt_with_no_stdin_exits_1(monkeypatch, capsys):
    """A process started with no stdin at all gets the error, not a crash."""
    import getpass

    import gaia.cli as cli

    def must_not_prompt(_prompt):
        raise AssertionError("getpass was called with no stdin")

    monkeypatch.delenv("GAIA_GATEWAY_TOKEN", raising=False)
    monkeypatch.setattr(cli.sys, "stdin", None)
    monkeypatch.setattr(getpass, "getpass", must_not_prompt)
    args = SimpleNamespace(token_stdin=False, token=None)

    with pytest.raises(SystemExit) as excinfo:
        cli._resolve_gateway_token(args, prompt="Gateway API token (input hidden): ")

    assert excinfo.value.code == 1
    assert "needs a terminal" in capsys.readouterr().err
