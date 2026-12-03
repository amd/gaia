# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Cloud providers a user adds (``config.json``'s ``cloud_providers``)."""

import json

import pytest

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
