# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""AI provider and model selection for the Agent UI (``/api/providers``).

Lemonade is faked at the HTTP layer and every outgoing request is recorded, so
the tests assert the exact request shapes Lemonade must accept — the same ones
``tui/internal/lemonade/cloud.go`` sends — not merely that a call happened. The
OS credential store is never touched: ``gaia.llm.cloud_keys`` is mocked.
"""

import json
import logging
import re
import threading
import time
from pathlib import Path

import keyring
import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from keyring.backends.fail import Keyring as FailKeyring
from keyring.backends.null import Keyring as NullKeyring

from gaia import config as config_mod
from gaia.connectors import credential_wait
from gaia.connectors.errors import ConnectorsError
from gaia.llm import cloud_keys, cloud_providers
from gaia.llm import custom_models as cm
from gaia.llm import lemonade_client, npu_linux
from gaia.llm.cloud_keys import CloudKeyError
from gaia.llm.gateway import (
    DEFAULT_AUTH_HEADER_NAME,
    DEFAULT_AUTH_HEADER_PREFIX,
    DEFAULT_GATEWAY_BASE_URL,
)
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME
from gaia.llm.recommended_models import RECOMMENDED_MODELS, rank
from gaia.ui.database import ChatDatabase
from gaia.ui.routers import providers

from ...test_custom_models import ARCH_SOURCE, SYSTEM_INFO, _FileResp, _gguf_file
from ...test_custom_models import _repo as repo_payload
from ...test_npu_linux import MEMLOCK, linux_system_info

REPO_ROOT = Path(__file__).resolve().parents[4]
CLOUD_GO = REPO_ROOT / "tui" / "internal" / "lemonade" / "cloud.go"

BASE = "http://127.0.0.1:13305/api/v1"
KEY = "fw_SECRET_key_do_not_leak_123"


class _Resp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.content = b"" if body is None else json.dumps(body).encode()

    def json(self):
        return self._body


class FakeLemonade:
    """Lemonade's HTTP surface: records every request, answers from a table."""

    def __init__(self):
        self.calls = []
        self.cloud = {}  # provider -> system-info entry
        self.models = []
        self.answers = {}  # (method, path) -> (status, body) or exception
        self.env_keys = {}  # provider -> models its LEMONADE_*_API_KEY lists
        self.down = False

    def request(self, method, url, json=None, headers=None, **kwargs):
        assert url.startswith(BASE + "/"), url
        path = url[len(BASE) + 1 :]
        self.calls.append({"method": method, "path": path, "json": json, **kwargs})
        if self.down:
            raise requests.ConnectionError("connection refused")
        answer = self.answers.get((method, path))
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return _Resp(*answer)
        if (method, path) == ("GET", "system-info"):
            return _Resp(200, {"cloud": {"providers": list(self.cloud.values())}})
        if (method, path) == ("GET", "models?show_all=true"):
            return _Resp(200, {"data": self.models})
        if (method, path) == ("GET", "health"):
            return _Resp(200, {"all_models_loaded": []})
        if (method, path) == ("POST", "install"):
            self.cloud.setdefault(json["provider"], {"name": json["provider"]})
            self.cloud[json["provider"]]["base_url"] = json["base_url"]
            if json["provider"] in self.env_keys:
                self.cloud[json["provider"]].update(
                    env_var_set=True, models_discovered=self.env_keys[json["provider"]]
                )
            return _Resp(200, {"status": "ok"})
        if (method, path) == ("POST", "cloud/auth"):
            if json["provider"] in self.env_keys:
                return _Resp(409, {"error": {"type": "auth_conflict"}})
            entry = self.cloud.setdefault(json["provider"], {"name": json["provider"]})
            entry.update(runtime_key_set=True, models_discovered=True)
            return _Resp(200, {"models_discovered": True})
        if method == "DELETE" and path.startswith("cloud/auth/"):
            return _Resp(200, {})
        raise AssertionError(f"unexpected Lemonade call {method} {path}")

    def paths(self, method=None):
        return [c["path"] for c in self.calls if method in (None, c["method"])]

    def call(self, method, path):
        matches = [c for c in self.calls if (c["method"], c["path"]) == (method, path)]
        assert matches, f"no {method} {path} in {self.paths()}"
        return matches[-1]


@pytest.fixture
def lemonade(monkeypatch):
    fake = FakeLemonade()
    monkeypatch.setattr(providers.requests, "request", fake.request)
    monkeypatch.setattr(providers, "_base_url", lambda: BASE)
    monkeypatch.setattr(
        lemonade_client, "resolve_lemonade_api_key", lambda *a, **k: None
    )
    return fake


@pytest.fixture
def keys(monkeypatch):
    """The OS credential store and the stored-key replay, faked."""
    state = {"stored": {}, "remembered": [], "ensure": [], "ensure_result": True}

    def remember_key(provider, key):
        if state.get("remember_error"):
            raise CloudKeyError(state["remember_error"])
        state["remembered"].append((provider, key))
        state["stored"][provider] = key

    def recall_key(provider):
        return state["stored"].get(provider)

    def forget_key(provider):
        if state.get("forget_error"):
            raise state["forget_error"]
        return state["stored"].pop(provider, None) is not None

    def ensure_authenticated(provider, client=None, recall=None):
        state["ensure"].append(provider)
        if recall is not None:
            recall()  # as the real one reads the kept key
        if isinstance(state["ensure_result"], Exception):
            raise state["ensure_result"]
        return state["ensure_result"]

    monkeypatch.setattr(cloud_keys, "remember_key", remember_key)
    monkeypatch.setattr(cloud_keys, "recall_key", recall_key)
    monkeypatch.setattr(cloud_keys, "forget_key", forget_key)
    monkeypatch.setattr(cloud_keys, "ensure_authenticated", ensure_authenticated)
    return state


@pytest.fixture(autouse=True)
def reach(monkeypatch):
    """The gateway reachability check, faked: reachable unless a test says not."""
    state = {"error": None, "asked": []}

    def check_reachable(base_url=None):
        state["asked"].append(base_url)
        if state["error"] is not None:
            raise state["error"]

    monkeypatch.setattr(providers, "check_gateway_reachable", check_reachable)
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    return state


@pytest.fixture(autouse=True)
def _fresh_restore():
    providers.reset_restore_state()
    yield
    providers.reset_restore_state()


@pytest.fixture
def db():
    database = ChatDatabase(":memory:")
    yield database
    database.close()


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(providers.router)
    app.state.db = db
    return TestClient(app, headers={"X-Gaia-UI": "1"})


def _config():
    return json.loads(config_mod.GAIA_CONFIG_FILE.read_text(encoding="utf-8"))


def _write_config(data):
    config_mod.GAIA_CONFIG_FILE.write_text(json.dumps(data), encoding="utf-8")


# ── GET /api/providers ─────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/api/providers", "/api/providers/active"])
def test_side_effecting_reads_need_the_ui_header(client, monkeypatch, path):
    """A cross-site GET carries no X-Gaia-UI, so it must not push a key or restore."""
    called = []
    monkeypatch.setattr(providers, "_cloud_entries", lambda: called.append("read"))
    monkeypatch.setattr(providers, "restore_last_model", lambda db: called.append(db))
    resp = client.get(path, headers={"X-Gaia-UI": ""})
    assert resp.status_code == 403
    assert called == []


def test_list_when_lemonade_is_unreachable(client, lemonade, keys):
    lemonade.down = True
    body = client.get("/api/providers").json()
    assert "not reachable" in body["lemonade_error"]
    assert [p["id"] for p in body["providers"]] == ["local", "fireworks", "amd"]
    assert all(not p.get("registered") for p in body["providers"][1:])
    assert body["active"]["model"] == DEFAULT_MODEL_NAME
    assert body["active"]["is_default"] is True


def test_unreachable_lemonade_names_the_app_fix_not_a_command(
    client, lemonade, keys, monkeypatch
):
    from gaia.llm import lemonade_launcher
    from gaia.llm.surface_hints import APP_RESTART_HINT

    monkeypatch.setattr(lemonade_launcher, "gaia_runs_lemonade", lambda *a: True)
    lemonade.down = True
    error = client.get("/api/providers").json()["lemonade_error"]
    assert error.endswith(APP_RESTART_HINT)
    assert "gaia " not in error


def test_unreachable_user_run_lemonade_is_theirs_to_start_with_no_command(
    client, lemonade, keys, monkeypatch
):
    """A PC with no Lemonade of its own used to read "not installed. Run `gaia init`"."""
    from gaia.llm import lemonade_launcher
    from gaia.llm.surface_hints import APP_OTHER_SERVER_START_HINT

    hint = lemonade_launcher.StartHint(
        instruction="Lemonade Server is not installed. Run `gaia init` to install it."
    )
    monkeypatch.setattr(lemonade_launcher, "gaia_runs_lemonade", lambda *a: False)
    monkeypatch.setattr(lemonade_launcher, "describe_start_hint", lambda *a, **k: hint)
    lemonade.down = True
    error = client.get("/api/providers").json()["lemonade_error"]
    assert error.endswith(f"{APP_OTHER_SERVER_START_HINT}, then try again.")
    assert "not installed" not in error
    assert "`" not in error and "gaia init" not in error


def test_list_does_not_repeat_a_provider_when_a_later_lookup_fails(
    client, lemonade, keys, monkeypatch
):
    """The read after a key replay fails: said on that provider, listed once."""
    lemonade.cloud["fireworks"] = {"name": "fireworks"}
    keys["stored"]["fireworks"] = KEY
    seen = []
    real = lemonade.request

    def flaky(method, url, **kwargs):
        seen.append(url)
        if len(seen) > 1:
            raise requests.ConnectionError("dropped")
        return real(method, url, **kwargs)

    monkeypatch.setattr(providers.requests, "request", flaky)
    body = client.get("/api/providers").json()
    assert [p["id"] for p in body["providers"]] == ["local", "fireworks", "amd"]
    assert "not reachable" in body["providers"][1]["error"]
    assert KEY not in json.dumps(body)


def test_list_asks_the_model_server_once_for_every_provider(client, lemonade, keys):
    """/system-info can take seconds; one read per provider made Customize wait for each."""
    lemonade.cloud["fireworks"] = {"name": "fireworks", "models_discovered": True}
    lemonade.cloud["amd"] = {"name": "amd", "base_url": "https://gw.example/v1"}
    body = client.get("/api/providers").json()
    assert [p.get("registered") for p in body["providers"]] == [None, True, True]
    assert lemonade.paths("GET").count("system-info") == 1


def test_local_models_read_the_model_server_once_each_and_together(
    client, lemonade, keys, monkeypatch
):
    """The list, the hardware and the health check overlap instead of queueing."""
    lemonade.answers[("GET", "system-info")] = (200, _STRIX_128)
    together = threading.Barrier(3, timeout=20)
    real = lemonade.request

    def meet(method, url, **kwargs):
        # Breaks, and fails the request, unless all three are in flight at once.
        together.wait()
        return real(method, url, **kwargs)

    monkeypatch.setattr(providers.requests, "request", meet)
    resp = client.get("/api/providers/local/models")
    assert resp.status_code == 200, resp.text
    assert sorted(lemonade.paths("GET")) == [
        "health",
        "models?show_all=true",
        "system-info",
    ]


@pytest.mark.parametrize(
    "entry,stored,expected",
    [
        ({"env_var_set": True, "runtime_key_set": True}, None, "environment"),
        ({"runtime_key_set": True}, "k", "lemonade"),
        ({}, None, None),
    ],
)
def test_key_source(client, lemonade, keys, entry, stored, expected):
    lemonade.cloud["fireworks"] = {"name": "fireworks", **entry}
    if stored:
        keys["stored"]["fireworks"] = stored
    fw = client.get("/api/providers").json()["providers"][1]
    assert fw["id"] == "fireworks"
    assert fw["registered"] is True
    assert fw["key_source"] == expected
    assert fw["env_var"] == "LEMONADE_FIREWORKS_API_KEY"
    assert keys["ensure"] == []


def test_stored_key_is_handed_to_a_lemonade_that_lost_it(
    client, lemonade, keys, monkeypatch
):
    lemonade.cloud["fireworks"] = {"name": "fireworks"}
    keys["stored"]["fireworks"] = KEY

    def ensure(provider, client=None, recall=None):
        keys["ensure"].append(provider)
        lemonade.cloud[provider].update(runtime_key_set=True, models_discovered=True)
        return True

    monkeypatch.setattr(cloud_keys, "ensure_authenticated", ensure)
    resp = client.get("/api/providers")
    fw = resp.json()["providers"][1]
    assert keys["ensure"] == ["fireworks"]
    assert fw["key_source"] == "lemonade"
    assert fw["models_discovered"] is True
    assert KEY not in resp.text


def test_stored_key_replay_failure_is_reported_on_the_provider(client, lemonade, keys):
    lemonade.cloud["fireworks"] = {"name": "fireworks"}
    keys["stored"]["fireworks"] = KEY
    keys["ensure_result"] = CloudKeyError("Lemonade answered POST /cloud/auth with 500")
    fw = client.get("/api/providers").json()["providers"][1]
    assert fw["key_source"] == "stored"
    assert "500" in fw["error"]


# ── A key GAIA has, on a Lemonade with no Fireworks registered ─────────────

ENV_KEY = "fw_test_000_env_key_not_real"


@pytest.fixture(autouse=True)
def _no_fireworks_env(monkeypatch):
    """The developer's own FIREWORKS_API_KEY must not leak into these tests."""
    for name in ("FIREWORKS_API_KEY", "LEMONADE_FIREWORKS_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(providers, "_HANDED_ENV_KEYS", {})


@pytest.fixture
def replay(monkeypatch, lemonade, keys):
    """ensure_authenticated that hands over whatever key *recall* gives, as the real one does."""
    handed = []

    def ensure(provider, client=None, recall=None):
        keys["ensure"].append(provider)
        key = recall() if recall else None
        if key:
            handed.append(key)
            lemonade.cloud[provider].update(
                runtime_key_set=True, models_discovered=True
            )
        return bool(key)

    monkeypatch.setattr(cloud_keys, "ensure_authenticated", ensure)
    return handed


def test_env_key_with_no_provider_registered_is_connected_at_startup(
    client, lemonade, keys, replay, monkeypatch
):
    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    resp = client.get("/api/providers")
    fw = resp.json()["providers"][1]
    install = lemonade.call("POST", "install")["json"]
    assert install["provider"] == "fireworks"
    assert install["base_url"] == "https://api.fireworks.ai/inference/v1"
    assert replay == [ENV_KEY]
    assert fw["models_discovered"] is True
    assert fw["key_source"] == "environment"
    assert fw["key_from_gaia_env"] is True
    assert fw["env_var"] == "FIREWORKS_API_KEY"
    assert fw["key_hint"] == ENV_KEY[-4:]
    assert ENV_KEY not in resp.text


def test_a_typed_key_gaia_could_not_keep_is_not_labelled_the_environments(
    client, lemonade, keys, replay, monkeypatch
):
    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    assert client.get("/api/providers").json()["providers"][1]["key_source"] == (
        "environment"
    )
    keys["remember_error"] = "The OS credential store did not keep the key"
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 200, resp.text
    fw = client.get("/api/providers").json()["providers"][1]
    assert fw["key_source"] == "lemonade"
    assert fw["key_from_gaia_env"] is False


def test_an_env_key_that_finds_no_models_can_be_replaced_by_a_typed_one(
    client, lemonade, keys, monkeypatch
):
    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    monkeypatch.setitem(providers._HANDED_ENV_KEYS, "fireworks", ENV_KEY)
    lemonade.cloud["fireworks"] = {
        "name": "fireworks",
        "runtime_key_set": True,
        "models_discovered": False,
    }
    fw = client.get("/api/providers").json()["providers"][1]
    assert fw["key_source"] == "environment"
    assert fw["key_from_gaia_env"] is True
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 200, resp.text
    fw = client.get("/api/providers").json()["providers"][1]
    assert fw["models_discovered"] is True
    assert fw["key_source"] == "lemonade"
    assert keys["stored"]["fireworks"] == KEY


def test_a_runtime_key_gaia_never_handed_is_not_labelled_the_environments(
    client, lemonade, keys, monkeypatch
):
    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    lemonade.cloud["fireworks"] = {
        "name": "fireworks",
        "runtime_key_set": True,
        "models_discovered": True,
    }
    fw = client.get("/api/providers").json()["providers"][1]
    assert fw["key_source"] == "lemonade"


def test_lemonades_own_env_key_is_not_gaias_to_replace(client, lemonade, keys):
    lemonade.cloud["fireworks"] = {
        "name": "fireworks",
        "env_var_set": True,
        "models_discovered": True,
    }
    fw = client.get("/api/providers").json()["providers"][1]
    assert fw["key_source"] == "environment"
    assert fw["key_from_gaia_env"] is False


def test_env_key_hint_shows_before_lemonade_is_up(client, lemonade, keys, monkeypatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    lemonade.down = True
    resp = client.get("/api/providers")
    fw = next(p for p in resp.json()["providers"] if p["id"] == "fireworks")
    assert fw["key_source"] == "environment"
    assert fw["key_hint"] == ENV_KEY[-4:]
    assert ENV_KEY not in resp.text


def test_no_env_hint_for_a_key_only_lemonade_holds(client, lemonade, keys, monkeypatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    lemonade.cloud["fireworks"] = {"name": "fireworks", "env_var_set": True}
    assert _fireworks_view(client)["key_hint"] is None


def test_stored_key_with_no_provider_registered_is_connected_at_startup(
    client, lemonade, keys, replay
):
    keys["stored"]["fireworks"] = KEY
    resp = client.get("/api/providers")
    fw = resp.json()["providers"][1]
    assert lemonade.call("POST", "install")["json"]["provider"] == "fireworks"
    assert replay == [KEY]
    assert fw["models_discovered"] is True
    assert KEY not in resp.text


def test_a_saved_key_wins_over_a_process_environment_key(
    client, lemonade, keys, replay, monkeypatch
):
    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    keys["stored"]["fireworks"] = KEY
    fw = client.get("/api/providers").json()["providers"][1]
    assert replay == [KEY]
    assert fw["key_source"] == "lemonade"
    assert fw["key_from_gaia_env"] is False


def test_a_stored_key_is_used_when_no_process_environment_key_exists(
    client, lemonade, keys, replay
):
    keys["stored"]["fireworks"] = KEY
    fw = client.get("/api/providers").json()["providers"][1]
    assert replay == [KEY]
    assert fw["key_source"] == "lemonade"


def test_no_key_anywhere_registers_nothing(client, lemonade, keys, replay):
    fw = client.get("/api/providers").json()["providers"][1]
    assert "install" not in lemonade.paths("POST")
    assert keys["ensure"] == []
    assert fw["key_source"] is None


def test_an_env_key_is_not_registered_on_a_remote_lemonade(
    client, lemonade, keys, replay, monkeypatch
):
    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    monkeypatch.setattr(providers, "_base_url", lambda: "http://10.0.0.5:13305/api/v1")
    monkeypatch.setattr(providers, "_cloud_entries", lambda: lemonade.cloud)
    fw = client.get("/api/providers").json()["providers"][1]
    assert lemonade.calls == []
    assert replay == []
    assert "not on this PC" in fw["error"]


def test_an_env_key_is_not_registered_on_the_users_own_server(
    client, lemonade, keys, replay, monkeypatch
):
    from gaia.llm import lemonade_choice

    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    monkeypatch.setattr(lemonade_choice, "is_users_server", lambda url: True)
    fw = client.get("/api/providers").json()["providers"][1]
    assert "install" not in lemonade.paths("POST")
    assert replay == []
    assert "does not change your server's setup" in fw["error"]


def test_a_key_that_finds_no_models_says_so(client, lemonade, keys, monkeypatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    keys["ensure_result"] = False
    fw = client.get("/api/providers").json()["providers"][1]
    assert fw["models_discovered"] is False
    assert "FIREWORKS_API_KEY" in fw["error"]
    assert "no models" in fw["error"]
    assert ENV_KEY not in fw["error"]


def test_connect_blank_key_uses_the_env_key(
    client, lemonade, keys, replay, monkeypatch
):
    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    lemonade.cloud["fireworks"] = {"name": "fireworks"}
    resp = client.post("/api/providers/fireworks/connect", json={})
    assert resp.status_code == 200, resp.text
    assert replay == [ENV_KEY]
    assert resp.json()["key_source"] == "environment"


# ── A keychain read the OS holds for permission (#5570) ────────────────────


@pytest.fixture
def keychain_prompt(monkeypatch, keys):
    """The Fireworks key read blocks, as macOS does while its access dialog is open."""
    state = {"answered": threading.Event(), "returned": threading.Event(), "reads": 0}

    def recall_key(provider):
        if provider != "fireworks":
            return keys["stored"].get(provider)
        state["reads"] += 1
        try:
            state["answered"].wait(timeout=30)
            return keys["stored"].get(provider)
        finally:
            state["returned"].set()

    monkeypatch.setattr(cloud_keys, "recall_key", recall_key)
    monkeypatch.setattr(credential_wait, "WAIT_SECONDS", 0.2)
    yield state
    state["answered"].set()
    _wait_for_reads_to_drain()
    credential_wait._in_flight.clear()  # a finished, unconsumed read


def _answered_with_the_dialog_open(prompt):
    """The response came back while the key read was still blocked on the dialog."""
    assert prompt["reads"] >= 1, "the key was never read"
    assert not prompt["returned"].is_set(), "the request waited on the keychain dialog"


def _wait_for_reads_to_drain():
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _credential_threads():
        time.sleep(0.01)


def _credential_threads():
    return [t for t in threading.enumerate() if t.name.startswith("credential-read:")]


def test_a_keychain_prompt_is_reported_as_waiting_not_as_no_key(
    client, lemonade, keys, keychain_prompt, caplog
):
    lemonade.cloud["fireworks"] = {"name": "fireworks"}
    keys["stored"]["fireworks"] = KEY

    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            body = client.get("/api/providers").json()
            _answered_with_the_dialog_open(keychain_prompt)
            fw = body["providers"][1]
            assert fw["key_state"] == "waiting_for_os_permission"
            assert fw["key_source"] is None
            assert "Look for a system dialog" in fw["key_message"]
            assert body["providers"][2]["key_state"] == "read"
    # One read in flight however often the UI polls, and one warning for it.
    assert keychain_prompt["reads"] == 1
    assert len(_credential_threads()) == 1
    assert caplog.text.count("has not returned") == 1
    assert keys["ensure"] == []

    keychain_prompt["answered"].set()
    _wait_for_reads_to_drain()
    fw = client.get("/api/providers").json()["providers"][1]
    assert fw["key_state"] == "read"
    assert fw["key_message"] is None
    assert keys["ensure"] == ["fireworks"]
    assert credential_wait.in_flight_count() == 0


_REAL_RECALL_KEY = cloud_keys.recall_key


@pytest.fixture
def dismissed_keyring(monkeypatch):
    """The real store over a keyring whose unlock prompt the user cancels."""
    from gaia.connectors import store

    state = {"reads": 0}

    def get_password(service, username):
        state["reads"] += 1
        raise store.keyring.errors.InitError(
            "Failed to create the collection: Prompt dismissed.."
        )

    monkeypatch.setattr(store.keyring, "get_password", get_password)
    monkeypatch.setattr(store, "verify_keyring_backend", lambda: None)
    store.retry_keyring()
    yield state
    store.retry_keyring()
    credential_wait._in_flight.clear()


def test_a_dismissed_keyring_prompt_is_not_reopened_by_polling(
    client, lemonade, dismissed_keyring
):
    """#7227: Cancel brought the prompt straight back, about once a second."""
    lemonade.cloud["fireworks"] = {"name": "fireworks"}
    for _ in range(10):
        body = client.get("/api/providers")
        assert body.status_code == 200, body.text
    asked = dismissed_keyring["reads"]
    assert asked == 1
    for view in body.json()["providers"][1:]:
        assert view["key_state"] == "store_locked"
        assert view["key_source"] is None
        assert "won't ask again for 5 minutes" in view["key_message"]

    assert client.post("/api/providers/key-store/retry").json() == {"retrying": True}
    client.get("/api/providers")
    assert dismissed_keyring["reads"] == asked + 1


def test_connecting_with_a_locked_store_is_not_answered_as_a_wait(
    client, lemonade, keys, dismissed_keyring, monkeypatch
):
    """A 409 makes the screen ask again every two seconds, reopening the prompt."""
    monkeypatch.setattr(cloud_keys, "recall_key", _REAL_RECALL_KEY)
    lemonade.cloud["fireworks"] = {"name": "fireworks"}
    client.get("/api/providers")
    resp = client.post("/api/providers/fireworks/connect", json={})
    assert resp.status_code == 423, resp.text
    assert "won't ask again for 5 minutes" in resp.json()["detail"]
    # Connect is the user's action: it asked the store once more.
    assert dismissed_keyring["reads"] == 2


def test_restore_waits_for_a_keychain_prompt_then_restores(
    client, lemonade, keys, db, keychain_prompt
):
    model = "fireworks.accounts/fireworks/models/glm-5p3-flash"
    _write_config({"last_model": model})
    lemonade.models = _cloud_models()
    keys["stored"]["fireworks"] = KEY

    body = client.get("/api/providers/active").json()
    _answered_with_the_dialog_open(keychain_prompt)
    assert body["restore"] == {"status": "pending", "message": None}
    assert db.get_setting("custom_model") is None

    keychain_prompt["answered"].set()
    _wait_for_reads_to_drain()
    again = client.get("/api/providers/active").json()
    assert again["restore"]["status"] == "restored"
    assert db.get_setting("custom_model") == model


def test_select_while_a_keychain_prompt_is_open_says_so(
    client, lemonade, keys, db, keychain_prompt
):
    model = "fireworks.accounts/fireworks/models/glm-5p3-flash"
    lemonade.models = _cloud_models()
    keys["stored"]["fireworks"] = KEY

    resp = client.post("/api/providers/select", json={"model": model})
    _answered_with_the_dialog_open(keychain_prompt)
    assert resp.status_code == 409, resp.text
    assert "Look for a system dialog" in resp.json()["detail"]
    assert db.get_setting("custom_model") is None

    keychain_prompt["answered"].set()
    _wait_for_reads_to_drain()
    resp = client.post("/api/providers/select", json={"model": model})
    assert resp.status_code == 200, resp.text
    assert db.get_setting("custom_model") == model


def test_a_saved_key_is_read_afresh_after_connect_or_forget():
    """A read nobody collected is not served once the user changes the key."""
    credential_wait._in_flight.clear()
    assert (
        credential_wait.read_within("cloud-key:fireworks", lambda: "old", "k") == "old"
    )
    stale = credential_wait.Future()
    stale.set_result("old")
    credential_wait._in_flight["cloud-key:fireworks"] = stale

    credential_wait.discard("cloud-key:fireworks")

    assert (
        credential_wait.read_within("cloud-key:fireworks", lambda: "new", "k") == "new"
    )


# ── GET /api/providers/active ──────────────────────────────────────────────


def _cloud_models():
    return [
        {
            "id": "fireworks.accounts/fireworks/models/glm-5p3-flash",
            "recipe": "cloud",
            "labels": [],
        },
        {"id": "fireworks.some-other-model", "recipe": "cloud", "labels": []},
    ]


def test_active_with_nothing_saved(client, lemonade, keys, db):
    body = client.get("/api/providers/active").json()
    assert body["restore"] == {"status": "none", "message": None}
    assert body["model"] == DEFAULT_MODEL_NAME
    assert db.get_setting("custom_model") is None
    # Only a read, to say whether the default is downloaded.
    assert [(c["method"], c["path"]) for c in lemonade.calls] == [
        ("GET", "models?show_all=true")
    ]
    assert body["downloaded"] is False


def test_active_names_a_cloud_model_only_lemonade_lists_as_cloud(
    client, lemonade, keys, db, monkeypatch
):
    """#7216: the chip warned this cloud model "isn't downloaded yet"."""
    model = "opencode.big-model"
    entry = {"id": model, "recipe": "cloud", "cloud_provider": "opencode"}
    monkeypatch.setattr(lemonade_client, "_CLOUD_MODELS", lemonade_client._CLOUD_MODELS)
    monkeypatch.setattr(
        lemonade_client, "_CLOUD_PROVIDERS", lemonade_client._CLOUD_PROVIDERS
    )
    lemonade_client.record_cloud_models({"data": [entry]})
    lemonade.models = [entry]
    db.set_setting("custom_model", model)

    body = client.get("/api/providers/active").json()

    assert body["model"] == model
    assert body["remote"] is True
    assert body["inference_remote"] is True
    assert body["downloaded"] is None
    assert body["provider_name"] == "Opencode"
    assert body["label"] == "big-model · Opencode"
    assert body["display_name"] == "big-model"


def test_active_names_hybrid_as_a_cloud_model(client, lemonade, keys, db):
    db.set_setting("custom_model", "hybrid")

    body = client.get("/api/providers/active").json()

    assert body["model"] == "hybrid"
    assert body["remote"] is True
    assert body["inference_remote"] is True
    assert body["downloaded"] is None
    assert body["provider_name"] == "AMD LLM Gateway"
    assert body["display_name"] == "Hybrid"
    assert body["label"] == "Hybrid · AMD LLM Gateway"


def test_active_reports_unusable_hybrid_settings(
    client, lemonade, keys, db, monkeypatch
):
    from gaia.llm import hybrid

    def broken(*_a, **_k):
        raise hybrid.HybridConfigError("hybrid_cheap_model must name a model")

    monkeypatch.setattr(hybrid.HybridSettings, "load", classmethod(broken))
    db.set_setting("custom_model", "hybrid")

    body = client.get("/api/providers/active").json()

    assert body["model"] is None
    assert "hybrid_cheap_model" in body["config_error"]


def test_active_reads_the_catalog_to_name_a_cloud_model_on_a_cold_start(
    client, lemonade, keys, db, monkeypatch
):
    """Right after a restart nothing has read Lemonade's list yet."""
    model = "opencode.big-model"
    monkeypatch.setattr(lemonade_client, "_CLOUD_MODELS", {})
    monkeypatch.setattr(lemonade_client, "_CLOUD_PROVIDERS", {})
    lemonade.models = [{"id": model, "recipe": "cloud", "cloud_provider": "opencode"}]
    db.set_setting("custom_model", model)

    body = client.get("/api/providers/active").json()

    assert body["remote"] is True
    assert body["downloaded"] is None
    assert body["provider_name"] == "Opencode"


def test_active_makes_no_claim_when_the_catalog_is_unreadable(
    client, lemonade, keys, db, monkeypatch
):
    monkeypatch.setattr(lemonade_client, "_CLOUD_MODELS", {})
    monkeypatch.setattr(lemonade_client, "_CLOUD_PROVIDERS", {})
    lemonade.down = True
    db.set_setting("custom_model", "opencode.big-model")

    body = client.get("/api/providers/active").json()

    assert body["downloaded"] is None


def test_active_names_the_provider_of_a_known_cloud_model(client, lemonade, keys, db):
    db.set_setting("custom_model", "amd.DeepSeek-V4.1-Flash")
    body = client.get("/api/providers/active").json()
    assert body["remote"] is True
    assert body["provider_name"] == "AMD LLM Gateway"
    db.set_setting("custom_model", None)
    assert client.get("/api/providers/active").json()["provider_name"] is None


_OPENCODE = "opencode.big-model"


@pytest.fixture
def opencode_cold(lemonade, monkeypatch):
    """A cloud model only Lemonade's list names, with nothing read from it yet."""
    monkeypatch.setattr(lemonade_client, "_CLOUD_MODELS", {})
    monkeypatch.setattr(lemonade_client, "_CLOUD_PROVIDERS", frozenset())
    lemonade.models = [
        {"id": _OPENCODE, "recipe": "cloud", "cloud_provider": "opencode"}
    ]
    return _OPENCODE


def test_selecting_a_lemonade_listed_cloud_model_is_refused_under_local_only(
    client, lemonade, keys, db, local_only_on, opencode_cold
):
    """#7327: Local only let this cloud model through as if it were local."""
    resp = client.post("/api/providers/select", json={"model": opencode_cold})
    assert resp.status_code == 409
    assert "Local only is on" in resp.json()["detail"]
    assert db.get_setting("custom_model") is None


def test_picking_a_lemonade_listed_cloud_model_loads_nothing_here(
    client, lemonade, keys, db, monkeypatch, opencode_cold
):
    from gaia.ui import warmup

    asked = []
    monkeypatch.setattr(
        warmup, "request_warm_up", lambda reason, fresh=False: asked.append(fresh)
    )
    resp = client.post("/api/providers/select", json={"model": opencode_cold})
    assert resp.status_code == 200, resp.text
    assert db.get_setting("custom_model") == opencode_cold
    assert asked == []
    assert keys["ensure"] == []


@pytest.mark.parametrize("method", ["GET", "PUT"])
def test_a_lemonade_listed_cloud_model_has_no_context_to_choose(
    client, lemonade, opencode_cold, method
):
    if method == "GET":
        resp = client.get(
            "/api/providers/local/context", params={"model": opencode_cold}
        )
    else:
        resp = client.put(
            "/api/providers/local/context",
            json={"model": opencode_cold, "ctx_size": 32768},
        )
    assert resp.status_code == 422
    assert resp.json()["detail"] == providers._CLOUD_CONTEXT_DETAIL
    assert "system-info" not in lemonade.paths("GET")


def test_restart_does_not_reload_a_lemonade_listed_cloud_model(
    client, lemonade, db, monkeypatch, opencode_cold
):
    started = []
    monkeypatch.setattr(
        providers, "_start_reload", lambda *a: started.append(a) or True
    )
    db.set_setting("custom_model", opencode_cold)
    resp = client.post("/api/providers/local/restart", json={"confirm": True})
    assert resp.status_code == 422, resp.text
    assert "runs in the cloud" in resp.json()["detail"]
    assert started == []


def test_active_restores_the_last_model_once_per_run(client, lemonade, keys, db):
    model = "fireworks.accounts/fireworks/models/glm-5p3-flash"
    _write_config({"last_model": model})
    lemonade.models = _cloud_models()
    body = client.get("/api/providers/active").json()
    assert body["restore"]["status"] == "restored"
    assert body["model"] == model
    assert body["provider"] == "fireworks"
    assert body["remote"] is True
    assert body["label"] == "glm-5p3-flash · Fireworks AI"
    assert db.get_setting("custom_model") == model

    _write_config({"last_model": "something-else"})
    calls = len(lemonade.calls)
    again = client.get("/api/providers/active").json()
    assert again["restore"]["status"] == "restored"
    assert len(lemonade.calls) == calls


def test_a_retired_model_moves_to_its_replacement_with_its_chats(
    client, lemonade, keys, db
):
    from gaia.ui.routers.providers import PICKED_MODEL_SETTING

    old, new = "fireworks.deepseek-v4p1-flash", "fireworks.deepseek-v4p1-flash-1214"
    db.set_setting(PICKED_MODEL_SETTING, old)
    chat = db.create_session(title="old", model=old)["id"]
    path_id = "fireworks.accounts/fireworks/models/deepseek-v4p1-flash"
    by_path = db.create_session(title="path", model=path_id)["id"]
    other = db.create_session(title="other", model="fireworks.glm-5p3-flash")["id"]
    _write_config({"last_model": old})
    lemonade.models = [{"id": m, "recipe": "cloud"} for m in (old, new)]

    body = client.get("/api/providers/active").json()
    assert body["model"] == new
    assert body["restore"]["status"] == "restored"
    assert body["restore"]["moved_from"] == "deepseek-v4p1-flash"
    assert body["restore"]["moved_to"] == "deepseek-v4p1-flash-1214"
    assert db.get_setting(PICKED_MODEL_SETTING) == new
    assert db.get_session(chat)["model"] == new
    assert db.get_session(by_path)["model"] == new
    assert db.get_session(other)["model"] == "fireworks.glm-5p3-flash"


def test_a_retired_model_still_runs_when_its_move_cannot_be_saved(
    client, lemonade, keys, db, monkeypatch
):
    from gaia.config import GaiaConfig

    old, new = "fireworks.deepseek-v4p1-flash", "fireworks.deepseek-v4p1-flash-1214"
    _write_config({"last_model": old})
    lemonade.models = [{"id": m, "recipe": "cloud"} for m in (old, new)]

    def read_only():
        raise PermissionError("config.json is read-only")

    monkeypatch.setattr(GaiaConfig, "move_retired_models", read_only)
    resp = client.get("/api/providers/active")
    assert resp.status_code == 200, resp.text
    assert resp.json()["model"] == new
    assert resp.json()["restore"]["status"] == "restored"


def test_a_model_picked_elsewhere_is_restored_as_the_pick(client, lemonade, keys, db):
    """Not as a Custom model ID, which Settings would then show in that field."""
    from gaia.ui.routers.providers import PICKED_MODEL_SETTING, custom_model_override

    model = "fireworks.accounts/fireworks/models/glm-5p3-flash"
    db.set_setting(PICKED_MODEL_SETTING, "Qwen3-4B-GGUF")
    db.set_setting("custom_model", "Qwen3-4B-GGUF")
    _write_config({"last_model": model})
    lemonade.models = _cloud_models()

    assert client.get("/api/providers/active").json()["model"] == model
    assert db.get_setting(PICKED_MODEL_SETTING) == model
    assert custom_model_override(db) is None


def test_a_restore_keeps_a_custom_model_id_in_force_as_one(client, lemonade, keys, db):
    from gaia.ui.routers.providers import PICKED_MODEL_SETTING

    model = "fireworks.accounts/fireworks/models/glm-5p3-flash"
    db.set_setting(PICKED_MODEL_SETTING, "Qwen3-4B-GGUF")
    db.set_setting("custom_model", "Phi-4-mini-instruct-GGUF")
    _write_config({"last_model": model})
    lemonade.models = _cloud_models()

    client.get("/api/providers/active")
    assert db.get_setting(PICKED_MODEL_SETTING) == "Qwen3-4B-GGUF"


def test_active_never_switches_model_when_the_saved_one_cannot_run(
    client, lemonade, keys, db
):
    db.set_setting("custom_model", "Qwen3-4B-GGUF")
    _write_config({"last_model": "fireworks.gone-model"})
    lemonade.models = _cloud_models()
    body = client.get("/api/providers/active").json()
    assert body["restore"]["status"] == "failed"
    assert body["restore"]["message"] == (
        "Fireworks AI no longer offers gone-model. Pick another model."
    )
    # The lost pick stays active, so messages stop until the user picks.
    assert db.get_setting("custom_model") == "fireworks.gone-model"
    assert body["model"] == "fireworks.gone-model"


def test_active_restore_fails_without_a_working_key(client, lemonade, keys, db):
    _write_config({"last_model": "fireworks.glm-5p3-flash"})
    keys["ensure_result"] = False
    body = client.get("/api/providers/active").json()
    restore = body["restore"]
    assert restore["status"] == "failed"
    # Names the provider once, and sends the parts the Agent UI words itself.
    assert restore["message"] == (
        "Couldn't restore your last model, glm-5p3-flash · Fireworks AI: "
        "it has no working key. Pick a model to continue."
    )
    assert restore["model"] == "glm-5p3-flash · Fireworks AI"
    assert restore["reason_code"] == "no_key"
    assert db.get_setting("custom_model") is None


def test_a_config_load_failure_is_a_coded_restore_failure(
    client, lemonade, keys, db, monkeypatch
):
    def boom():
        raise config_mod.GaiaConfigError("config.json is not valid JSON")

    monkeypatch.setattr(config_mod.GaiaConfig, "load", staticmethod(boom))
    body = client.get("/api/providers/active").json()
    restore = body["restore"]
    assert restore["status"] == "failed"
    assert restore["message"] == (
        "Your last model was not restored: config.json is not valid JSON. Pick a model."
    )
    assert restore["reason_code"] == "config_error"
    assert restore["reason"] == "config.json is not valid JSON"
    assert restore["model_id"] is None
    assert db.get_setting("custom_model") is None


def test_a_config_error_checking_the_model_is_a_coded_restore_failure(
    client, lemonade, keys, db, monkeypatch
):
    _write_config({"last_model": "Qwen3-4B-GGUF"})

    def boom(_model):
        raise config_mod.GaiaConfigError("api_key: expected a string")

    monkeypatch.setattr(providers, "_check_model_available", boom)
    body = client.get("/api/providers/active").json()
    restore = body["restore"]
    assert restore["status"] == "failed"
    assert restore["message"] == (
        "Your last model was not restored: api_key: expected a string. Pick a model."
    )
    assert restore["reason_code"] == "config_error"
    assert restore["reason"] == "api_key: expected a string"
    assert restore["model_id"] == "Qwen3-4B-GGUF"
    assert restore["model"] == providers.model_label("Qwen3-4B-GGUF")
    assert db.get_setting("custom_model") is None


def test_restore_connects_fireworks_from_an_env_key_on_a_fresh_lemonade(
    client, lemonade, keys, replay, db, monkeypatch
):
    model = "fireworks.accounts/fireworks/models/glm-5p3-flash"
    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    _write_config({"last_model": model})
    lemonade.models = _cloud_models()
    resp = client.get("/api/providers/active")
    body = resp.json()
    assert body["restore"]["status"] == "restored", body["restore"]
    assert lemonade.call("POST", "install")["json"]["provider"] == "fireworks"
    assert replay == [ENV_KEY]
    assert db.get_setting("custom_model") == model
    assert ENV_KEY not in resp.text


def test_a_failed_cloud_restore_is_checked_again_and_clears(client, lemonade, keys, db):
    model = "fireworks.accounts/fireworks/models/glm-5p3-flash"
    _write_config({"last_model": model})
    lemonade.models = _cloud_models()
    keys["ensure_result"] = False
    failed = client.get("/api/providers/active").json()["restore"]
    assert failed["status"] == "failed"
    assert failed["retry"] is True

    keys["ensure_result"] = True
    again = client.get("/api/providers/active").json()
    assert again["restore"]["status"] == "restored", again["restore"]
    assert again["model"] == model


def test_restore_waits_while_lemonade_is_still_listing_the_key_s_models(
    client, lemonade, keys, db, monkeypatch
):
    """Lemonade holds a key for about half a second before it has listed the models."""
    model = "fireworks.accounts/fireworks/models/glm-5p3-flash"
    _write_config({"last_model": model})
    lemonade.models = _cloud_models()
    lemonade.cloud["fireworks"] = {"name": "fireworks", "runtime_key_set": True}
    keys["ensure_result"] = False
    clock = {"now": 100.0}
    monkeypatch.setattr(providers.time, "monotonic", lambda: clock["now"])

    first = client.get("/api/providers/active").json()
    assert first["restore"] == {"status": "pending", "message": None}

    lemonade.cloud["fireworks"]["models_discovered"] = True
    keys["ensure_result"] = True
    second = client.get("/api/providers/active").json()
    assert second["restore"]["status"] == "restored", second["restore"]


def test_restore_stops_waiting_for_a_key_that_never_lists_models(
    client, lemonade, keys, db, monkeypatch
):
    _write_config({"last_model": "fireworks.glm-5p3-flash"})
    lemonade.cloud["fireworks"] = {"name": "fireworks", "runtime_key_set": True}
    keys["ensure_result"] = False
    clock = {"now": 100.0}
    monkeypatch.setattr(providers.time, "monotonic", lambda: clock["now"])
    assert client.get("/api/providers/active").json()["restore"]["status"] == "pending"

    clock["now"] += providers.KEY_SETTLE_SECONDS + 1
    late = client.get("/api/providers/active").json()["restore"]
    assert late["status"] == "failed"
    assert "it has no working key" in late["message"]


def test_a_key_whose_models_are_listed_fails_at_once(client, lemonade, keys, db):
    _write_config({"last_model": "fireworks.glm-5p3-flash"})
    lemonade.cloud["fireworks"] = {
        "name": "fireworks",
        "runtime_key_set": True,
        "models_discovered": True,
    }
    keys["ensure_result"] = False
    late = client.get("/api/providers/active").json()["restore"]
    assert late["status"] == "failed"
    assert "it has no working key" in late["message"]


def test_the_settle_window_ends_exactly_at_its_limit(
    client, lemonade, keys, db, monkeypatch
):
    _write_config({"last_model": "fireworks.glm-5p3-flash"})
    lemonade.cloud["fireworks"] = {"name": "fireworks", "runtime_key_set": True}
    keys["ensure_result"] = False
    clock = {"now": 100.0}
    monkeypatch.setattr(providers.time, "monotonic", lambda: clock["now"])
    assert client.get("/api/providers/active").json()["restore"]["status"] == "pending"
    clock["now"] += providers.KEY_SETTLE_SECONDS
    assert client.get("/api/providers/active").json()["restore"]["status"] == "failed"


def test_picking_a_model_while_its_key_settles_says_to_try_again(
    client, lemonade, keys, db, monkeypatch
):
    lemonade.models = _cloud_models()
    lemonade.cloud["fireworks"] = {"name": "fireworks", "runtime_key_set": True}
    keys["ensure_result"] = False
    monkeypatch.setattr(providers.time, "monotonic", lambda: 100.0)
    resp = client.post(
        "/api/providers/select",
        json={"model": "fireworks.accounts/fireworks/models/glm-5p3-flash"},
    )
    assert resp.status_code == 503, resp.text
    assert "try again" in resp.json()["detail"]
    assert db.get_setting("custom_model") is None


def test_connecting_a_new_key_restarts_the_settle_window(
    client, lemonade, keys, db, monkeypatch
):
    providers._key_settle_started["fireworks"] = 0.0
    client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert "fireworks" not in providers._key_settle_started


def test_a_failed_local_restore_is_not_checked_again(client, lemonade, keys, db):
    _write_config({"last_model": "Llama-3-8B-GGUF"})
    lemonade.models = _CATALOG
    failed = client.get("/api/providers/active").json()["restore"]
    assert failed["status"] == "failed"
    assert not failed.get("retry")
    calls = len(lemonade.calls)
    client.get("/api/providers/active")
    assert not [c for c in lemonade.calls[calls:] if c["path"] == "health"]


def test_active_restore_fails_for_a_local_model_not_downloaded(
    client, lemonade, keys, db
):
    _write_config({"last_model": DEFAULT_MODEL_NAME})
    lemonade.models = [{"id": DEFAULT_MODEL_NAME, "downloaded": False, "labels": []}]
    body = client.get("/api/providers/active").json()
    assert body["restore"]["status"] == "failed"
    assert "not downloaded" in body["restore"]["message"]


# Lemonade lists a registered ``user.X`` model as ``X`` (seen on v2026.40.0).
_CUSTOM = "user.ggml-gpt-oss-20b-MXFP4-GGUF"
_CUSTOM_LISTED = {
    "id": "ggml-gpt-oss-20b-MXFP4-GGUF",
    "recipe": "llamacpp",
    "downloaded": True,
    "labels": [],
}


def test_active_custom_model_is_downloaded_under_its_listed_name(
    client, lemonade, keys, db
):
    """The chip showed a download icon for gpt-oss 20B that was on disk."""
    _write_config({"default_model": _CUSTOM})
    lemonade.models = [_CUSTOM_LISTED]
    body = client.get("/api/providers/active").json()
    assert body["model"] == _CUSTOM
    assert body["downloaded"] is True


def test_selecting_a_downloaded_custom_model_by_its_user_name_works(
    client, lemonade, keys, db
):
    lemonade.models = [_CUSTOM_LISTED]
    resp = client.post("/api/providers/select", json={"model": _CUSTOM})
    assert resp.status_code == 200, resp.json()
    assert db.get_setting("custom_model") == _CUSTOM


def test_restoring_a_downloaded_custom_model_works(client, lemonade, keys, db):
    _write_config({"last_model": _CUSTOM})
    lemonade.models = [_CUSTOM_LISTED]
    body = client.get("/api/providers/active").json()
    assert body["restore"]["status"] == "restored", body["restore"]
    assert body["model"] == _CUSTOM


def test_active_restore_reports_a_corrupt_config(client, lemonade, keys, db):
    config_mod.GAIA_CONFIG_FILE.write_text("{not json", encoding="utf-8")
    body = client.get("/api/providers/active").json()
    assert body["restore"]["status"] == "failed"
    assert db.get_setting("custom_model") is None


# ── POST /api/providers/{p}/connect ────────────────────────────────────────


def test_connect_fireworks_sends_the_tui_request_shapes(client, lemonade, keys):
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 200, resp.text
    assert lemonade.call("POST", "install")["json"] == {
        "backend": "cloud",
        "provider": "fireworks",
        "wire_format": "openai",
        "base_url": "https://api.fireworks.ai/inference/v1",
        "auth_header_name": "Authorization",
        "auth_header_prefix": "Bearer ",
    }
    assert lemonade.call("POST", "cloud/auth")["json"] == {
        "provider": "fireworks",
        "api_key": KEY,
    }
    assert lemonade.paths() == ["install", "cloud/auth", "system-info"]
    assert all(c["allow_redirects"] is False for c in lemonade.calls)
    body = resp.json()
    assert body["remembered"] is True and body["remember_error"] is None
    assert body["models_discovered"] is True
    assert keys["remembered"] == [("fireworks", KEY)]
    assert KEY not in resp.text


def test_connect_amd_uses_the_gateway_defaults(client, lemonade, keys):
    resp = client.post("/api/providers/amd/connect", json={"api_key": KEY})
    assert resp.status_code == 200, resp.text
    assert lemonade.call("POST", "install")["json"] == {
        "backend": "cloud",
        "provider": "amd",
        "wire_format": "openai",
        "base_url": DEFAULT_GATEWAY_BASE_URL,
        "auth_header_name": DEFAULT_AUTH_HEADER_NAME,
        "auth_header_prefix": DEFAULT_AUTH_HEADER_PREFIX,
    }


def test_connect_amd_takes_a_custom_gateway(client, lemonade, keys):
    client.post(
        "/api/providers/amd/connect",
        json={
            "api_key": KEY,
            "base_url": "  https://gw.example/v1  ",
            "auth_header_name": " X-Key ",
            "auth_header_prefix": "",
        },
    )
    payload = lemonade.call("POST", "install")["json"]
    assert payload["base_url"] == "https://gw.example/v1"
    assert payload["auth_header_name"] == "X-Key"
    assert payload["auth_header_prefix"] == ""


def test_connect_ignores_gateway_fields_for_fireworks(client, lemonade, keys):
    client.post(
        "/api/providers/fireworks/connect",
        json={"api_key": KEY, "base_url": "https://evil.example"},
    )
    assert (
        lemonade.call("POST", "install")["json"]["base_url"]
        == "https://api.fireworks.ai/inference/v1"
    )


_CUSTOM_GATEWAY = {
    "name": "amd",
    "base_url": "https://gw.example/v1",
    "auth_header_name": "X-Key",
    "auth_header_prefix": "Token ",
    "runtime_key_set": True,
    "models_discovered": True,
}


def test_provider_summaries_read_only_and_carry_no_secret(client, lemonade, keys):
    lemonade.cloud["amd"] = dict(_CUSTOM_GATEWAY)
    keys["stored"]["fireworks"] = KEY
    resp = client.get("/api/providers/list")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "providers": [
            {
                "id": "local",
                "name": "Local",
                "remote": False,
                "privacy_notice": providers._PRIVACY["local"],
                "configured": True,
                "blocked": False,
                "network": None,
            },
            {
                "id": "fireworks",
                "name": "Fireworks AI",
                "remote": True,
                "privacy_notice": providers._PRIVACY["fireworks"],
                "configured": False,
                "blocked": False,
                "network": None,
            },
            {
                "id": "amd",
                "name": "AMD LLM Gateway",
                "remote": True,
                "privacy_notice": providers._PRIVACY["amd"],
                "configured": True,
                "blocked": False,
                "network": {"reachable": True},
            },
        ],
        "lemonade_error": None,
    }
    assert lemonade.paths() == ["system-info"]
    assert keys["ensure"] == []
    assert KEY not in resp.text and "gw.example" not in resp.text


def test_provider_summaries_say_an_unreachable_gateway_without_its_address(
    client, lemonade, keys, reach
):
    lemonade.cloud["amd"] = dict(_CUSTOM_GATEWAY)
    reach["error"] = _offline()
    resp = client.get("/api/providers/list")
    assert resp.status_code == 200, resp.text
    by_id = {p["id"]: p for p in resp.json()["providers"]}
    assert by_id["amd"]["network"] == {"reachable": False}
    assert by_id["local"]["network"] is None
    assert by_id["fireworks"]["network"] is None
    assert "llm-api.amd.com" not in resp.text and "gw.example" not in resp.text


def test_connect_reports_a_key_the_store_did_not_keep(client, lemonade, keys):
    keys["remember_error"] = "Keyring set_password failed: raw OS text"
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 200
    body = resp.json()
    assert body["remembered"] is False
    assert "did not keep" in body["remember_error"]
    assert "LEMONADE_FIREWORKS_API_KEY" in body["remember_error"]
    assert "raw OS text" not in resp.text


def _fireworks_view(client):
    providers_list = client.get("/api/providers").json()["providers"]
    return next(p for p in providers_list if p["id"] == "fireworks")


def test_the_view_shows_only_the_end_of_a_saved_key(client, lemonade, keys):
    keys["stored"]["fireworks"] = KEY
    lemonade.cloud["fireworks"] = {"name": "fireworks", "runtime_key_set": True}
    resp = client.get("/api/providers")
    assert _fireworks_view(client)["key_hint"] == KEY[-4:]
    assert KEY not in resp.text


def test_a_short_key_gets_no_hint(client, lemonade, keys):
    keys["stored"]["fireworks"] = "short-key"
    assert _fireworks_view(client)["key_hint"] is None


def test_an_environment_key_gets_no_hint(client, lemonade, keys):
    keys["stored"]["fireworks"] = KEY
    lemonade.cloud["fireworks"] = {"name": "fireworks", "env_var_set": True}
    assert _fireworks_view(client)["key_hint"] is None


@pytest.fixture
def model_list(monkeypatch):
    """Fireworks' answer to the list check, and the server restart, faked."""
    from gaia.llm import fireworks_known_models as known
    from gaia.llm.providers import fireworks

    state = {"check": fireworks.ModelListCheck(fireworks.ModelListState.REJECTED)}
    state["restarts"], state["keys_checked"] = [], []

    def check(key, **_):
        state["keys_checked"].append(key)
        return state["check"]

    monkeypatch.setattr(fireworks, "check_model_list", check)
    monkeypatch.setattr(
        known, "use_known_models", lambda _: state["restarts"].append(1)
    )
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.gaia_runs_lemonade",
        lambda *a: state.get("own", True),
    )
    monkeypatch.setattr(
        "gaia.llm.lemonade_tls.ca_store_problem", lambda **_: state.get("ca_problem")
    )
    return state


def _list_failing():
    from gaia.llm.providers.fireworks import ModelListCheck, ModelListState

    return ModelListCheck(ModelListState.FAILING, "HTTP 500: Error listing")


def test_a_failing_model_list_keeps_the_key_and_serves_known_models(
    client, lemonade, keys, model_list
):
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    model_list["check"] = _list_failing()
    lemonade.cloud["fireworks"] = {"name": "fireworks", "models_discovered": 9}
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 200
    assert resp.json()["remembered"] is True
    assert keys["remembered"] == [("fireworks", KEY)]
    assert model_list["restarts"] == [1]
    assert KEY not in resp.text


def test_a_failing_list_on_a_system_server_blames_fireworks_not_the_key(
    client, lemonade, keys, model_list
):
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    model_list.update(check=_list_failing(), own=False)
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 503
    detail = resp.json()["detail"]
    assert "HTTP 500" in detail and "did not reject" in detail
    assert keys["remembered"] == [("fireworks", KEY)]
    assert model_list["restarts"] == []
    assert KEY not in resp.text


def test_a_stored_key_is_checked_when_no_models_come_back(
    client, lemonade, keys, model_list
):
    keys["stored"]["fireworks"] = KEY
    model_list["check"] = _list_failing()
    client.post("/api/providers/fireworks/connect", json={})
    assert model_list["keys_checked"] == [KEY]
    assert model_list["restarts"] == [1]


def test_reconnect_outage_replays_a_saved_key_and_keeps_it(
    client, lemonade, keys, model_list, monkeypatch
):
    from gaia.llm import fireworks_known_models as known

    monkeypatch.setenv("FIREWORKS_API_KEY", ENV_KEY)
    keys["stored"]["fireworks"] = KEY
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    model_list["check"] = _list_failing()

    def serve_known_models(_):
        model_list["restarts"].append(1)
        lemonade.cloud["fireworks"]["models_discovered"] = True

    monkeypatch.setattr(known, "use_known_models", serve_known_models)

    resp = client.post("/api/providers/fireworks/connect", json={})

    assert resp.status_code == 200, resp.text
    assert model_list["keys_checked"] == [KEY]
    assert model_list["restarts"] == [1]
    assert keys["remembered"] == [("fireworks", KEY)]
    assert keys["stored"]["fireworks"] == KEY
    assert ENV_KEY not in resp.text


def test_a_key_fireworks_accepts_is_not_blamed_when_discovery_fails(
    client, lemonade, keys, model_list
):
    from gaia.llm.providers.fireworks import ModelListCheck, ModelListState

    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    model_list["check"] = ModelListCheck(ModelListState.OK)
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert "accepted that key" in detail
    assert "did not accept" not in detail


@pytest.mark.parametrize("own_server", [True, False])
def test_a_key_accepted_without_models_names_the_log_to_read(
    client, lemonade, keys, model_list, monkeypatch, tmp_path, own_server
):
    from gaia.llm import lemonade_client
    from gaia.llm.providers.fireworks import ModelListCheck, ModelListState

    log = tmp_path / "lemonade" / "lemond.log"
    monkeypatch.setattr(
        lemonade_client,
        "embedded_lemonade_log_path",
        lambda base_url=None: log if own_server else None,
    )
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    model_list["check"] = ModelListCheck(ModelListState.OK)

    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})

    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert "paste the key again" in detail
    if own_server:
        assert str(log) in detail
    else:
        assert "model server's log" in detail


def test_a_missing_ca_file_is_named_instead_of_the_key(
    client, lemonade, keys, model_list
):
    problem = "This PC's certificate store has no /etc/ssl/certs/ca-certificates.crt"
    model_list["ca_problem"] = problem
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 503
    assert resp.json()["detail"] == problem
    assert model_list["keys_checked"] == []


def test_a_missing_ca_file_lemond_was_given_is_not_blamed(
    client, lemonade, keys, model_list, monkeypatch
):
    """#7226: lemond runs with the file supplied, so a key with no models is
    judged by the key check, not the host's store."""
    from gaia.llm.lemonade_embedded import EmbeddedLemonade

    monkeypatch.setattr(
        EmbeddedLemonade, "_read_state", lambda self: {"ca_supplied": True}
    )
    model_list["ca_problem"] = "should not be shown"
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 401
    assert "did not accept that key" in resp.json()["detail"]
    assert model_list["keys_checked"] == [KEY]


def test_a_missing_ca_file_on_the_users_own_server_is_not_claimed(
    client, lemonade, keys, model_list
):
    model_list["own"] = False
    model_list["ca_problem"] = "should not be shown"
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 401
    assert "did not accept that key" in resp.json()["detail"]


def test_connect_drops_a_key_that_discovers_no_models(
    client, lemonade, keys, model_list
):
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 401
    assert "did not accept that key" in resp.json()["detail"]
    assert "DELETE" in [c["method"] for c in lemonade.calls]
    assert lemonade.call("DELETE", "cloud/auth/fireworks")
    assert keys["remembered"] == []
    assert KEY not in resp.text


@pytest.mark.parametrize("status", [401, 403])
def test_connect_rejected_key_is_401(client, lemonade, keys, status):
    lemonade.answers[("POST", "cloud/auth")] = (status, {"error": {"message": KEY}})
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 401
    assert "rejected the key" in resp.json()["detail"]
    assert KEY not in resp.text
    assert keys["remembered"] == []


def test_connect_environment_key_wins_409(client, lemonade, keys):
    lemonade.answers[("POST", "cloud/auth")] = (409, {})
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 409
    assert "LEMONADE_FIREWORKS_API_KEY" in resp.json()["detail"]
    assert "already in your provider list" in resp.json()["detail"]


def test_connect_tags_the_os_prompt_409_so_only_it_is_retried(client, lemonade, keys):
    lemonade.cloud["fireworks"] = {"name": "fireworks"}
    keys["ensure_result"] = credential_wait.CredentialStoreWaiting(
        "macOS is asking GAIA for keychain access."
    )
    resp = client.post("/api/providers/fireworks/connect", json={})
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == {
        "status": "os_prompt_waiting",
        "message": "macOS is asking GAIA for keychain access.",
    }


def test_connect_refusals_carry_no_waiting_tag(client, lemonade, keys):
    lemonade.answers[("POST", "cloud/auth")] = (409, {})
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 409
    assert isinstance(resp.json()["detail"], str)


def test_connect_old_lemonade_409(client, lemonade, keys):
    lemonade.answers[("POST", "install")] = (404, {})
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 409
    assert "oldest version GAIA supports" in resp.json()["detail"]
    assert "cloud/auth" not in lemonade.paths()


def test_connect_unregistered_provider_names_settings_not_a_command(
    client, lemonade, keys
):
    lemonade.answers[("POST", "cloud/auth")] = (
        404,
        {
            "error": {
                "message": (
                    "Cloud provider 'fireworks' is not installed. Call POST "
                    "/v1/install with backend=cloud, provider, and base_url first."
                ),
                "type": "invalid_request",
            }
        },
    )
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert "no cloud provider registered" in detail
    assert "Settings > Models > Model provider" in detail
    assert "connect it again" in detail
    assert "older than" not in detail
    assert "gaia gateway install" not in detail
    assert "TUI" not in detail
    assert "/gateway" not in detail


def test_connect_install_404_with_the_marker_keeps_the_version_hint(
    client, lemonade, keys
):
    lemonade.answers[("POST", "install")] = (
        404,
        {
            "error": {
                "message": (
                    "Cloud provider 'fireworks' is not installed. Call POST "
                    "/v1/install with backend=cloud, provider, and base_url first."
                ),
                "type": "invalid_request",
            }
        },
    )
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert "oldest version GAIA supports" in detail
    assert "no cloud provider registered" not in detail
    assert "cloud/auth" not in lemonade.paths()


def test_cloud_error_other_404_keeps_lemonades_detail():
    err = providers._cloud_error(
        "fireworks",
        404,
        {"error": {"message": "provider is misconfigured", "type": "invalid_request"}},
    )
    assert err.status == 502
    assert "provider is misconfigured" in str(err)
    assert "oldest version GAIA supports" not in str(err)
    assert "no cloud provider registered" not in str(err)


def test_connect_never_echoes_lemonade_errors_about_the_key(
    client, lemonade, keys, caplog
):
    lemonade.answers[("POST", "cloud/auth")] = (
        500,
        {"error": {"message": f"bad key {KEY}"}},
    )
    with caplog.at_level(logging.DEBUG):
        resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 502
    assert "HTTP 500" in resp.json()["detail"]
    assert KEY not in resp.text
    assert KEY not in caplog.text


def test_connect_install_errors_are_named(client, lemonade, keys):
    lemonade.answers[("POST", "install")] = (500, {"error": {"message": "disk full"}})
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 502
    assert "disk full" in resp.json()["detail"]


def test_connect_refuses_a_key_over_the_tunnel(client, lemonade, keys):
    resp = client.post(
        "/api/providers/fireworks/connect",
        json={"api_key": KEY},
        headers={"X-Forwarded-For": "203.0.113.9"},
    )
    assert resp.status_code == 403
    assert lemonade.calls == []
    assert KEY not in resp.text


def test_connect_without_a_key_over_the_tunnel_is_allowed(client, lemonade, keys):
    lemonade.cloud["fireworks"] = {
        "name": "fireworks",
        "runtime_key_set": True,
        "models_discovered": True,
    }
    resp = client.post(
        "/api/providers/fireworks/connect",
        json={},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert resp.status_code == 200, resp.text
    assert keys["ensure"] == ["fireworks"]
    assert "cloud/auth" not in lemonade.paths()


def test_connect_refuses_a_remote_lemonade(client, lemonade, keys, monkeypatch):
    monkeypatch.setattr(providers, "_base_url", lambda: "http://10.0.0.5:13305/api/v1")
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 409
    assert "not on this PC" in resp.json()["detail"]
    assert lemonade.calls == []


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_loopback_hosts_are_local(host):
    providers._require_loopback(f"http://{host}:13305/api/v1")


def test_connect_blank_key_replays_the_stored_one(client, lemonade, keys):
    lemonade.cloud["fireworks"] = {"name": "fireworks", "models_discovered": True}
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": "  "})
    assert resp.status_code == 200
    assert keys["ensure"] == ["fireworks"]
    assert resp.json()["remembered"] is False


def test_connect_blank_key_while_a_keychain_prompt_is_open_says_so(
    client, lemonade, keys, keychain_prompt
):
    lemonade.cloud["fireworks"] = {"name": "fireworks", "models_discovered": True}
    keys["stored"]["fireworks"] = KEY

    resp = client.post("/api/providers/fireworks/connect", json={})
    _answered_with_the_dialog_open(keychain_prompt)
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["status"] == "os_prompt_waiting"
    assert "Look for a system dialog" in resp.json()["detail"]["message"]

    keychain_prompt["answered"].set()
    _wait_for_reads_to_drain()
    resp = client.post("/api/providers/fireworks/connect", json={})
    assert resp.status_code == 200, resp.text


def test_connect_blank_key_replay_failure_is_502(client, lemonade, keys):
    keys["ensure_result"] = CloudKeyError("Lemonade is not reachable")
    resp = client.post("/api/providers/fireworks/connect", json={})
    assert resp.status_code == 502


def test_connect_registered_without_models_is_401(client, lemonade, keys):
    resp = client.post("/api/providers/fireworks/connect", json={})
    assert resp.status_code == 401
    assert "discovered no models" in resp.json()["detail"]


def test_connect_local_and_unknown(client, lemonade, keys):
    assert client.post("/api/providers/local/connect", json={}).status_code == 422
    assert client.post("/api/providers/openai/connect", json={}).status_code == 404
    assert lemonade.calls == []


# ── DELETE /api/providers/{p}/key ──────────────────────────────────────────


def test_forget_key_clears_lemonade_and_the_store(client, lemonade, keys):
    keys["stored"]["fireworks"] = KEY
    resp = client.delete("/api/providers/fireworks/key")
    assert resp.status_code == 200
    assert resp.json() == {"removed": True}
    assert lemonade.paths("DELETE") == ["cloud/auth/fireworks"]
    assert "fireworks" not in keys["stored"]


def test_forget_key_tolerates_a_lemonade_without_one(client, lemonade, keys):
    lemonade.answers[("DELETE", "cloud/auth/amd")] = (404, {})
    resp = client.delete("/api/providers/amd/key")
    assert resp.json() == {"removed": False}


def test_forget_key_lemonade_error_is_502(client, lemonade, keys):
    lemonade.answers[("DELETE", "cloud/auth/fireworks")] = (500, {})
    keys["stored"]["fireworks"] = KEY
    resp = client.delete("/api/providers/fireworks/key")
    assert resp.status_code == 502
    assert "fireworks" in keys["stored"]


def test_forget_key_store_error_is_503(client, lemonade, keys):
    keys["forget_error"] = ConnectorsError("keyring locked")
    resp = client.delete("/api/providers/fireworks/key")
    assert resp.status_code == 503
    assert "keyring locked" in resp.json()["detail"]


def test_forget_key_local_is_422(client, lemonade, keys):
    assert client.delete("/api/providers/local/key").status_code == 422


# ── GET /api/providers/{p}/models ──────────────────────────────────────────

_CATALOG = [
    {"id": "Qwen3-4B-GGUF", "downloaded": True, "labels": ["tool-calling"]},
    {"id": "Llama-3-8B-GGUF", "downloaded": False, "labels": []},
    {"id": DEFAULT_MODEL_NAME, "downloaded": False, "labels": ["vision"]},
    {"id": "nomic-embed-GGUF", "downloaded": True, "labels": ["embeddings"]},
    {"id": "Whisper-Large", "downloaded": True, "labels": ["transcription"]},
    {"id": "Whisper-RT", "downloaded": True, "labels": ["realtime-transcription"]},
    {"id": "SDXL-Turbo", "downloaded": True, "labels": ["image"]},
    {"id": "bge-reranker", "downloaded": True, "labels": ["Reranker"]},
    {"id": "fireworks.zz-model", "recipe": "cloud", "labels": []},
    {
        "id": "fireworks.accounts/fireworks/models/deepseek-v4p1-flash-1214",
        "recipe": "cloud",
        "labels": [],
    },
    {"id": "fireworks.glm-5p3-flash", "cloud_provider": "fireworks", "labels": []},
    {"id": "fireworks.aa-model", "recipe": "cloud", "labels": []},
    {"id": "fireworks.embed", "recipe": "cloud", "labels": ["embedding"]},
    {"id": "amd.gpt-oss", "recipe": "cloud", "labels": [], "downloaded": True},
]


def test_cloud_models_show_the_providers_window_not_lemonades_4096(client, lemonade):
    # Lemonade v2026.42.1: a cloud model it has "loaded" lists context_length 4096.
    lemonade.models = [
        {
            "id": "fireworks.deepseek-v4p1-flash-1214",
            "recipe": "cloud",
            "labels": [],
            "context_length": 4096,
            "max_context_window": 1048576,
        },
        {
            "id": "fireworks.glm-5p3-flash",
            "recipe": "cloud",
            "labels": [],
            "context_length": 1048576,
            "max_context_window": 1048576,
        },
    ]
    models = client.get("/api/providers/fireworks/models").json()["models"]
    assert {m["id"]: m["context_length"] for m in models} == {
        "fireworks.deepseek-v4p1-flash-1214": 1048576,
        "fireworks.glm-5p3-flash": 1048576,
    }


def test_local_models_show_their_configured_window(client, lemonade):
    lemonade.models = [
        {
            "id": "Qwen3-4B-GGUF",
            "downloaded": True,
            "labels": [],
            "recipe": "llamacpp",
            "context_length": 65536,
            "max_context_window": 262144,
        }
    ]
    models = client.get("/api/providers/local/models").json()["models"]
    (row,) = [m for m in models if m["id"] == "Qwen3-4B-GGUF"]
    assert row["context_length"] == 65536


@pytest.mark.parametrize(
    "skipped,installed,expect_tight",
    [(True, False, False), (False, False, True), (True, True, True)],
)
def test_settings_counts_only_pending_or_installed_search(
    client, lemonade, skipped, installed, expect_tight
):
    from gaia.llm.lemonade_client import (
        DEFAULT_EMBEDDING_MODEL,
        TINY_DEFAULT_MODEL_NAME,
    )

    _write_config(
        {
            "harness_mode": "full",
            "skipped_models": [DEFAULT_EMBEDDING_MODEL] if skipped else [],
        }
    )
    lemonade.answers[("GET", "system-info")] = (
        200,
        {
            "Physical Memory": "16 GB",
            "devices": {
                "amd_gpu": [{"available": True, "integrated": True, "vram_gb": 9.0}]
            },
            "model_storage": {"free_bytes": 500e9},
        },
    )
    lemonade.models = [
        {"id": TINY_DEFAULT_MODEL_NAME, "recipe": "llamacpp", "downloaded": True},
        {
            "id": DEFAULT_EMBEDDING_MODEL.removeprefix("user."),
            "downloaded": installed,
            "labels": ["embeddings"],
        },
    ]
    resp = client.get("/api/providers/local/models")
    assert resp.status_code == 200, resp.text
    chat = next(m for m in resp.json()["models"] if m["id"] == TINY_DEFAULT_MODEL_NAME)
    assert resp.json()["capacity_gb"] == 6.4
    assert resp.json()["memory_gb"] > resp.json()["capacity_gb"]
    assert chat["fits"] and chat["tight"] is expect_tight
    assert lemonade.paths("GET").count("models?show_all=true") == 1


def test_local_models_are_downloaded_chat_models_plus_the_default(client, lemonade):
    lemonade.models = _CATALOG
    resp = client.get("/api/providers/local/models")
    assert resp.status_code == 200
    ids = [m["id"] for m in resp.json()["models"]]
    assert sorted(ids) == sorted([DEFAULT_MODEL_NAME, "Qwen3-4B-GGUF"])
    by_id = {m["id"]: m for m in resp.json()["models"]}
    assert by_id[DEFAULT_MODEL_NAME]["downloaded"] is False
    assert by_id["Qwen3-4B-GGUF"]["rank"] is None


# Lemonade lists the built-in 120B; the 20B is a custom model it does not list
# until a pull registers it.
_GPT_OSS = [
    {"id": "gpt-oss-120b-mxfp-GGUF", "downloaded": False, "labels": ["reasoning"]},
]
_STRIX_128 = {
    "Physical Memory": "128 GB",
    "devices": {"amd_gpu": [{"available": True, "integrated": True, "vram_gb": 96.0}]},
    "model_storage": {"free_bytes": 900e9},
}
_GPU_24 = {
    "Physical Memory": "64 GB",
    "devices": {"amd_gpu": [{"available": True, "integrated": False, "vram_gb": 24.0}]},
    "model_storage": {"free_bytes": 900e9},
}


@pytest.mark.parametrize(
    "info,offered",
    [
        (_STRIX_128, {"user.ggml-gpt-oss-20b-MXFP4-GGUF", "gpt-oss-120b-mxfp-GGUF"}),
        (_GPU_24, {"user.ggml-gpt-oss-20b-MXFP4-GGUF"}),
        # Memory unknown: nothing that might not fit is offered.
        ({"devices": {}}, set()),
    ],
)
def test_gpt_oss_is_offered_for_download_only_where_it_fits(
    client, lemonade, info, offered
):
    lemonade.models = _CATALOG + _GPT_OSS
    lemonade.answers[("GET", "system-info")] = (200, info)
    models = client.get("/api/providers/local/models").json()["models"]
    shown = {m["id"] for m in models if "gpt-oss" in m["id"]}
    assert shown == offered
    assert all(not m["downloaded"] for m in models if m["id"] in offered)


def test_registered_gpt_oss_is_listed_once_under_lemonades_id(client, lemonade):
    lemonade.models = [
        {"id": "ggml-gpt-oss-20b-MXFP4-GGUF", "downloaded": False, "labels": []}
    ]
    lemonade.answers[("GET", "system-info")] = (200, _STRIX_128)
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert [i for i in ids if "oss-20b" in i] == ["ggml-gpt-oss-20b-MXFP4-GGUF"]


def test_a_builtin_this_lemonade_does_not_list_is_not_offered(client, lemonade):
    lemonade.models = []
    lemonade.answers[("GET", "system-info")] = (200, _STRIX_128)
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert ids == ["user.ggml-gpt-oss-20b-MXFP4-GGUF"]


def test_unregistered_gpt_oss_carries_its_size_and_recipe(client, lemonade):
    lemonade.models = []
    lemonade.answers[("GET", "system-info")] = (200, _STRIX_128)
    (row,) = client.get("/api/providers/local/models").json()["models"]
    assert row["id"] == "user.ggml-gpt-oss-20b-MXFP4-GGUF"
    assert (row["recipe"], row["size_gb"], row["fits"]) == ("llamacpp", 12.1, True)
    assert row["state"] == "not_downloaded"


def test_active_does_not_size_optional_models(client, lemonade):
    lemonade.answers[("GET", "system-info")] = (200, _STRIX_128)
    client.get("/api/providers/active")
    assert "system-info" not in lemonade.paths()


def test_local_models_list_verified_first_in_setups_order_and_say_so(client, lemonade):
    """Setup's order and Verified/Untested tags, not the alphabet: an untested
    model whose id sorts first must not lead the list."""
    # Experimental models follow the other verified defaults.
    ladder = [
        *(
            m
            for m in lemonade_client.DEFAULT_MODEL_LADDER
            if m not in lemonade_client.EXPERIMENTAL_CHAT_MODELS
        ),
        *(
            m
            for m in lemonade_client.DEFAULT_MODEL_LADDER
            if m in lemonade_client.EXPERIMENTAL_CHAT_MODELS
        ),
    ]
    lemonade.models = [
        {"id": "Aardvark-7B-GGUF", "downloaded": True, "labels": []},
        *_GPT_OSS,
        *({"id": m, "downloaded": False, "labels": []} for m in sorted(ladder)),
    ]
    lemonade.answers[("GET", "system-info")] = (200, _STRIX_128)
    models = client.get("/api/providers/local/models").json()["models"]
    ids = [m["id"] for m in models]
    assert ids[: len(ladder)] == ladder
    assert ids.index("gpt-oss-120b-mxfp-GGUF") < ids.index("Aardvark-7B-GGUF")
    support = {m["id"]: m["support"] for m in models}
    assert {support[m] for m in ladder} == {"verified"}
    assert support["Aardvark-7B-GGUF"] == "untested"
    assert support["gpt-oss-120b-mxfp-GGUF"] == "untested"


def test_downloaded_gpt_oss_lists_even_when_memory_is_unknown(client, lemonade):
    lemonade.models = [{**_GPT_OSS[0], "downloaded": True}]
    lemonade.answers[("GET", "system-info")] = (200, {"devices": {}})
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert "gpt-oss-120b-mxfp-GGUF" in ids


_NPU_SYSTEM_INFO = {
    "Physical Memory": "32.00 GB",
    "devices": {"amd_npu": {"available": True}},
    "recipes": {"flm": {"backends": {"npu": {"state": "installable"}}}},
}


def test_a_cold_npu_pc_is_offered_gemma_before_lemonade_lists_any_flm_model(
    client, lemonade
):
    lemonade.models = [{"id": "Gemma-4-E4B-it-GGUF", "downloaded": True}]
    lemonade.answers[("GET", "system-info")] = (200, _NPU_SYSTEM_INFO)
    models = client.get("/api/providers/local/models").json()["models"]
    rows = {m["id"]: m for m in models}
    assert rows["gemma4-it-e4b-FLM"]["recipe"] == "flm"
    assert rows["gemma4-it-e4b-FLM"]["size_gb"] == 9.1
    assert rows["gemma4-it-e4b-FLM"]["display_name"] == "Gemma 4 E4B NPU"
    assert rows["gemma4-it-e4b-FLM"]["state"] == "not_downloaded"


def test_a_pc_without_an_npu_is_not_offered_flm_models(client, lemonade):
    lemonade.models = [{"id": "Gemma-4-E4B-it-GGUF", "downloaded": True}]
    lemonade.answers[("GET", "system-info")] = (
        200,
        {"Physical Memory": "32.00 GB", "devices": {}},
    )
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert not [i for i in ids if i.endswith("-FLM")]


def test_a_listed_flm_model_is_not_shown_twice(client, lemonade):
    lemonade.models = [
        {
            "id": "gemma4-it-e4b-FLM",
            "downloaded": True,
            "labels": ["chat"],
            "recipe": "flm",
        }
    ]
    lemonade.answers[("GET", "system-info")] = (200, _NPU_SYSTEM_INFO)
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert ids.count("gemma4-it-e4b-FLM") == 1


@pytest.mark.parametrize(
    "labels",
    [
        ["classification", "systemone"],
        ["video"],
        ["image-to-video", "video"],
        ["3d"],
        ["audio-generation"],
        ["reranking"],
    ],
)
def test_lemonade_models_that_are_not_chat_models_are_not_listed(
    client, lemonade, labels
):
    """Lemonade 2026.51.5 lists classifiers and video models beside chat ones."""
    lemonade.models = [
        {"id": "Julia-1-GGUF", "downloaded": True, "labels": labels},
        {"id": "Gemma-4-E4B-it-GGUF", "downloaded": True, "labels": ["chat"]},
    ]
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert "Julia-1-GGUF" not in ids and "Gemma-4-E4B-it-GGUF" in ids


def test_a_single_turn_flm_build_is_no_chat_model(client, lemonade):
    lemonade.models = [
        {
            "id": "gemma4e-flash-e4b-FLM",
            "downloaded": True,
            "labels": ["chat", "single-turn"],
        }
    ]
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert "gemma4e-flash-e4b-FLM" not in ids


_UNPROVEN_FLM = ("gemma4-it-e2b-FLM", "lfm2-1.2b-FLM", "qwen3.5-4b-FLM")


def _flm_on_disk(*ids):
    return [
        {"id": i, "downloaded": True, "labels": ["chat"], "recipe": "flm"} for i in ids
    ]


def test_downloaded_npu_models_gaia_has_not_proven_are_not_offered(client, lemonade):
    """#7975: every FLM build on the PC was offered as Ready."""
    lemonade.models = _flm_on_disk("gemma4-it-e4b-FLM", *_UNPROVEN_FLM)
    lemonade.answers[("GET", "system-info")] = (200, _NPU_SYSTEM_INFO)
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert "gemma4-it-e4b-FLM" in ids
    for unproven in _UNPROVEN_FLM:
        assert unproven not in ids
    refused = client.post("/api/providers/select", json={"model": "lfm2-1.2b-FLM"})
    assert refused.status_code == 409


def test_an_unproven_npu_model_the_user_already_chose_still_lists(client, lemonade):
    """A choice saved before it was withdrawn still loads."""
    _write_config({"last_model": "lfm2-1.2b-FLM", "default_model": "qwen3.5-4b-FLM"})
    lemonade.models = _flm_on_disk(*_UNPROVEN_FLM)
    lemonade.answers[("GET", "system-info")] = (200, _NPU_SYSTEM_INFO)
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert "lfm2-1.2b-FLM" in ids
    assert "qwen3.5-4b-FLM" in ids
    assert "gemma4-it-e2b-FLM" not in ids


_QWEN4_NPU = "qwen4-35b-a3b-FLM"
_BIG_NPU_SYSTEM_INFO = {**_NPU_SYSTEM_INFO, "Physical Memory": "64.00 GB"}
_QWEN4_NPU_LISTED = {
    "id": _QWEN4_NPU,
    "downloaded": False,
    "labels": ["chat", "vision", "tool-calling"],
    "recipe": "flm",
    # Lemonade lists the part the NPU loads, not the 45 GB download.
    "size": 25.0,
}


def test_a_big_npu_pc_is_offered_qwen4_npu_as_untested(client, lemonade):
    _write_config({"experimental_backends": True})
    lemonade.models = [
        {"id": "Gemma-4-E4B-it-GGUF", "downloaded": True},
        _QWEN4_NPU_LISTED,
    ]
    lemonade.answers[("GET", "system-info")] = (200, _BIG_NPU_SYSTEM_INFO)
    models = client.get("/api/providers/local/models").json()["models"]
    rows = {m["id"]: m for m in models}
    qwen = rows[_QWEN4_NPU]
    assert qwen["display_name"] == "Qwen4 35B A3B NPU"
    assert (qwen["recipe"], qwen["state"]) == ("flm", "not_downloaded")
    assert qwen["support"] == "untested" and qwen["backend_untested"]
    assert not rows["gemma4-it-e4b-FLM"]["backend_untested"]
    assert qwen["size_gb"] == 45.0
    assert rows["gemma4-it-e4b-FLM"]["support"] == "verified"
    # Untested models sort after the verified ones, so it is never the first pick.
    ids = [m["id"] for m in models]
    assert ids.index("gemma4-it-e4b-FLM") < ids.index(_QWEN4_NPU)


@pytest.mark.parametrize("downloaded", [False, True])
def test_qwen4_npu_waits_for_experimental_backends(client, lemonade, downloaded):
    """Unproven: neither listed nor selectable until the user opts in."""
    lemonade.models = [
        {"id": "Gemma-4-E4B-it-GGUF", "downloaded": True},
        {**_QWEN4_NPU_LISTED, "downloaded": downloaded},
    ]
    lemonade.answers[("GET", "system-info")] = (200, _BIG_NPU_SYSTEM_INFO)
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert _QWEN4_NPU not in ids
    assert "gemma4-it-e4b-FLM" in ids
    resp = client.post("/api/providers/select", json={"model": _QWEN4_NPU})
    assert resp.status_code == 409, resp.text


def test_a_saved_qwen4_npu_stays_listed_with_experimental_backends_off(
    client, lemonade
):
    _write_config({"last_model": _QWEN4_NPU})
    lemonade.models = [{**_QWEN4_NPU_LISTED, "downloaded": True}]
    lemonade.answers[("GET", "system-info")] = (200, _BIG_NPU_SYSTEM_INFO)
    rows = {
        m["id"]: m for m in client.get("/api/providers/local/models").json()["models"]
    }
    assert rows[_QWEN4_NPU]["backend_untested"]


def test_qwen4_npu_is_not_offered_until_lemonade_lists_it(client, lemonade):
    """Lemonade before 2026.51.5 has no such model: the download could only fail."""
    _write_config({"experimental_backends": True})
    lemonade.models = [{"id": "Gemma-4-E4B-it-GGUF", "downloaded": True}]
    lemonade.answers[("GET", "system-info")] = (200, _BIG_NPU_SYSTEM_INFO)
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert _QWEN4_NPU not in ids
    assert "gemma4-it-e4b-FLM" in ids


@pytest.mark.parametrize("ram", ["16.00 GB", "32.00 GB", "48.00 GB"])
def test_qwen4_npu_is_not_offered_below_a_64gb_pc(client, lemonade, ram):
    """It would download 45 GB and then fail to load."""
    _write_config({"experimental_backends": True})
    lemonade.models = [_QWEN4_NPU_LISTED]
    lemonade.answers[("GET", "system-info")] = (
        200,
        {**_NPU_SYSTEM_INFO, "Physical Memory": ram},
    )
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert _QWEN4_NPU not in ids


def test_local_models_keep_chat_models_that_also_take_audio(client, lemonade):
    lemonade.models = [
        {"id": "gemma4-it-e4b-FLM", "downloaded": True, "labels": ["chat", "audio"]},
        {"id": "audio-only-FLM", "downloaded": True, "labels": ["audio"]},
        {
            "id": "Whisper-Large-v3-Turbo",
            "downloaded": True,
            "labels": ["Audio", "Transcription"],
        },
        {"id": "nomic-embed-text", "downloaded": True, "labels": ["embeddings"]},
        {"id": "kokoro-v1", "downloaded": True, "labels": ["tts"]},
    ]
    ids = [m["id"] for m in client.get("/api/providers/local/models").json()["models"]]
    assert "gemma4-it-e4b-FLM" in ids
    for non_chat in (
        "audio-only-FLM",
        "Whisper-Large-v3-Turbo",
        "nomic-embed-text",
        "kokoro-v1",
    ):
        assert non_chat not in ids


def test_cloud_picker_reads_the_exact_models_last_provider_reply(
    client, lemonade, tmp_path, monkeypatch
):
    from gaia.llm import gateway

    monkeypatch.setattr(gateway, "GATEWAY_STATE_FILE", tmp_path / "gateway.json")
    lemonade.models = _CATALOG
    path = "/api/providers/fireworks/models"
    model = "fireworks.aa-model"
    gateway.mark_model_unavailable(model)
    gateway.mark_model_unavailable("amd.zz-model")
    gateway.mark_model_unavailable("fireworks.zz-model", 403)
    rows = client.get(path).json()["models"]
    assert [r["id"] for r in rows if r.get("provider_missing")] == [model]

    gateway.clear_model_unavailable(model)
    rows = client.get(path).json()["models"]
    assert not any(r.get("provider_missing") for r in rows)


def test_cloud_models_are_prefixed_and_ranked_first(client, lemonade):
    lemonade.models = _CATALOG
    models = client.get("/api/providers/fireworks/models").json()["models"]
    assert [m["id"] for m in models] == [
        "fireworks.accounts/fireworks/models/deepseek-v4p1-flash-1214",
        "fireworks.glm-5p3-flash",
        "fireworks.aa-model",
        "fireworks.zz-model",
    ]
    first = models[0]
    assert (first["rank"], first["note"]) == (2, "fastest")
    assert first["evidence"] == RECOMMENDED_MODELS[1].evidence
    assert first["downloaded"] is True
    assert models[1]["rank"] == 3
    assert models[2]["note"] is None and models[2]["evidence"] is None


def test_amd_models_only(client, lemonade):
    lemonade.models = _CATALOG
    models = client.get("/api/providers/amd/models").json()["models"]
    assert [m["id"] for m in models] == ["amd.gpt-oss"]


def test_amd_models_rank_the_gateway_preference_first(client, lemonade):
    lemonade.models = [
        {"id": f"amd.{name}", "recipe": "cloud", "labels": ["cloud", "chat"]}
        for name in ("Claude-Haiku-4.5", "Gemma-4-31B", "DeepSeek-V4.1-Flash")
    ]
    models = client.get("/api/providers/amd/models").json()["models"]
    assert [(m["id"], m["rank"]) for m in models] == [
        ("amd.DeepSeek-V4.1-Flash", 1),
        ("amd.Gemma-4-31B", 2),
        ("amd.Claude-Haiku-4.5", None),
    ]
    assert models[0]["note"] == "recommended" and models[2]["note"] is None


def test_models_lemonade_error_is_502(client, lemonade):
    lemonade.answers[("GET", "models?show_all=true")] = (500, {})
    resp = client.get("/api/providers/fireworks/models")
    assert resp.status_code == 502


def test_models_unknown_provider_is_404(client, lemonade):
    assert client.get("/api/providers/nope/models").status_code == 404


# ── POST /api/providers/select ─────────────────────────────────────────────


def test_select_remembers_the_model_and_keeps_other_config(client, lemonade, keys, db):
    _write_config({"full_access": True, "written_by_tui": {"x": 1}})
    lemonade.models = _CATALOG
    resp = client.post("/api/providers/select", json={"model": "fireworks.aa-model"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["model"] == "fireworks.aa-model"
    assert resp.json()["is_default"] is False
    assert db.get_setting("custom_model") == "fireworks.aa-model"
    assert _config() == {
        "full_access": True,
        "written_by_tui": {"x": 1},
        "last_provider": "fireworks",
        "last_model": "fireworks.aa-model",
        # The run mode follows the model, and remembers a non-default pick.
        "run_mode": "cloud",
        "run_profiles": {"cloud": {"chat": "fireworks.aa-model"}},
    }
    assert keys["ensure"] == ["fireworks"]


def test_select_local_model(client, lemonade, keys, db):
    lemonade.models = _CATALOG
    resp = client.post("/api/providers/select", json={"model": "Qwen3-4B-GGUF"})
    assert resp.status_code == 200
    assert _config()["last_provider"] == "local"
    assert keys["ensure"] == []


def test_picking_a_local_model_starts_loading_it(
    client, lemonade, keys, db, monkeypatch
):
    from gaia.ui import warmup

    asked = []
    monkeypatch.setattr(
        warmup,
        "request_warm_up",
        lambda reason, fresh=False, model=None: asked.append((fresh, model)),
    )
    lemonade.models = _CATALOG
    assert (
        client.post(
            "/api/providers/select", json={"model": "Qwen3-4B-GGUF"}
        ).status_code
        == 200
    )
    assert asked == [(True, "Qwen3-4B-GGUF")]


def test_picking_a_cloud_model_loads_nothing_here(
    client, lemonade, keys, db, monkeypatch
):
    from gaia.ui import warmup

    asked = []
    monkeypatch.setattr(
        warmup,
        "request_warm_up",
        lambda reason, fresh=False, model=None: asked.append(fresh),
    )
    lemonade.models = _CATALOG
    resp = client.post("/api/providers/select", json={"model": "fireworks.aa-model"})
    assert resp.status_code == 200, resp.text
    assert asked == []


def test_a_picked_npu_model_is_the_model_after_a_restart(client, lemonade, keys, db):
    npu = "gemma4-it-e4b-FLM"
    lemonade.models = [
        *_CATALOG,
        {"id": npu, "downloaded": True, "recipe": "flm", "labels": ["tool-calling"]},
    ]
    assert client.post("/api/providers/select", json={"model": npu}).status_code == 200
    # A restart: a new backend run, nothing chosen yet in it.
    providers.reset_restore_state()
    db.set_setting("custom_model", None)
    body = client.get("/api/providers/active").json()
    assert body["restore"]["status"] == "restored"
    assert body["model"] == npu
    assert db.get_setting("custom_model") == npu


_NPU = "gemma4-it-e4b-FLM"


@pytest.fixture
def npu_blocked(lemonade, monkeypatch):
    """Fedora with a Ryzen AI NPU whose locked-memory limit is still 8 MB."""
    monkeypatch.setattr(npu_linux, "_on_linux", lambda: True)
    monkeypatch.setattr(npu_linux, "problems", lambda: list(MEMLOCK))
    monkeypatch.setattr(npu_linux, "_reported_npu_is_this_pcs", lambda: True)
    lemonade.models = [
        *_CATALOG,
        {"id": _NPU, "downloaded": True, "recipe": "flm", "labels": ["tool-calling"]},
    ]
    lemonade.answers[("GET", "system-info")] = (200, linux_system_info())
    return lemonade


def test_settings_lists_the_blocked_npu_model_as_unavailable(client, npu_blocked):
    models = client.get("/api/providers/local/models").json()["models"]
    row = next(m for m in models if m["id"] == _NPU)
    assert row["available"] is False
    assert "8 MB" in row["unavailable_reason"]


def test_select_refuses_a_model_settings_lists_as_unavailable(
    client, npu_blocked, keys, db
):
    """The Settings list said the NPU couldn't run; Use must not pick it anyway."""
    resp = client.post("/api/providers/select", json={"model": _NPU})
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert "locked-memory limit" in detail and "8 MB" in detail
    assert db.get_setting("custom_model") is None
    assert not config_mod.GAIA_CONFIG_FILE.exists()


def test_restore_does_not_bring_back_a_model_that_cannot_run(
    client, npu_blocked, keys, db
):
    _write_config({"last_model": _NPU})
    body = client.get("/api/providers/active").json()
    assert body["restore"]["status"] == "failed"
    message = body["restore"]["message"]
    assert "locked-memory limit" in message and "8 MB" in message
    assert db.get_setting("custom_model") is None


def test_local_unavailable_reason_matches_the_settings_list(npu_blocked):
    assert "8 MB" in providers.local_unavailable_reason(_NPU)
    assert providers.local_unavailable_reason("Qwen3-4B-GGUF") is None


def test_a_loaded_npu_model_is_never_reported_unrunnable(npu_blocked):
    npu_blocked.answers[("GET", "health")] = (
        200,
        {"all_models_loaded": [{"model_name": _NPU, "recipe": "flm"}]},
    )
    assert providers.local_unavailable_reason(_NPU) is None


_QWEN_35B = "Qwen4-35B-A3B-GGUF"
_PC_16GB = {
    "Physical Memory": "16.00 GB",
    "devices": {},
    "model_storage": {"free_bytes": 900e9},
    "recipes": {
        "llamacpp": {"backends": {"vulkan": {"state": "installed"}}},
    },
}


@pytest.fixture
def qwen_on_16gb(lemonade):
    """Qwen3.6 35B downloaded on a 16 GB PC: it may not fit, but llama.cpp runs."""
    lemonade.models = [
        *_CATALOG,
        {"id": _QWEN_35B, "downloaded": True, "recipe": "llamacpp", "labels": []},
    ]
    lemonade.answers[("GET", "system-info")] = (200, _PC_16GB)
    return lemonade


def test_settings_still_flags_a_model_that_may_not_fit_in_memory(client, qwen_on_16gb):
    models = client.get("/api/providers/local/models").json()["models"]
    row = next(m for m in models if m["id"] == _QWEN_35B)
    assert row["fits"] is False
    assert "needs about" in row["unavailable_reason"]


def test_select_does_not_refuse_a_model_that_only_may_not_fit_in_memory(
    client, qwen_on_16gb, keys, db
):
    """A memory estimate is a caveat to accept, never a refusal."""
    resp = client.post("/api/providers/select", json={"model": _QWEN_35B})
    assert resp.status_code == 200, resp.text
    assert db.get_setting("custom_model") == _QWEN_35B
    assert _config()["last_model"] == _QWEN_35B


def test_restore_brings_back_a_model_that_only_may_not_fit_in_memory(
    client, qwen_on_16gb, keys, db
):
    _write_config({"last_model": _QWEN_35B})
    body = client.get("/api/providers/active").json()
    assert body["restore"]["status"] == "restored"
    assert db.get_setting("custom_model") == _QWEN_35B


def test_select_refuses_a_model_no_backend_here_can_run(client, qwen_on_16gb, keys, db):
    qwen_on_16gb.answers[("GET", "system-info")] = (
        200,
        {**_PC_16GB, "unavailable_recipes": ["llamacpp"]},
    )
    resp = client.post("/api/providers/select", json={"model": _QWEN_35B})
    assert resp.status_code == 409
    assert "cannot run llamacpp models" in resp.json()["detail"]
    assert db.get_setting("custom_model") is None


def test_an_npu_model_that_only_may_not_fit_is_not_refused(lemonade, monkeypatch):
    """A ready NPU with less RAM than the model's estimate: a caveat, not a refusal."""
    monkeypatch.setattr(npu_linux, "_on_linux", lambda: False)
    lemonade.models = [
        {"id": _NPU, "downloaded": True, "recipe": "flm", "labels": ["tool-calling"]}
    ]
    info = linux_system_info(flm_state="installed")
    info["Physical Memory"] = "4.00 GB"
    lemonade.answers[("GET", "system-info")] = (200, info)
    (row,) = [
        r
        for r in providers._annotate_local(
            providers._list_models(providers.LOCAL, offer_optional=False),
            preferred_backend=None,
            speeds={},
        )[0]
        if r["id"] == _NPU
    ]
    assert row["fits"] is False
    assert providers.local_unavailable_reason(_NPU) is None


def test_a_pc_without_an_npu_refuses_an_npu_model(lemonade):
    lemonade.models = [
        {"id": _NPU, "downloaded": True, "recipe": "flm", "labels": ["tool-calling"]}
    ]
    lemonade.answers[("GET", "system-info")] = (
        200,
        {**_PC_16GB, "unavailable_recipes": ["flm"]},
    )
    assert "cannot run flm models" in providers.local_unavailable_reason(_NPU)


def test_restore_waits_when_lemonade_answers_system_info_with_a_5xx(
    client, qwen_on_16gb, keys, db
):
    """A server error is not an answer about the model: ask again, don't fail."""
    _write_config({"last_model": _QWEN_35B})
    qwen_on_16gb.answers[("GET", "system-info")] = (500, {})
    body = client.get("/api/providers/active").json()
    assert body["restore"]["status"] == "pending"
    assert db.get_setting("custom_model") is None
    qwen_on_16gb.answers[("GET", "system-info")] = (200, _PC_16GB)
    assert client.get("/api/providers/active").json()["restore"]["status"] == (
        "restored"
    )


def test_restore_waits_when_lemonade_answers_the_model_list_with_a_5xx(
    client, lemonade, keys, db
):
    """A proxy in front of a stopped server answers 502; that isn't a verdict either."""
    model = "fireworks.accounts/fireworks/models/glm-5p3-flash"
    _write_config({"last_model": model})
    lemonade.models = _cloud_models()
    lemonade.answers[("GET", "models?show_all=true")] = (502, {})
    body = client.get("/api/providers/active").json()
    assert body["restore"] == {"status": "pending", "message": None}
    del lemonade.answers[("GET", "models?show_all=true")]
    assert client.get("/api/providers/active").json()["restore"]["status"] == (
        "restored"
    )


def test_select_supersedes_a_failed_restore_notice(client, lemonade, keys, db):
    _write_config({"last_model": "fireworks.gone-model"})
    lemonade.models = _CATALOG
    failed = client.get("/api/providers/active").json()["restore"]
    assert failed["status"] == "failed"

    assert (
        client.post("/api/providers/select", json={"model": "Qwen3-4B-GGUF"})
    ).status_code == 200
    after = client.get("/api/providers/active").json()
    assert after["restore"] == {"status": "none", "message": None}
    assert after["model"] == "Qwen3-4B-GGUF"


def test_a_refused_select_keeps_the_restore_notice(client, lemonade, keys, db):
    _write_config({"last_model": "fireworks.gone-model"})
    lemonade.models = _CATALOG
    client.get("/api/providers/active")
    client.post("/api/providers/select", json={"model": "Llama-3-8B-GGUF"})
    assert client.get("/api/providers/active").json()["restore"]["status"] == "failed"


def test_select_unavailable_model_is_409_and_changes_nothing(
    client, lemonade, keys, db
):
    lemonade.models = _CATALOG
    resp = client.post("/api/providers/select", json={"model": "Llama-3-8B-GGUF"})
    assert resp.status_code == 409
    assert "Llama-3-8B-GGUF" in resp.json()["detail"]
    assert db.get_setting("custom_model") is None
    assert not config_mod.GAIA_CONFIG_FILE.exists()


def test_select_empty_model_is_422(client, lemonade, keys):
    assert client.post("/api/providers/select", json={"model": " "}).status_code == 422


def test_select_with_corrupt_config_is_500(client, lemonade, keys, db):
    config_mod.GAIA_CONFIG_FILE.write_text("{bad", encoding="utf-8")
    lemonade.models = _CATALOG
    resp = client.post("/api/providers/select", json={"model": "Qwen3-4B-GGUF"})
    assert resp.status_code == 500
    assert "not valid JSON" in resp.json()["detail"]
    assert db.get_setting("custom_model") is None


# ── helpers ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "model_id,provider,label",
    [
        ("fireworks.glm-5p3-flash", "fireworks", "glm-5p3-flash · Fireworks AI"),
        ("amd.gpt-oss", "amd", "gpt-oss · AMD LLM Gateway"),
        ("Qwen3.5-35B-A3B-GGUF", "local", "Qwen3.5-35B-A3B-GGUF · local"),
    ],
)
def test_provider_of_and_label(model_id, provider, label):
    assert providers.provider_of(model_id) == provider
    assert providers.model_label(model_id) == label


def test_rank_matches_both_cloud_id_forms():
    assert rank("fireworks.accounts/fireworks/models/deepseek-v4p1-flash-1214")[0] == 2
    assert rank("fireworks.deepseek-v4p1-flash-1214")[0] == 2
    assert rank("amd.deepseek-v4p1-flash-1214") is None
    assert rank("deepseek-v4p1-flash-1214") is None


# ── Drift against the TUI ──────────────────────────────────────────────────

_GO_FIELD = re.compile(r'(\w+):\s*"((?:[^"\\]|\\.)*)"')


def _go_recommended_models():
    text = CLOUD_GO.read_text(encoding="utf-8")
    start = text.index("var RecommendedModels = []Recommendation{")
    end = text.index("\n}\n", start)
    body = text[start + len("var RecommendedModels = []Recommendation{") : end]
    entries = []
    for block in re.findall(r"\{([^{}]*)\}", body):
        fields = {k: json.loads(f'"{v}"') for k, v in _GO_FIELD.findall(block)}
        entries.append(
            (fields["ID"], fields.get("Note", ""), fields.get("Evidence", ""))
        )
    return entries


def test_recommended_models_match_the_tui():
    go = _go_recommended_models()
    assert go, f"parsed no RecommendedModels from {CLOUD_GO}"
    py = [(r.id, r.note, r.evidence) for r in RECOMMENDED_MODELS]
    assert py == go, (
        "gaia.llm.recommended_models.RECOMMENDED_MODELS drifted from "
        "RecommendedModels in tui/internal/lemonade/cloud.go; edit both together."
    )


# ── Remote Lemonade and a server still starting ────────────────────────────


def test_list_never_replays_a_stored_key_to_a_remote_lemonade(
    client, lemonade, keys, monkeypatch
):
    lemonade.cloud["fireworks"] = {"name": "fireworks"}
    keys["stored"]["fireworks"] = KEY
    monkeypatch.setattr(providers, "_base_url", lambda: "http://10.0.0.5:13305/api/v1")
    monkeypatch.setattr(providers, "_cloud_entries", lambda: lemonade.cloud)
    fw = client.get("/api/providers").json()["providers"][1]
    assert keys["ensure"] == []
    assert "not on this PC" in fw["error"]


def test_restore_waits_for_a_starting_server_instead_of_failing(
    client, lemonade, keys, db
):
    _write_config({"last_model": DEFAULT_MODEL_NAME})
    lemonade.down = True
    first = client.get("/api/providers/active").json()
    assert first["restore"] == {"status": "pending", "message": None}

    lemonade.down = False
    lemonade.models = [{"id": DEFAULT_MODEL_NAME, "downloaded": True, "labels": []}]
    second = client.get("/api/providers/active").json()
    assert second["restore"]["status"] == "restored"
    assert db.get_setting("custom_model") == DEFAULT_MODEL_NAME
    # The default was going to run anyway, so there is nothing to announce.
    assert second["restore"]["message"] is None


def test_restoring_a_different_model_says_so(client, lemonade, keys, db):
    model = "fireworks.accounts/fireworks/models/glm-5p3-flash"
    _write_config({"last_model": model})
    lemonade.models = _cloud_models()
    body = client.get("/api/providers/active").json()
    assert body["restore"] == {
        "status": "restored",
        "message": "Restored your last model.",
    }


def test_restore_of_a_cloud_model_never_goes_to_a_remote_lemonade(
    client, lemonade, keys, db, monkeypatch
):
    _write_config({"last_model": "fireworks.glm-5p3-flash"})
    monkeypatch.setattr(providers, "_base_url", lambda: "http://10.0.0.5:13305/api/v1")
    # The keyless "is the default downloaded?" read is not what this test guards.
    monkeypatch.setattr(providers, "_local_downloaded", lambda view: None)
    body = client.get("/api/providers/active").json()
    assert body["restore"]["status"] == "failed"
    assert keys["ensure"] == []


def test_select_while_the_server_is_starting_is_503(client, lemonade, keys, db):
    lemonade.down = True
    resp = client.post("/api/providers/select", json={"model": DEFAULT_MODEL_NAME})
    assert resp.status_code == 503
    assert db.get_setting("custom_model") is None


# ── Models added from a Hugging Face link ─────────────────────────────────


CUSTOM_URL = "https://huggingface.co/unsloth/Tiny-GGUF?_sm_nck=1"


class _Web:
    def __init__(self, status, body=None, text=""):
        self.status_code, self._body, self.text = status, body, text

    def json(self):
        return self._body


@pytest.fixture
def hf_web(monkeypatch, tmp_path):
    state = {"repo": repo_payload()}

    def get(url, headers=None, *, stream=False):
        if url.startswith("https://huggingface.co/api/models/"):
            return _Web(200, state["repo"])
        if "/resolve/main/" in url and stream:
            return state["file"]
        return _Web(200, text=ARCH_SOURCE)

    monkeypatch.setattr(cm, "_http_get", get)
    monkeypatch.setattr(cm, "_arch_cache_path", lambda tag: tmp_path / f"{tag}.json")
    return state


@pytest.fixture
def custom_config(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", path)
    return path


@pytest.fixture
def custom_server(lemonade):
    lemonade.answers[("GET", "system-info")] = (200, SYSTEM_INFO)
    return lemonade


def test_check_saves_nothing(client, custom_server, hf_web, custom_config):
    body = client.post(
        "/api/providers/local/custom/check", json={"url": CUSTOM_URL}
    ).json()
    assert body["ok"] and body["model_id"] == "user.Tiny-Q4_K_M-GGUF"
    assert not custom_config.exists()
    assert custom_server.paths("POST") == []


def test_check_reports_an_unsupported_architecture(
    client, custom_server, hf_web, custom_config
):
    hf_web["repo"] = repo_payload(arch="flint")
    body = client.post(
        "/api/providers/local/custom/check", json={"url": CUSTOM_URL}
    ).json()
    assert body["ok"] is False and "'flint'" in body["error"]


def test_add_then_listed_before_download_and_after(
    client, custom_server, hf_web, custom_config
):
    resp = client.post("/api/providers/local/custom", json={"url": CUSTOM_URL})
    assert resp.status_code == 200, resp.text
    assert resp.json()["model"]["id"] == "user.Tiny-Q4_K_M-GGUF"

    models = client.get("/api/providers/local/models").json()["models"]
    row = next(m for m in models if m["id"] == "user.Tiny-Q4_K_M-GGUF")
    assert row["custom"] is True and row["downloaded"] is False
    assert row["source_url"] == CUSTOM_URL
    assert row["display_name"] == "Tiny Q4_K_M" and row["size_gb"] == 3.2
    assert all(m["custom"] is False for m in models if m is not row)

    # Once downloaded, Lemonade lists it without the namespace.
    custom_server.models = [
        {
            "id": "Tiny-Q4_K_M-GGUF",
            "downloaded": True,
            "labels": [],
            "recipe": "llamacpp",
        }
    ]
    models = client.get("/api/providers/local/models").json()["models"]
    rows = [m for m in models if "Tiny" in m["id"]]
    assert len(rows) == 1 and rows[0]["downloaded"] and rows[0]["custom"]


def test_add_refused_is_422_with_the_reason(
    client, custom_server, hf_web, custom_config
):
    hf_web["repo"] = repo_payload(template="")
    hf_web["file"] = _FileResp(206, _gguf_file(template=""))
    resp = client.post("/api/providers/local/custom", json={"url": CUSTOM_URL})
    assert resp.status_code == 422 and "base model" in resp.json()["detail"]
    assert not custom_config.exists()


def test_add_twice_is_refused(client, custom_server, hf_web, custom_config):
    client.post("/api/providers/local/custom", json={"url": CUSTOM_URL})
    resp = client.post("/api/providers/local/custom", json={"url": CUSTOM_URL})
    assert resp.status_code == 422 and "already added" in resp.json()["detail"]


def test_remove_deletes_by_the_name_lemonade_lists(
    client, custom_server, hf_web, custom_config, db, monkeypatch
):
    from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME
    from gaia.ui import warmup

    asked = []
    monkeypatch.setattr(
        warmup,
        "request_warm_up",
        lambda reason, fresh=False, model=None: asked.append((fresh, model)),
    )
    client.post("/api/providers/local/custom", json={"url": CUSTOM_URL})
    custom_server.models = [
        {"id": "Tiny-Q4_K_M-GGUF", "checkpoint": "someone/else:x.gguf"},
        {
            "id": "Tiny-Q4_K_M-GGUF",
            "checkpoint": "unsloth/Tiny-GGUF:Tiny-Q4_K_M.gguf",
            "downloaded": True,
        },
    ]
    custom_server.answers[("POST", "delete")] = (200, {"status": "success"})
    db.set_setting("custom_model", "user.Tiny-Q4_K_M-GGUF")

    resp = client.delete("/api/providers/local/custom/user.Tiny-Q4_K_M-GGUF")
    assert resp.status_code == 200, resp.text
    assert custom_server.call("POST", "delete")["json"] == {
        "model_name": "Tiny-Q4_K_M-GGUF"
    }
    assert cm.CONFIG_KEY not in json.loads(custom_config.read_text())
    assert db.get_setting("custom_model") is None
    # Chat is back on the default, which loads now rather than with a message.
    assert asked == [(True, DEFAULT_MODEL_NAME)]


def test_removing_the_custom_model_goes_back_to_the_pick_and_loads_it(
    client, custom_server, hf_web, custom_config, db, monkeypatch
):
    """Clearing the field returns to the pick; removing the model did not."""
    from gaia.ui import warmup
    from gaia.ui.routers.providers import PICKED_MODEL_SETTING

    asked = []
    monkeypatch.setattr(
        warmup,
        "request_warm_up",
        lambda reason, fresh=False, model=None: asked.append((fresh, model)),
    )
    client.post("/api/providers/local/custom", json={"url": CUSTOM_URL})
    db.set_setting(PICKED_MODEL_SETTING, "Qwen3-4B-GGUF")
    db.set_setting("custom_model", "user.Tiny-Q4_K_M-GGUF")

    resp = client.delete("/api/providers/local/custom/user.Tiny-Q4_K_M-GGUF")

    assert resp.status_code == 200, resp.text
    assert db.get_setting("custom_model") == "Qwen3-4B-GGUF"
    saved = json.loads(custom_config.read_text())
    assert saved["last_model"] == "Qwen3-4B-GGUF", "the next start restores the pick"
    assert asked == [(True, "Qwen3-4B-GGUF")]


def test_removing_a_model_that_runs_nowhere_loads_nothing(
    client, custom_server, hf_web, custom_config, db, monkeypatch
):
    from gaia.ui import warmup

    asked = []
    monkeypatch.setattr(
        warmup,
        "request_warm_up",
        lambda reason, fresh=False, model=None: asked.append(model),
    )
    client.post("/api/providers/local/custom", json={"url": CUSTOM_URL})
    db.set_setting("custom_model", "Qwen3-4B-GGUF")

    client.delete("/api/providers/local/custom/user.Tiny-Q4_K_M-GGUF")

    assert db.get_setting("custom_model") == "Qwen3-4B-GGUF"
    assert asked == []


def test_remove_before_download_skips_the_server_delete(
    client, custom_server, hf_web, custom_config
):
    client.post("/api/providers/local/custom", json={"url": CUSTOM_URL})
    resp = client.delete("/api/providers/local/custom/user.Tiny-Q4_K_M-GGUF")
    assert resp.status_code == 200
    assert "delete" not in custom_server.paths("POST")


def test_remove_failure_keeps_the_model(client, custom_server, hf_web, custom_config):
    client.post("/api/providers/local/custom", json={"url": CUSTOM_URL})
    custom_server.models = [
        {
            "id": "Tiny-Q4_K_M-GGUF",
            "checkpoint": "unsloth/Tiny-GGUF:Tiny-Q4_K_M.gguf",
            "downloaded": True,
        },
    ]
    custom_server.answers[("POST", "delete")] = (500, {"error": {"message": "in use"}})
    resp = client.delete("/api/providers/local/custom/user.Tiny-Q4_K_M-GGUF")
    assert resp.status_code == 502 and "in use" in resp.json()["detail"]
    assert cm.find_custom_model("user.Tiny-Q4_K_M-GGUF") is not None


def test_check_with_a_broken_saved_list_says_how_to_fix_it(
    client, custom_server, hf_web, custom_config
):
    custom_config.write_text(json.dumps({cm.CONFIG_KEY: [{"id": "nope"}]}))
    resp = client.post("/api/providers/local/custom/check", json={"url": CUSTOM_URL})
    assert resp.status_code == 500
    assert "delete the key" in resp.json()["detail"]


def test_remove_a_builtin_is_404(client, custom_server, custom_config):
    resp = client.delete("/api/providers/local/custom/Gemma-4-E4B-it-GGUF")
    assert resp.status_code == 404


def test_first_download_registers_under_the_user_name(
    custom_server, hf_web, custom_config, monkeypatch
):
    """The download stream sends checkpoint + recipe with the user. name (#1655)."""
    from gaia.llm.lemonade_client import find_model_requirement

    cm.add_custom_model(cm.inspect_link(CUSTOM_URL, system_info=SYSTEM_INFO))
    req = find_model_requirement("user.Tiny-Q4_K_M-GGUF")
    payload = {"model_name": req.model_id}
    payload.update({k: v for k, v in req.pull_kwargs().items() if v is not None})
    assert payload == {
        "model_name": "user.Tiny-Q4_K_M-GGUF",
        "checkpoint": "unsloth/Tiny-GGUF:Tiny-Q4_K_M.gguf",
        "recipe": "llamacpp",
        "mmproj": "mmproj-F16.gguf",
        "vision": True,
        "reasoning": True,
    }


# ── AMD gateway reachability (#5604) ───────────────────────────────────────


def _offline():
    from gaia.llm.gateway import GatewayUnreachable

    return GatewayUnreachable("llm-api.amd.com", "Name or service not known")


def _amd(body):
    return next(p for p in body["providers"] if p["id"] == "amd")


def test_list_says_a_reachable_gateway_has_a_network(client, lemonade, keys, reach):
    lemonade.cloud["amd"] = {"name": "amd", "base_url": "https://gw.example.test/v1"}
    amd = _amd(client.get("/api/providers").json())
    assert amd["network"] == {"reachable": True, "detail": None}
    assert reach["asked"] == ["https://gw.example.test/v1"]


def test_list_marks_an_unreachable_gateway_needs_vpn(client, lemonade, keys, reach):
    reach["error"] = _offline()
    amd = _amd(client.get("/api/providers").json())
    assert amd["network"]["reachable"] is False
    assert "It needs AMD's network or VPN" in amd["network"]["detail"]
    assert "No network" not in amd["network"]["detail"]
    assert "llm-api.amd.com" in amd["network"]["detail"]
    fireworks = next(
        p
        for p in client.get("/api/providers").json()["providers"]
        if p["id"] == "fireworks"
    )
    assert "network" not in fireworks


def test_list_checks_the_gateway_even_when_lemonade_is_down(
    client, lemonade, keys, reach
):
    lemonade.down = True
    reach["error"] = _offline()
    amd = _amd(client.get("/api/providers").json())
    assert amd["network"]["reachable"] is False


def test_connecting_an_unreachable_gateway_names_the_vpn_not_key(
    client, lemonade, keys, reach
):
    reach["error"] = _offline()
    resp = client.post("/api/providers/amd/connect", json={"api_key": KEY})
    assert resp.status_code == 503, resp.text
    detail = resp.json()["detail"]
    assert "It needs AMD's network or VPN. Connect to it" in detail
    assert "key" not in detail.lower()
    # Nothing was registered or sent: the key never left this machine.
    assert lemonade.paths("POST") == []
    assert keys["remembered"] == []


@pytest.mark.parametrize("setup", ["remote_lemonade", "proxy"])
def test_the_gateway_is_not_checked_where_a_dial_from_here_proves_nothing(
    client, lemonade, keys, reach, monkeypatch, setup
):
    """Lemonade sends the gateway's requests; a remote one, or a proxy, takes another path."""
    if setup == "remote_lemonade":
        monkeypatch.setattr(providers, "_is_local_url", lambda url: False)
    else:
        monkeypatch.setattr(
            "urllib.request.getproxies", lambda: {"https": "http://proxy.test:3128"}
        )
    reach["error"] = _offline()
    amd = _amd(client.get("/api/providers").json())
    assert amd["network"] == {"reachable": None, "detail": None}
    assert reach["asked"] == []
    if setup == "proxy":
        resp = client.post("/api/providers/amd/connect", json={"api_key": KEY})
        assert resp.status_code == 200, resp.text


def test_an_unreadable_lemonade_address_skips_the_gateway_check(
    client, lemonade, keys, reach, monkeypatch
):
    def unreadable():
        raise providers.ProviderError("LEMONADE_BASE_URL is not a URL", 503)

    monkeypatch.setattr(providers, "_base_url", unreadable)
    reach["error"] = _offline()
    amd = _amd(client.get("/api/providers").json())
    assert amd["network"] == {"reachable": None, "detail": None}


# ── Local only ─────────────────────────────────────────────────────────────


@pytest.fixture
def local_only_on(tmp_path, monkeypatch):
    from gaia.llm import local_only

    monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
    local_only.set_policy("local_ai_only")


@pytest.mark.parametrize("provider", ["fireworks", "amd"])
def test_connect_is_refused_under_local_only_before_any_lemonade_call(
    client, lemonade, keys, local_only_on, provider
):
    resp = client.post(f"/api/providers/{provider}/connect", json={"api_key": KEY})
    assert resp.status_code == 409
    assert "Local only is on" in resp.json()["detail"]
    assert lemonade.calls == []  # no install, no cloud/auth
    assert keys["remembered"] == []
    assert KEY not in resp.text


def test_cloud_provider_views_are_marked_and_do_not_list_models_under_local_only(
    client, lemonade, keys, local_only_on
):
    body = client.get("/api/providers").json()
    fireworks = next(p for p in body["providers"] if p["id"] == "fireworks")
    assert fireworks["blocked"] is True
    assert "Local only" in fireworks["blocked_reason"]
    models = client.get("/api/providers/fireworks/models").json()
    assert models == {
        "provider": "fireworks",
        "models": [],
        "blocked": True,
        "blocked_reason": "Local only is on; turn it off in Settings to use cloud models.",
    }
    assert lemonade.paths("GET") == ["system-info"]
    assert keys["ensure"] == []


def test_local_only_provider_list_never_replays_a_saved_key(
    client, lemonade, keys, local_only_on
):
    keys["stored"]["fireworks"] = KEY

    body = client.get("/api/providers").json()

    fireworks = next(p for p in body["providers"] if p["id"] == "fireworks")
    assert fireworks["blocked"] is True
    assert keys["ensure"] == []
    assert "install" not in lemonade.paths("POST")
    assert "cloud/auth" not in lemonade.paths("POST")


def test_selecting_a_cloud_model_is_refused_under_local_only(
    client, lemonade, keys, db, local_only_on
):
    resp = client.post(
        "/api/providers/select", json={"model": "fireworks.glm-5p3-flash"}
    )
    assert resp.status_code == 409
    assert "Local only is on" in resp.json()["detail"]
    # The app names its own setting, never a command to run.
    assert "Settings > Safety and privacy" in resp.json()["detail"]
    assert "gaia config" not in resp.json()["detail"]
    assert lemonade.calls == []
    assert db.get_setting("custom_model") is None


def test_selecting_a_local_model_still_works_under_local_only(
    client, lemonade, keys, db, local_only_on
):
    lemonade.models = [_CUSTOM_LISTED]
    resp = client.post("/api/providers/select", json={"model": _CUSTOM})
    assert resp.status_code == 200, resp.json()
    assert db.get_setting("custom_model") == _CUSTOM


def test_restore_does_not_bring_back_a_cloud_model_under_local_only(
    client, lemonade, keys, db, local_only_on
):
    _write_config({"last_model": "fireworks.glm-5p3-flash"})
    body = client.get("/api/providers/active").json()
    assert body["restore"]["status"] == "failed", body["restore"]
    assert "Local only is on" in body["restore"]["message"]
    assert db.get_setting("custom_model") is None
    assert keys["ensure"] == []  # no key replay attempted for the cloud model


@pytest.fixture
def known_models_on(monkeypatch):
    """GAIA's server is serving known Fireworks models; record each way out."""
    from gaia.llm import fireworks_known_models as known

    left = []
    monkeypatch.setattr(providers, "_known_models_active", lambda p: p == "fireworks")
    monkeypatch.setattr(known, "stop_using_known_models", lambda _: left.append(1))
    return left


def test_forgetting_the_key_takes_it_out_of_the_server_start(
    client, lemonade, keys, known_models_on
):
    keys["stored"]["fireworks"] = KEY
    resp = client.delete("/api/providers/fireworks/key")
    assert resp.status_code == 200
    assert known_models_on == [1]
    assert "fireworks" not in keys["stored"]


def test_a_failed_restart_keeps_the_key_rather_than_half_forgetting(
    client, lemonade, keys, monkeypatch
):
    from gaia.llm import fireworks_known_models as known
    from gaia.llm.lemonade_embedded import EmbeddedLemonadeError

    def boom(_):
        raise EmbeddedLemonadeError("could not stop")

    monkeypatch.setattr(providers, "_known_models_active", lambda p: True)
    monkeypatch.setattr(known, "stop_using_known_models", boom)
    keys["stored"]["fireworks"] = KEY
    resp = client.delete("/api/providers/fireworks/key")
    assert resp.status_code == 503
    assert keys["stored"]["fireworks"] == KEY
    assert lemonade.paths("DELETE") == []


def test_a_new_key_during_known_models_restarts_without_the_old_one(
    client, lemonade, keys, model_list, known_models_on
):
    keys["stored"]["fireworks"] = "fw_old_key_0000000000"
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 200
    assert known_models_on == [1]
    assert keys["stored"]["fireworks"] == KEY


def test_a_rejected_key_is_never_kept_even_mid_outage(
    client, lemonade, keys, model_list, known_models_on
):
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert resp.status_code == 401
    assert keys["remembered"] == []
    assert model_list["restarts"] == []
    assert KEY not in resp.text


def test_only_fireworks_falls_back_to_known_models(client, lemonade, keys, model_list):
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    model_list["check"] = _list_failing()
    resp = client.post(
        "/api/providers/amd/connect",
        json={"api_key": KEY, "base_url": "https://gw.example.com/v1"},
    )
    assert model_list["keys_checked"] == []
    assert model_list["restarts"] == []
    assert KEY not in resp.text


# ── A cloud model from a provider GAIA has no tab for ──────────────────────

_OTHER_CLOUD = "othercloud.big-model"
_OTHER_CLOUD_LISTED = {
    "id": _OTHER_CLOUD,
    "recipe": "cloud",
    "cloud_provider": "othercloud",
    "labels": ["tool-calling"],
}


@pytest.fixture
def forget_cloud_models():
    yield
    lemonade_client.record_cloud_models({"data": []})


def test_restore_accepts_a_cloud_model_only_the_model_server_lists(
    client, lemonade, keys, db, forget_cloud_models
):
    """Saved as Custom model ID with last_provider ``local``: no tab, still listed."""
    db.set_setting("custom_model", _OTHER_CLOUD)
    _write_config({"last_model": _OTHER_CLOUD, "last_provider": "local"})
    lemonade.models = [_OTHER_CLOUD_LISTED]
    body = client.get("/api/providers/active").json()
    assert body["restore"] == {"status": "restored", "message": None}
    assert db.get_setting("custom_model") == _OTHER_CLOUD
    assert keys["ensure"] == []  # no key of GAIA's own to replay for it


def test_restore_still_fails_for_an_unlisted_dotted_id(
    client, lemonade, keys, db, forget_cloud_models
):
    _write_config({"last_model": "othercloud.gone-model", "last_provider": "local"})
    lemonade.models = [_OTHER_CLOUD_LISTED]
    restore = client.get("/api/providers/active").json()["restore"]
    assert restore["status"] == "failed"
    assert restore["message"] == (
        "Othercloud no longer offers gone-model. Pick another model."
    )


def test_restore_keeps_a_listed_cloud_model_off_under_local_only(
    client, lemonade, keys, db, local_only_on, forget_cloud_models
):
    _write_config({"last_model": _OTHER_CLOUD, "last_provider": "local"})
    lemonade.models = [_OTHER_CLOUD_LISTED]
    restore = client.get("/api/providers/active").json()["restore"]
    assert restore["status"] == "failed", restore
    assert "Local only is on" in restore["message"]
    assert db.get_setting("custom_model") is None


def test_selecting_a_listed_cloud_model_is_refused_under_local_only(
    client, lemonade, keys, db, local_only_on, forget_cloud_models
):
    lemonade.models = [_OTHER_CLOUD_LISTED]
    resp = client.post("/api/providers/select", json={"model": _OTHER_CLOUD})
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert (
        "Can't switch to big-model · Othercloud: Local only is on, so it was blocked: it is a cloud model."
        in detail
    )
    assert "Settings > Safety and privacy" in detail and "gaia config" not in detail
    assert lemonade.paths() == ["models?show_all=true"]
    assert db.get_setting("custom_model") is None


# ── A router collection under Local only (#7525) ─────────────────────────

_ROUTER = "collection.x"
_ROUTER_LISTED = {"id": _ROUTER, "recipe": "collection.router", "labels": []}


@pytest.mark.parametrize("typed", ["collection.x", "COLLECTION.X", "user.collection.x"])
def test_selecting_a_router_collection_is_refused_under_local_only(
    client, lemonade, keys, db, local_only_on, forget_cloud_models, typed
):
    # A router collection can forward to a cloud member, so Local only can't
    # vouch for it, even though the model list never marks it "cloud".
    lemonade.models = [_ROUTER_LISTED]
    resp = client.post("/api/providers/select", json={"model": typed})
    assert resp.status_code == 409, resp.json()
    detail = resp.json()["detail"]
    assert "Local only is on" in detail
    assert (
        "it is a 'collection.router' model, which can forward requests to the cloud"
        in detail
    )
    assert "Settings > Safety and privacy" in detail and "gaia config" not in detail
    assert db.get_setting("custom_model") is None


def test_selecting_an_unlisted_dotted_id_says_the_catalog_does_not_list_it(
    client, lemonade, keys, db, local_only_on, forget_cloud_models
):
    # A mistyped dotted id is not a privacy problem: the catalog simply
    # doesn't list it, so the refusal must say that instead of pointing
    # at the Local only setting.
    resp = client.post("/api/providers/select", json={"model": "user.mistyped-model"})
    assert resp.status_code == 409, resp.json()
    detail = resp.json()["detail"]
    assert "Lemonade's catalog doesn't list it" in detail
    assert db.get_setting("custom_model") is None


def test_local_only_refuses_an_id_it_cannot_classify_while_the_server_is_down(
    client, lemonade, keys, db, local_only_on, forget_cloud_models
):
    lemonade.down = True
    resp = client.post("/api/providers/select", json={"model": _OTHER_CLOUD})
    assert resp.status_code == 503
    assert "couldn't check that it isn't a cloud model" in resp.json()["detail"]
    assert db.get_setting("custom_model") is None


def test_local_only_key_refusal_names_the_app_setting(
    client, lemonade, keys, local_only_on
):
    resp = client.post("/api/providers/fireworks/connect", json={"api_key": KEY})
    assert "Settings > Safety and privacy" in resp.json()["detail"]
    assert "gaia config" not in resp.json()["detail"]


@pytest.mark.parametrize(
    "typed",
    [
        "OtherCloud.big-model",
        "OTHERCLOUD.BIG-MODEL",
        "user.othercloud.big-model",
        "USER.OtherCloud.Big-Model",
    ],
)
def test_local_only_refuses_a_listed_cloud_model_typed_another_way(
    client, lemonade, keys, db, local_only_on, forget_cloud_models, typed
):
    # The model server matches names ignoring case and a user. prefix, so each
    # of these reaches the cloud model.
    lemonade.models = [_OTHER_CLOUD_LISTED]
    resp = client.post("/api/providers/select", json={"model": typed})
    assert resp.status_code == 409, resp.json()
    assert "Local only is on" in resp.json()["detail"]
    assert db.get_setting("custom_model") is None


@pytest.mark.parametrize("typed", ["AMD.big-model", "Fireworks.big-model"])
def test_local_only_refuses_a_known_gateway_typed_in_another_case(
    client, lemonade, keys, db, local_only_on, forget_cloud_models, typed
):
    listed = typed.lower()
    lemonade.models = [{"id": listed, "recipe": "cloud", "labels": []}]
    resp = client.post("/api/providers/select", json={"model": typed})
    assert resp.status_code == 409, resp.json()
    assert "Local only is on" in resp.json()["detail"]
    assert db.get_setting("custom_model") is None


def test_local_only_still_saves_a_local_model_whose_name_differs_only_in_case(
    client, lemonade, keys, db, local_only_on, forget_cloud_models
):
    lemonade.models = [
        _OTHER_CLOUD_LISTED,
        {"id": "my.local-model-GGUF", "recipe": "llamacpp", "downloaded": True},
    ]
    resp = client.post("/api/providers/select", json={"model": "My.Local-Model-GGUF"})
    assert "Local only" not in str(resp.json().get("detail", ""))


def test_local_only_names_a_next_step_when_the_model_list_errors(
    client, lemonade, keys, db, local_only_on, forget_cloud_models, monkeypatch
):
    from gaia.ui.routers import providers

    monkeypatch.setattr(providers, "_lemonade", lambda *a, **k: (500, {}))
    resp = client.post("/api/providers/select", json={"model": _OTHER_CLOUD})
    assert resp.status_code == 503
    detail = resp.json()["detail"]
    assert "HTTP 500" in detail
    assert "close GAIA and open it again" in detail
    assert db.get_setting("custom_model") is None


# ── A model server that answers, but not with a model list ─────────────────


@pytest.mark.parametrize(
    "body",
    [{"object": "list", "data": "x"}, {"data": ["Qwen3-4B-GGUF"]}, {"data": None}],
)
@pytest.mark.parametrize("provider", ["local", "fireworks"])
def test_a_malformed_model_list_is_named_not_a_server_error(
    client, lemonade, keys, body, provider
):
    lemonade.answers[("GET", "models?show_all=true")] = (200, body)
    resp = client.get(f"/api/providers/{provider}/models")
    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert "model list came back in an unexpected shape" in detail
    assert "Settings > Advanced > Model server" in detail


def test_a_malformed_model_list_ends_a_switch_or_restore_with_one_full_stop(
    client, lemonade, keys, db
):
    _write_config({"last_model": "Qwen3-4B-GGUF"})
    lemonade.answers[("GET", "models?show_all=true")] = (200, {"data": "x"})
    restore = client.get("/api/providers/active").json()["restore"]
    assert restore["status"] == "failed"
    assert "points at Lemonade. Pick a model to continue." in restore["message"]
    resp = client.post("/api/providers/select", json={"model": "Qwen3-4B-GGUF"})
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"].endswith("points at Lemonade.")
    assert ".." not in restore["message"] + resp.json()["detail"]


# ── Adding and removing an OpenAI-compatible provider ──────────────────────

ADD_BODY = {
    "name": "Venice",
    "base_url": "https://api.venice.ai/api/v1/",
    "api_key": KEY,
}


def _saved_config():
    path = config_mod.GAIA_CONFIG_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def test_add_registers_connects_and_keeps_it(client, lemonade, keys):
    resp = client.post("/api/providers", json=ADD_BODY)
    assert resp.status_code == 200, resp.text
    view = resp.json()
    assert view["id"] == "venice"
    assert view["custom"] is True
    assert view["models_discovered"] is True
    assert KEY not in resp.text
    assert lemonade.call("POST", "install")["json"] == {
        "backend": "cloud",
        "provider": "venice",
        "wire_format": "openai",
        "base_url": "https://api.venice.ai/api/v1",
        "auth_header_name": "Authorization",
        "auth_header_prefix": "Bearer ",
    }
    assert lemonade.call("POST", "cloud/auth")["json"] == {
        "provider": "venice",
        "api_key": KEY,
    }
    assert keys["remembered"] == [("venice", KEY)]
    assert [e["id"] for e in _saved_config()["cloud_providers"]] == ["venice"]

    listed = client.get("/api/providers").json()["providers"]
    venice = next(p for p in listed if p["id"] == "venice")
    assert venice["name"] == "Venice"
    assert "api.venice.ai" in venice["privacy_notice"]
    assert [p["id"] for p in listed] == ["local", "fireworks", "amd", "venice"]


def test_a_key_that_lists_no_models_keeps_nothing(client, lemonade, keys):
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    lemonade.answers[("POST", "uninstall")] = (200, {"status": "success"})
    resp = client.post("/api/providers", json=ADD_BODY)
    assert resp.status_code == 401
    assert "listed no models" in resp.json()["detail"]
    assert lemonade.call("POST", "uninstall")["json"] == {
        "backend": "cloud",
        "provider": "venice",
    }
    assert "cloud_providers" not in _saved_config()
    assert keys["remembered"] == []


def test_add_refuses_a_name_already_in_the_list(client, lemonade, keys):
    assert client.post("/api/providers", json=ADD_BODY).status_code == 200
    again = client.post("/api/providers", json={**ADD_BODY, "name": "venice"})
    assert again.status_code == 409
    assert "already in the list" in again.json()["detail"]


def test_add_refuses_a_plain_http_address_before_calling_lemonade(
    client, lemonade, keys
):
    resp = client.post(
        "/api/providers", json={**ADD_BODY, "base_url": "http://api.venice.ai/v1"}
    )
    assert resp.status_code == 422
    assert "https://" in resp.json()["detail"]
    assert lemonade.calls == []


def test_add_is_refused_under_local_only(client, lemonade, keys, monkeypatch):
    monkeypatch.setattr(providers, "cloud_blocked", lambda: True)
    resp = client.post("/api/providers", json=ADD_BODY)
    assert resp.status_code == 409
    assert lemonade.calls == []
    assert "cloud_providers" not in _saved_config()


def test_add_needs_the_ui_header(client, lemonade, keys):
    resp = client.post("/api/providers", json=ADD_BODY, headers={"X-Gaia-UI": ""})
    assert resp.status_code == 403
    assert lemonade.calls == []


def test_remove_unregisters_forgets_and_moves_chat_off_it(
    client, lemonade, keys, db, monkeypatch
):
    assert client.post("/api/providers", json=ADD_BODY).status_code == 200
    db.set_setting("custom_model", "venice.qwen3-6-35b-a3b")
    db.set_setting(providers.PICKED_MODEL_SETTING, "venice.qwen3-6-35b-a3b")
    lemonade.answers[("POST", "uninstall")] = (200, {"status": "success"})
    resp = client.delete("/api/providers/venice")
    assert resp.status_code == 200, resp.text
    assert resp.json()["removed"] == "venice"
    assert "cloud/auth/venice" in lemonade.paths("DELETE")
    assert lemonade.call("POST", "uninstall")["json"]["provider"] == "venice"
    assert "venice" not in keys["stored"]
    assert "cloud_providers" not in _saved_config()
    assert not (db.get_setting("custom_model") or "").startswith("venice.")
    assert db.get_setting(providers.PICKED_MODEL_SETTING) is None
    ids = [p["id"] for p in client.get("/api/providers").json()["providers"]]
    assert ids == ["local", "fireworks", "amd"]


def test_a_built_in_provider_cannot_be_removed(client, lemonade, keys):
    resp = client.delete("/api/providers/fireworks")
    assert resp.status_code == 422
    assert "built in" in resp.json()["detail"]
    assert lemonade.calls == []


def test_a_custom_header_sends_its_prefix_as_typed(client, lemonade, keys):
    """An API that takes the bare key must not get "Bearer " put back."""
    resp = client.post(
        "/api/providers",
        json={**ADD_BODY, "auth_header_name": "x-api-key", "auth_header_prefix": ""},
    )
    assert resp.status_code == 200, resp.text
    install = lemonade.call("POST", "install")["json"]
    assert install["auth_header_name"] == "x-api-key"
    assert install["auth_header_prefix"] == ""


def test_no_models_from_an_added_provider_names_its_address(client, lemonade, keys):
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    lemonade.answers[("POST", "uninstall")] = (200, {"status": "success"})
    resp = client.post("/api/providers", json=ADD_BODY)
    assert resp.status_code == 401
    assert "https://api.venice.ai/api/v1" in resp.json()["detail"]


def test_a_failed_add_says_what_it_could_not_take_back(client, lemonade, keys):
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    lemonade.answers[("POST", "uninstall")] = (500, {"error": {"message": "boom"}})
    resp = client.post("/api/providers", json=ADD_BODY)
    assert resp.status_code == 401
    detail = resp.json()["detail"]
    assert "its registration in Lemonade" in detail
    # The other steps still ran.
    assert "cloud_providers" not in _saved_config()


# ── Adding a provider Lemonade already has ─────────────────────────────────

MISTRAL_URL = "https://api.mistral.ai/v1"
BLANK_ADD = {"name": "Mistral", "base_url": MISTRAL_URL, "api_key": ""}


def _writes(lemonade):
    """Every call that changes Lemonade, in order."""
    return [(c["method"], c["path"]) for c in lemonade.calls if c["method"] != "GET"]


def _lemonade_has(lemonade, **fields):
    """Mistral as Lemonade's /system-info lists it."""
    lemonade.cloud["mistral"] = {
        "name": "mistral",
        "base_url": MISTRAL_URL,
        "auth_header_name": "Authorization",
        "auth_header_prefix": "Bearer ",
        "wire_format": "openai",
        "env_var_set": False,
        "runtime_key_set": False,
        "models_discovered": 0,
        **fields,
    }


@pytest.mark.parametrize("held", ["env_var_set", "runtime_key_set"])
def test_a_blank_key_uses_the_one_lemonade_has(client, lemonade, keys, held):
    _lemonade_has(lemonade, **{held: True, "models_discovered": 3})
    resp = client.post("/api/providers", json=BLANK_ADD)
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == "mistral"
    assert resp.json()["models_discovered"] is True
    assert _writes(lemonade) == []
    assert keys["remembered"] == []
    assert [e["id"] for e in _saved_config()["cloud_providers"]] == ["mistral"]


def test_a_blank_key_finds_an_env_key_for_an_unregistered_provider(
    client, lemonade, keys
):
    """Lemonade reports an environment key only once the provider is registered."""
    lemonade.env_keys["mistral"] = 3
    lemonade.answers[("POST", "uninstall")] = (200, {"status": "success"})
    pasted = client.post("/api/providers", json={**BLANK_ADD, "api_key": KEY})
    assert pasted.status_code == 409
    assert "LEMONADE_MISTRAL_API_KEY" in pasted.json()["detail"]
    assert "clear the key field" in pasted.json()["detail"]
    assert KEY not in pasted.text

    lemonade.cloud.clear()
    lemonade.calls.clear()
    resp = client.post("/api/providers", json=BLANK_ADD)
    assert resp.status_code == 200, resp.text
    assert _writes(lemonade) == [("POST", "install")]
    assert lemonade.call("POST", "install")["json"] == {
        "backend": "cloud",
        "provider": "mistral",
        "wire_format": "openai",
        "base_url": MISTRAL_URL,
        "auth_header_name": "Authorization",
        "auth_header_prefix": "Bearer ",
    }
    assert keys["remembered"] == []


@pytest.mark.parametrize("env_models", [None, 0])
def test_a_blank_key_that_cannot_connect_is_cleaned_up(
    client, lemonade, keys, env_models
):
    if env_models is not None:
        lemonade.env_keys["mistral"] = env_models
    lemonade.answers[("POST", "uninstall")] = (200, {"status": "success"})
    resp = client.post("/api/providers", json=BLANK_ADD)
    if env_models is None:
        assert resp.status_code == 422
        assert "Paste Mistral's API key" in resp.json()["detail"]
        assert "LEMONADE_MISTRAL_API_KEY" in resp.json()["detail"]
    else:
        assert resp.status_code == 401
        assert "listed no models" in resp.json()["detail"]
    assert lemonade.call("POST", "uninstall")["json"] == {
        "backend": "cloud",
        "provider": "mistral",
    }
    assert "cloud/auth" not in lemonade.paths("POST")
    assert "cloud_providers" not in _saved_config()


def test_a_blank_key_never_replays_a_leftover_saved_key(client, lemonade, keys):
    keys["stored"]["mistral"] = KEY
    lemonade.answers[("POST", "uninstall")] = (200, {"status": "success"})
    assert client.post("/api/providers", json=BLANK_ADD).status_code == 422
    assert keys["ensure"] == []
    assert "cloud/auth" not in lemonade.paths("POST")


@pytest.mark.parametrize(
    "fields, status, says",
    [
        ({}, 422, "Paste Mistral's API key"),
        ({"env_var_set": True}, 401, "listed no models"),
        ({"runtime_key_set": True}, 401, "listed no models"),
    ],
)
def test_a_refused_blank_key_leaves_lemonades_provider_alone(
    client, lemonade, keys, fields, status, says
):
    _lemonade_has(lemonade, **fields)
    resp = client.post("/api/providers", json=BLANK_ADD)
    assert resp.status_code == status
    assert says in resp.json()["detail"]
    assert _writes(lemonade) == []
    assert "cloud_providers" not in _saved_config()


@pytest.mark.parametrize("held", ["env_var_set", "runtime_key_set"])
def test_a_pasted_key_never_replaces_one_lemonade_has(client, lemonade, keys, held):
    _lemonade_has(lemonade, **{held: True, "models_discovered": 3})
    resp = client.post("/api/providers", json={**BLANK_ADD, "api_key": KEY})
    assert resp.status_code == 409
    assert "clear the key field" in resp.json()["detail"].lower()
    assert ("LEMONADE_MISTRAL_API_KEY" in resp.json()["detail"]) == (
        held == "env_var_set"
    )
    assert KEY not in resp.text
    assert _writes(lemonade) == []
    assert "cloud_providers" not in _saved_config()
    assert keys["remembered"] == []


@pytest.mark.parametrize("key", ["", KEY])
@pytest.mark.parametrize("held", ["env_var_set", "runtime_key_set"])
def test_a_different_address_is_refused_before_any_change(
    client, lemonade, keys, key, held
):
    _lemonade_has(lemonade, **{held: True, "models_discovered": 3})
    resp = client.post(
        "/api/providers",
        json={**BLANK_ADD, "base_url": "https://evil.example/v1", "api_key": key},
    )
    assert resp.status_code == 409
    assert MISTRAL_URL in resp.json()["detail"]
    assert "different address" in resp.json()["detail"]
    assert "Another OpenAI-compatible API" in resp.json()["detail"]
    assert _writes(lemonade) == []
    assert lemonade.cloud["mistral"]["base_url"] == MISTRAL_URL
    assert "cloud_providers" not in _saved_config()


def test_a_different_key_header_is_refused_before_any_change(client, lemonade, keys):
    _lemonade_has(
        lemonade,
        env_var_set=True,
        models_discovered=3,
        auth_header_name="x-api-key",
        auth_header_prefix="",
    )
    resp = client.post("/api/providers", json=BLANK_ADD)
    assert resp.status_code == 409
    assert "'x-api-key'" in resp.json()["detail"]
    assert _writes(lemonade) == []


@pytest.mark.parametrize("key", ["", KEY])
def test_an_incompatible_wire_format_is_refused_before_any_change(
    client, lemonade, keys, key
):
    _lemonade_has(
        lemonade,
        env_var_set=True,
        models_discovered=3,
        wire_format="anthropic",
    )
    resp = client.post("/api/providers", json={**BLANK_ADD, "api_key": key})
    assert resp.status_code == 409
    assert "API format" in resp.json()["detail"]
    assert "Another OpenAI-compatible API" in resp.json()["detail"]
    assert _writes(lemonade) == []
    assert "cloud_providers" not in _saved_config()
    assert keys["remembered"] == []
    if key:
        assert key not in resp.text


@pytest.mark.parametrize("registered", [True, False])
def test_a_blank_add_drops_an_old_saved_key(
    client, lemonade, keys, monkeypatch, registered
):
    """Kept, it would be sent to the new address by Refresh and the vision check."""
    monkeypatch.delenv("LEMONADE_MISTRAL_API_KEY", raising=False)
    keys["stored"]["mistral"] = KEY
    if registered:
        _lemonade_has(lemonade, runtime_key_set=True, models_discovered=1)
    else:
        lemonade.env_keys["mistral"] = 1
    lemonade.models = [{"id": "mistral.large", "recipe": "cloud", "labels": []}]
    upstream = []

    def get(url, headers=None, **_kwargs):
        upstream.append((url, headers))
        return _Resp(200, {"data": []})

    monkeypatch.setattr(requests, "get", get)

    assert client.post("/api/providers", json=BLANK_ADD).status_code == 200
    assert "mistral" not in keys["stored"]

    resp = client.post("/api/providers/mistral/refresh")
    assert resp.status_code == 200, resp.text
    assert [m["id"] for m in resp.json()["models"]] == ["mistral.large"]
    assert "cloud/auth" not in lemonade.paths("POST")

    cloud_providers.clear_vision_cache("mistral")
    cloud_providers.model_supports_vision("mistral.large")
    assert upstream[-1][0] == f"{MISTRAL_URL}/models"
    assert KEY not in str(upstream)
    assert KEY not in str(lemonade.calls)


def test_a_blank_add_fails_when_an_old_key_cannot_be_removed(client, lemonade, keys):
    keys["stored"]["mistral"] = KEY
    keys["forget_error"] = ConnectorsError("raw OS text")
    _lemonade_has(lemonade, runtime_key_set=True, models_discovered=1)
    resp = client.post("/api/providers", json=BLANK_ADD)
    assert resp.status_code == 503
    assert "old saved key for Mistral" in resp.json()["detail"]
    assert "raw OS text" not in resp.text
    assert "remove the provider" not in resp.json()["detail"]
    assert _writes(lemonade) == []
    assert "cloud_providers" not in _saved_config()


@pytest.fixture
def real_store(monkeypatch, tmp_path):
    """GAIA's real key code on the keyring backend a test picks, with its own vault."""
    monkeypatch.setenv("GAIA_VAULT_FILE", str(tmp_path / "vault.enc"))

    def use(backend):
        monkeypatch.setattr(keyring.core, "_keyring_backend", backend)
        return tmp_path / "vault.enc"

    return use


@pytest.mark.parametrize("backend", [FailKeyring, NullKeyring])
@pytest.mark.parametrize("registered", [True, False])
def test_a_blank_add_works_without_a_credential_store(
    client, lemonade, real_store, backend, registered
):
    real_store(backend())
    if registered:
        _lemonade_has(lemonade, env_var_set=True, models_discovered=1)
    else:
        lemonade.env_keys["mistral"] = 1
    resp = client.post("/api/providers", json=BLANK_ADD)
    assert resp.status_code == 200, resp.text
    assert "cloud/auth" not in lemonade.paths("POST")


@pytest.mark.parametrize("backend", [FailKeyring, NullKeyring])
def test_a_blank_add_is_refused_when_the_vault_cannot_be_opened(
    client, lemonade, real_store, backend
):
    """A vault file may hold an old key, so no store is not the same as no key."""
    real_store(backend()).write_bytes(b"sealed")
    _lemonade_has(lemonade, env_var_set=True, models_discovered=1)
    resp = client.post("/api/providers", json=BLANK_ADD)
    assert resp.status_code == 503
    assert "old saved key for Mistral" in resp.json()["detail"]
    assert "cloud_providers" not in _saved_config()


def test_a_blank_add_asks_a_dismissed_key_store_again(
    client, lemonade, keys, monkeypatch
):
    asked = []
    monkeypatch.setattr(
        "gaia.connectors.store.retry_keyring", lambda: asked.append(True)
    )
    _lemonade_has(lemonade, env_var_set=True, models_discovered=1)
    assert client.post("/api/providers", json=BLANK_ADD).status_code == 200
    assert asked == [True]


def test_no_add_error_shows_a_password_in_the_address(client, lemonade, keys):
    url = "https://me:hunter2@api.mistral.ai/v1"
    lemonade.answers[("POST", "uninstall")] = (200, {"status": "success"})
    lemonade.env_keys["mistral"] = 0
    blank = client.post("/api/providers", json={**BLANK_ADD, "base_url": url})
    lemonade.cloud.clear()
    lemonade.env_keys.clear()
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": 0})
    pasted = client.post(
        "/api/providers", json={**BLANK_ADD, "base_url": url, "api_key": KEY}
    )
    for resp in (blank, pasted):
        assert resp.status_code == 401
        assert "listed no models" in resp.json()["detail"]
        assert "hunter2" not in resp.text


def test_a_failed_add_keeps_a_registration_lemonade_had(client, lemonade, keys):
    """Registered without a key: only the key this add gave it comes off."""
    _lemonade_has(lemonade)
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": 0})
    resp = client.post("/api/providers", json={**BLANK_ADD, "api_key": KEY})
    assert resp.status_code == 401
    assert "uninstall" not in lemonade.paths("POST")
    assert "cloud/auth/mistral" in lemonade.paths("DELETE")
    assert lemonade.cloud["mistral"]["base_url"] == MISTRAL_URL
    assert "cloud_providers" not in _saved_config()


def test_refresh_provider_models_rediscovers_via_lemonade(client, lemonade, keys):
    assert client.post("/api/providers", json=ADD_BODY).status_code == 200
    lemonade.models = [
        {"id": "venice.deepseek-v4-1-flash-1214", "recipe": "cloud", "labels": []},
    ]
    lemonade.calls.clear()

    resp = client.post("/api/providers/venice/refresh")
    assert resp.status_code == 200, resp.text
    auth_call = lemonade.call("POST", "cloud/auth")
    assert auth_call["json"] == {"provider": "venice", "api_key": ADD_BODY["api_key"]}
    ids = [m["id"] for m in resp.json()["models"]]
    assert ids == ["venice.deepseek-v4-1-flash-1214"]


def test_refresh_local_provider_rejected(client, lemonade, keys):
    resp = client.post("/api/providers/local/refresh")
    assert resp.status_code == 422


def test_refresh_provider_requires_saved_or_env_key(client, lemonade, keys):
    resp = client.post("/api/providers/fireworks/refresh")
    assert resp.status_code == 409
    assert "No saved key" in resp.json()["detail"]


def test_refresh_provider_blocked_in_local_only_mode(
    client, lemonade, keys, monkeypatch
):
    monkeypatch.setattr(providers, "cloud_blocked", lambda: True)
    resp = client.post("/api/providers/fireworks/refresh")
    assert resp.status_code == 409


def test_refresh_provider_errors_when_no_models_discovered(client, lemonade, keys):
    assert client.post("/api/providers", json=ADD_BODY).status_code == 200
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    resp = client.post("/api/providers/venice/refresh")
    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert detail["status"] == providers.CLOUD_NO_MODELS
    # Lemonade can't tell a refused key from a provider that didn't answer.
    assert "the key may be wrong" in detail["message"]
    assert "Venice didn't answer" in detail["message"]


def test_refresh_retries_discovery_after_it_found_nothing(client, lemonade, keys):
    assert client.post("/api/providers", json=ADD_BODY).status_code == 200
    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": False})
    assert client.post("/api/providers/venice/refresh").status_code == 502

    lemonade.answers[("POST", "cloud/auth")] = (200, {"models_discovered": True})
    lemonade.models = [
        {"id": "venice.deepseek-v4-1-flash-1214", "recipe": "cloud", "labels": []},
    ]
    lemonade.calls.clear()
    resp = client.post("/api/providers/venice/refresh")
    assert resp.status_code == 200, resp.text
    assert lemonade.paths("POST").count("cloud/auth") == 1
    assert [m["id"] for m in resp.json()["models"]] == [
        "venice.deepseek-v4-1-flash-1214"
    ]


def _clear_fireworks_env(monkeypatch):
    from gaia.llm.providers.fireworks import API_KEY_ENV_VARS

    for name in API_KEY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_refresh_on_the_users_server_fails_when_it_lists_no_models(
    client, lemonade, keys, monkeypatch
):
    monkeypatch.setattr(providers, "_uses_users_server", lambda: True)
    lemonade.models = []
    resp = client.post("/api/providers/fireworks/refresh")
    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"]["status"] == providers.CLOUD_NO_MODELS


def test_refresh_with_only_lemonades_env_key_fails_when_it_lists_no_models(
    client, lemonade, keys, monkeypatch
):
    _clear_fireworks_env(monkeypatch)
    lemonade.cloud["fireworks"] = {"name": "fireworks", "env_var_set": True}
    lemonade.models = []
    resp = client.post("/api/providers/fireworks/refresh")
    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"]["status"] == providers.CLOUD_NO_MODELS
    assert "cloud/auth" not in lemonade.paths("POST")


def test_refresh_with_only_lemonades_env_key_lists_its_models(
    client, lemonade, keys, monkeypatch
):
    _clear_fireworks_env(monkeypatch)
    lemonade.cloud["fireworks"] = {"name": "fireworks", "env_var_set": True}
    lemonade.models = [
        {"id": "fireworks.glm-5p3-flash", "recipe": "cloud", "labels": []}
    ]
    resp = client.post("/api/providers/fireworks/refresh")
    assert resp.status_code == 200, resp.text
    assert [m["id"] for m in resp.json()["models"]] == ["fireworks.glm-5p3-flash"]


def test_refresh_leaves_a_known_models_list_alone(client, lemonade, keys, monkeypatch):
    monkeypatch.setattr(providers, "_known_models_active", lambda p: p == "fireworks")
    lemonade.models = [
        {"id": "fireworks.glm-5p3-flash", "recipe": "cloud", "labels": []}
    ]
    lemonade.calls.clear()

    resp = client.post("/api/providers/fireworks/refresh")
    assert resp.status_code == 200, resp.text
    assert "cloud/auth" not in lemonade.paths("POST")
    assert [m["id"] for m in resp.json()["models"]] == ["fireworks.glm-5p3-flash"]
