# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Cloud providers a user adds (``config.json``'s ``cloud_providers``)."""

import json
from unittest.mock import MagicMock

import pytest
import requests

from gaia import config as config_mod
from gaia.config import GaiaConfig, GaiaConfigError
from gaia.llm import cloud_keys, cloud_providers
from gaia.llm.cloud_providers import CloudProviderError
from gaia.llm.inference_location import resolve_inference_location
from gaia.llm.lemonade_client import cloud_model_provider

VENICE = {
    "id": "venice",
    "name": "Venice",
    "base_url": "https://api.venice.ai/api/v1",
    "auth_header_name": "Authorization",
    "auth_header_prefix": "Bearer ",
}


def _write(doc):
    config_mod.GAIA_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    config_mod.GAIA_CONFIG_FILE.write_text(json.dumps(doc), encoding="utf-8")


def _read():
    return json.loads(config_mod.GAIA_CONFIG_FILE.read_text(encoding="utf-8"))


def test_new_entry_checks_and_normalizes():
    entry = cloud_providers.new_entry("Venice AI", " https://api.venice.ai/api/v1/ ")
    assert entry == {
        "id": "venice_ai",
        "name": "Venice AI",
        "base_url": "https://api.venice.ai/api/v1",
        "auth_header_name": "Authorization",
        "auth_header_prefix": "Bearer ",
    }


@pytest.mark.parametrize(
    "name,url,match",
    [
        ("Venice", "http://api.venice.ai/v1", "https://"),
        ("Venice", "https://", "https://"),
        ("Venice", "https://api.example.com/v1?key=x", "query"),
        ("", "https://api.example.com/v1", "name"),
        ("!!!", "https://api.example.com/v1", "letter or digit"),
        ("Fireworks", "https://api.example.com/v1", "reserved"),
        ("Local", "https://api.example.com/v1", "reserved"),
        ("User", "https://api.example.com/v1", "reserved"),
    ],
)
def test_new_entry_refuses_what_cannot_work(name, url, match):
    with pytest.raises(CloudProviderError, match=match):
        cloud_providers.new_entry(name, url)


@pytest.mark.parametrize(
    "header,prefix", [("Bad Header", "Bearer "), ("Authorization", "Bearer\n")]
)
def test_new_entry_refuses_a_bad_key_header(header, prefix):
    with pytest.raises(CloudProviderError):
        cloud_providers.new_entry(
            "Venice", "https://api.venice.ai/api/v1", header, prefix
        )


def test_save_list_and_forget_round_trip():
    _write({"last_provider": "venice", "last_model": "venice.qwen3-6-35b-a3b"})
    cloud_providers.save(dict(VENICE))
    assert cloud_providers.provider_ids() == ["venice"]
    assert cloud_providers.name_of("venice") == "Venice"
    with pytest.raises(CloudProviderError, match="already added"):
        cloud_providers.save(dict(VENICE))
    cleared = cloud_providers.forget("venice")
    assert sorted(cleared) == ["last_model", "last_provider"]
    doc = _read()
    assert "cloud_providers" not in doc
    assert "last_model" not in doc and "last_provider" not in doc
    with pytest.raises(CloudProviderError, match="not a provider you added"):
        cloud_providers.forget("venice")


def test_a_hand_broken_entry_is_a_config_error_naming_the_fix():
    _write({"cloud_providers": [{**VENICE, "base_url": "http://x"}]})
    with pytest.raises(GaiaConfigError, match="cloud_providers"):
        GaiaConfig.load()


def test_duplicate_ids_are_refused():
    _write({"cloud_providers": [VENICE, VENICE]})
    with pytest.raises(GaiaConfigError, match="share an id"):
        cloud_providers.list_providers()


def test_key_store_knows_an_added_provider():
    _write({"cloud_providers": [VENICE]})
    assert cloud_keys.known_providers() == ("fireworks", "amd", "venice")
    assert cloud_keys.label_for("venice") == "Venice"
    assert cloud_keys.env_var_for("venice") == "LEMONADE_VENICE_API_KEY"
    assert cloud_keys.registration_for("venice") == {
        "backend": "cloud",
        "provider": "venice",
        "wire_format": "openai",
        "base_url": VENICE["base_url"],
        "auth_header_name": "Authorization",
        "auth_header_prefix": "Bearer ",
    }
    # The gateway's address is the user's and lives in Lemonade.
    assert cloud_keys.registration_for("amd") is None
    with pytest.raises(cloud_keys.CloudKeyError, match="Unknown cloud provider"):
        cloud_keys.env_var_for("together")


def test_an_added_providers_models_are_cloud_before_discovery():
    assert cloud_model_provider("venice.qwen3-6-35b-a3b") is None
    _write({"cloud_providers": [VENICE]})
    assert cloud_model_provider("venice.qwen3-6-35b-a3b") == "venice"
    # A dotted local id with no added prefix stays local.
    assert cloud_model_provider("Qwen3.5-4B-GGUF") is None


def test_the_privacy_line_names_an_added_provider():
    _write({"cloud_providers": [VENICE]})
    loc = resolve_inference_location("venice.qwen3-6-35b-a3b")
    assert loc.remote is True
    assert loc.display == "Venice"
    assert "Venice via Lemonade" in loc.describe()


class _SSE:
    def __init__(self):
        self.events = []

    def _emit(self, event):
        self.events.append(event)


def test_a_relayed_turn_replays_an_added_providers_key(monkeypatch):
    pytest.importorskip("fastapi")
    from gaia.ui._chat_helpers import _replay_cloud_key_for_relay

    _write({"cloud_providers": [VENICE]})
    asked = []
    monkeypatch.setattr(
        "gaia.llm.cloud_keys.reconnect_provider", lambda p: asked.append(p) or True
    )
    assert _replay_cloud_key_for_relay(_SSE(), "venice.qwen3-6-35b-a3b") is True
    assert asked == ["venice"]


def test_a_lost_added_provider_is_reconnected_mid_request(monkeypatch):
    from gaia.llm.lemonade_client import CloudModelUnavailableError, LemonadeClient

    _write({"cloud_providers": [VENICE]})
    asked = []
    monkeypatch.setattr("gaia.llm.cloud_keys.provider_lost", lambda p, client: True)
    monkeypatch.setattr(
        "gaia.llm.cloud_keys.reconnect_provider",
        lambda p, client: asked.append(p) or True,
    )

    class _Client:
        follows_gaia_lemonade = True
        log = __import__("logging").getLogger("test")

    model = "venice.qwen3-6-35b-a3b"
    error = CloudModelUnavailableError("404", model_id=model, provider="venice")
    assert LemonadeClient._reconnected_cloud_provider(_Client(), error, model) is True
    assert asked == ["venice"]


def test_the_spending_limit_names_an_added_provider(monkeypatch):
    pytest.importorskip("fastapi")
    from gaia.ui import spending

    _write({"cloud_providers": [VENICE]})
    monkeypatch.setattr(
        spending,
        "month_report",
        lambda db: {"state": "reached", "total_usd": 5.0, "limit_usd": 5.0},
    )
    refusal = spending.limit_refusal(None, "venice.qwen3-6-35b-a3b")
    assert "stopped before sending this to Venice." in refusal
    assert "Gateway" not in refusal


@pytest.fixture(autouse=True)
def _stub_keyring(monkeypatch):
    monkeypatch.setattr("gaia.connectors.store.peek_secret", lambda _slot: None)


def _mock_get(monkeypatch, responses):
    calls = []

    def fake_get(url, headers=None, timeout=None, allow_redirects=True, proxies=None):
        calls.append(
            {
                "url": url,
                "headers": dict(headers or {}),
                "timeout": timeout,
                "allow_redirects": allow_redirects,
            }
        )
        outcome = responses[min(len(calls) - 1, len(responses) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        status_code, payload = outcome

        class _Resp:
            def __init__(self):
                self.status_code = status_code

            def json(self):
                return payload

        return _Resp()

    monkeypatch.setattr("requests.get", fake_get)
    return calls


def test_vision_cache_reuses_result_and_invalidates_on_forget_save_and_url_change(
    monkeypatch,
):
    cloud_providers.save(dict(VENICE))
    payload = {
        "data": [
            {
                "id": "abliteration-abliterated-model-large-flash-v2",
                "model_spec": {"capabilities": {"supportsVision": True}},
            },
            {
                "id": "qwen3-coder-480b",
                "model_spec": {"capabilities": {"supportsVision": False}},
            },
        ]
    }
    calls = _mock_get(monkeypatch, [(200, payload)])

    assert (
        cloud_providers.model_supports_vision(
            "venice.abliteration-abliterated-model-large-flash-v2"
        )
        is True
    )
    assert cloud_providers.model_supports_vision("venice.qwen3-coder-480b") is False
    assert len(calls) == 1

    # forget() + save() invalidates cached entry.
    cloud_providers.forget("venice")
    cloud_providers.save(dict(VENICE))
    assert (
        cloud_providers.model_supports_vision(
            "venice.abliteration-abliterated-model-large-flash-v2"
        )
        is True
    )
    assert len(calls) == 2

    # base_url change in config invalidates cached entry too.
    updated = {**VENICE, "base_url": "https://mirror.venice.ai/api/v1"}
    _write({"cloud_providers": [updated]})
    assert (
        cloud_providers.model_supports_vision(
            "venice.abliteration-abliterated-model-large-flash-v2"
        )
        is True
    )
    assert len(calls) == 3
    assert calls[2]["url"] == "https://mirror.venice.ai/api/v1/models"


@pytest.mark.parametrize(
    "failure",
    [
        (500, {"error": "server error"}),
        requests.Timeout("timed out"),
    ],
)
def test_vision_fetch_error_returns_none_falls_back_and_caches_error_ttl(
    monkeypatch, failure
):
    from gaia.llm import lemonade_client as lc

    cloud_providers.save(dict(VENICE))
    now = [1000.0]
    monkeypatch.setattr("time.monotonic", lambda: now[0])
    calls = _mock_get(
        monkeypatch,
        [
            failure,
            (
                200,
                {
                    "data": [
                        {
                            "id": "vlm-model",
                            "model_spec": {"capabilities": {"supportsVision": True}},
                        }
                    ]
                },
            ),
        ],
    )

    assert cloud_providers.model_supports_vision("venice.vlm-model") is None
    assert len(calls) == 1

    # Repeated call within error TTL reuses cached None without hitting network.
    now[0] += 10.0
    assert cloud_providers.model_supports_vision("venice.vlm-model") is None
    assert len(calls) == 1

    # vision_reader falls back cleanly to local VLM on upstream failure.
    monkeypatch.setattr(lc, "resolve_default_chat_model", lambda: lc.DEFAULT_MODEL_NAME)
    monkeypatch.setattr(
        "gaia.config.GaiaConfig.load",
        classmethod(lambda cls: GaiaConfig(vision_model=None, last_model=None)),
    )
    client = MagicMock()
    client.base_url = "http://127.0.0.1:59993/api/v1"
    client.list_models.return_value = {
        "data": [
            {
                "id": "venice.vlm-model",
                "recipe": "cloud",
                "labels": ["cloud"],
                "downloaded": True,
            },
            {"id": lc.DEFAULT_MODEL_NAME, "downloaded": True},
        ]
    }
    client.health_check.return_value = {"all_models_loaded": []}
    model, reason = lc.vision_reader("venice.vlm-model", client)
    assert model == lc.DEFAULT_MODEL_NAME
    assert reason is None
    assert len(calls) == 1

    # Once error TTL expires, it fetches again and picks up the recovery.
    now[0] += cloud_providers._VISION_ERROR_TTL_S + 1.0
    assert cloud_providers.model_supports_vision("venice.vlm-model") is True
    assert len(calls) == 2


def test_vision_local_only_makes_zero_http_calls_and_does_not_poison_cache(
    monkeypatch,
):
    cloud_providers.save(dict(VENICE))
    blocked = [True]
    monkeypatch.setattr("gaia.llm.local_only.cloud_blocked", lambda: blocked[0])
    calls = _mock_get(
        monkeypatch,
        [
            (
                200,
                {
                    "data": [
                        {
                            "id": "vlm-model",
                            "model_spec": {"capabilities": {"supportsVision": True}},
                        }
                    ]
                },
            )
        ],
    )

    assert cloud_providers.model_supports_vision("venice.vlm-model") is None
    assert calls == []

    blocked[0] = False
    assert cloud_providers.model_supports_vision("venice.vlm-model") is True
    assert len(calls) == 1


def test_vision_fetch_sends_configured_auth_header_and_works_without_key(
    monkeypatch,
):
    custom = {
        "id": "acme",
        "name": "Acme",
        "base_url": "https://api.acme.example/v1",
        "auth_header_name": "X-API-Key",
        "auth_header_prefix": "Token ",
    }
    cloud_providers.save(custom)
    secret = ["test-only-placeholder-token"]
    monkeypatch.setattr("gaia.connectors.store.peek_secret", lambda _slot: secret[0])
    calls = _mock_get(
        monkeypatch,
        [
            (
                200,
                {"data": [{"id": "vision-1", "capabilities": {"vision": True}}]},
            )
        ],
    )

    assert cloud_providers.model_supports_vision("acme.vision-1") is True
    assert len(calls) == 1
    assert calls[0]["url"] == "https://api.acme.example/v1/models"
    assert calls[0]["allow_redirects"] is False
    assert calls[0]["headers"]["X-API-Key"] == "Token test-only-placeholder-token"
    assert calls[0]["headers"]["Accept"] == "application/json"

    # Without a stored key, still works without auth header.
    cloud_providers.clear_vision_cache("acme")
    secret[0] = None
    assert cloud_providers.model_supports_vision("acme.vision-1") is True
    assert len(calls) == 2
    assert calls[1]["allow_redirects"] is False
    assert calls[1]["headers"] == {"Accept": "application/json"}


@pytest.mark.parametrize(
    "bad_json",
    [
        ValueError("Expecting value"),
        {"data": "not-a-list"},
    ],
)
def test_vision_malformed_models_payloads_fail_gracefully(monkeypatch, bad_json):
    cloud_providers.save(dict(VENICE))

    class _Resp:
        status_code = 200

        def json(self):
            if isinstance(bad_json, Exception):
                raise bad_json
            return bad_json

    monkeypatch.setattr("requests.get", lambda *_a, **_k: _Resp())
    assert cloud_providers.model_supports_vision("venice.vlm") is None


def test_vision_ignores_non_dict_items_and_string_true_flags(monkeypatch):
    cloud_providers.save(dict(VENICE))
    _mock_get(
        monkeypatch,
        [
            (
                200,
                {
                    "data": [
                        "not-a-dict",
                        {"id": 123, "capabilities": {"vision": True}},
                        {
                            "id": "string-flag",
                            "model_spec": {"capabilities": {"supportsVision": "true"}},
                        },
                        {
                            "id": "real-vision",
                            "architecture": {"modality": "text+image->text"},
                        },
                        {
                            "id": "gen-only",
                            "architecture": {"modality": "text->image"},
                        },
                    ]
                },
            )
        ],
    )

    assert cloud_providers.model_supports_vision("venice.string-flag") is False
    assert cloud_providers.model_supports_vision("venice.real-vision") is True
    assert cloud_providers.model_supports_vision("venice.gen-only") is False


def test_vision_mixed_case_id_empty_prefix_and_env_key_fallback(monkeypatch):
    custom = {
        "id": "acme",
        "name": "Acme",
        "base_url": "https://api.acme.example/v1",
        "auth_header_name": "X-API-Key",
        "auth_header_prefix": "",
    }
    cloud_providers.save(custom)
    monkeypatch.setenv("LEMONADE_ACME_API_KEY", "env-only-placeholder")
    calls = _mock_get(
        monkeypatch,
        [(200, {"data": [{"id": "Vision-Mix", "capabilities": {"vision": True}}]})],
    )

    assert cloud_providers.model_supports_vision("acme.vision-mix") is True
    assert calls[0]["headers"]["X-API-Key"] == "env-only-placeholder"


def test_vision_local_only_toggle_after_warm_cache_preserves_cache(monkeypatch):
    cloud_providers.save(dict(VENICE))
    blocked = [False]
    monkeypatch.setattr("gaia.llm.local_only.cloud_blocked", lambda: blocked[0])
    calls = _mock_get(
        monkeypatch,
        [(200, {"data": [{"id": "vlm", "capabilities": {"vision": True}}]})],
    )

    assert cloud_providers.model_supports_vision("venice.vlm") is True
    assert len(calls) == 1

    blocked[0] = True
    assert cloud_providers.model_supports_vision("venice.vlm") is None
    assert len(calls) == 1

    blocked[0] = False
    assert cloud_providers.model_supports_vision("venice.vlm") is True
    assert len(calls) == 1


def test_vision_whitespace_upstream_id_makes_zero_http_calls(monkeypatch):
    cloud_providers.save(dict(VENICE))
    calls = _mock_get(monkeypatch, [(200, {"data": []})])

    assert cloud_providers.model_supports_vision("venice.   ") is None
    assert calls == []


def test_vision_invalidation_during_inflight_fetch_discards_stale_cache(monkeypatch):
    cloud_providers.save(dict(VENICE))
    responses = [
        {"data": [{"id": "stale", "capabilities": {"vision": True}}]},
        {"data": [{"id": "fresh", "capabilities": {"vision": True}}]},
    ]
    calls = []

    def fake_get(url, headers=None, timeout=None, allow_redirects=True, proxies=None):
        idx = len(calls)
        calls.append(url)
        if idx == 0:
            cloud_providers.clear_vision_cache("venice")

        class _Resp:
            status_code = 200

            def json(self):
                return responses[idx]

        return _Resp()

    monkeypatch.setattr("requests.get", fake_get)
    assert cloud_providers.model_supports_vision("venice.stale") is True
    assert cloud_providers.model_supports_vision("venice.fresh") is True
    assert len(calls) == 2
