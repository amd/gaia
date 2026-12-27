# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A local chat must not wait on a Lemonade that can't answer ``/system-info``.

Lemonade looks files up online inside that call, so with no working internet it
hangs while ``/health`` and the models keep working. The stub server here does
the same over real HTTP.
"""

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from gaia.llm import hardware_facts, lemonade_client, model_fit
from gaia.llm.lemonade_client import (
    InsufficientMemoryError,
    LemonadeAuthError,
    LemonadeClient,
    LemonadeUnresponsiveError,
)
from gaia.llm.providers.lemonade import classify_lemonade_exception

# The stub server is on a local socket; the memory check runs for real on fixed figures.
pytestmark = [pytest.mark.allow_network, pytest.mark.real_free_memory]

MODEL = "Gemma-4-E4B-it-GGUF"
INFO = {
    "OS Version": "Windows 11",
    "Physical Memory": "64.0 GB",
    "devices": {"nvidia_gpu": [{"name": "Card", "available": True, "vram_gb": 24.0}]},
    "recipes": {
        "llamacpp": {
            "default_backend": "vulkan",
            "backends": {"vulkan": {"state": "installed", "version": "b1"}},
        }
    },
    "model_storage": {"path": "C:/m", "free_bytes": 1},
}


class _Lemonade:
    """Answers ``/health``; ``/system-info`` answers, hangs or fails on request."""

    def __init__(self):
        self.online = threading.Event()
        self.online.set()
        self.hung = threading.Event()
        self.status = 200
        self.info = INFO
        self.reads = 0
        self.models = [{"id": MODEL, "downloaded": True, "recipe": "llamacpp"}]
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                while outer.hung.is_set():
                    time.sleep(0.05)
                body, status = {"status": "ok", "all_models_loaded": []}, 200
                if "/models" in self.path:
                    body = {"data": outer.models}
                if self.path.endswith("/system-info"):
                    outer.reads += 1
                    outer.online.wait(30)
                    body, status = outer.info, outer.status
                data = json.dumps(body).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # The client gave up.

            def log_message(self, *_args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}/api/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self.online.set()
        self.hung.clear()
        self._server.shutdown()
        self._server.server_close()


#: Read at import, before conftest.py turns saving off for the session.
_REAL_KEEP = hardware_facts._keep


@pytest.fixture
def lemonade(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.setattr(hardware_facts, "_keep", _REAL_KEEP)
    monkeypatch.delenv("GAIA_CTX_SIZE", raising=False)
    monkeypatch.setattr(hardware_facts, "LIVE_WAIT_S", 0.3)
    monkeypatch.setattr(hardware_facts, "FIRST_READ_WAIT_S", 0.6)
    monkeypatch.setattr(hardware_facts, "_os_gpus", lambda: ["card"])
    monkeypatch.setattr(model_fit, "ram_total_gb", lambda: 64.0)
    monkeypatch.setattr(
        model_fit,
        "read_os_memory",
        lambda: model_fit.OsMemory(ram_total_gb=64.0, ram_available_gb=48.0),
    )
    server = _Lemonade()
    yield server
    server.close()
    # A read still running would save into the next test's home.
    for thread in threading.enumerate():
        if thread.name == "lemonade-facts":
            thread.join(10)
            assert not thread.is_alive(), "a hardware read outlived its test"


def test_other_tests_never_save_hardware_facts(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    request = hardware_facts._Request()
    hardware_facts._run(
        request, "http://localhost:1/api/v1", lambda timeout: {"devices": {}}
    )
    assert request.info == {"devices": {}}
    assert not (tmp_path / hardware_facts.FACTS_FILE).exists()


def _client(server):
    return LemonadeClient(base_url=server.url, verbose=False)


def _restart_gaia():
    """What a new GAIA process starts with: nothing in memory, only the disk."""
    lemonade_client._SYSTEM_INFO_CACHE.clear()
    lemonade_client._CAPACITY_CACHE.clear()
    lemonade_client._FITTED_CTX_CACHE.clear()
    hardware_facts._REQUESTS.clear()


def _facts_saved(tmp_path):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if (tmp_path / hardware_facts.FACTS_FILE).exists():
            return
        time.sleep(0.01)
    pytest.fail("the hardware facts were never saved")


def _go_offline(server, tmp_path):
    """One online read, then a new GAIA process with the internet gone."""
    _client(server).get_hardware_info()
    _facts_saved(tmp_path)
    server.online.clear()
    server.reads = 0
    _restart_gaia()


def test_the_checks_before_a_load_pass_quickly_offline(lemonade, tmp_path):
    online = lemonade_client.fit_ctx_to_free_memory(MODEL, 65536, lemonade.url)
    capacity = lemonade_client.machine_capacity(lemonade.url)
    _go_offline(lemonade, tmp_path)

    started = time.monotonic()
    offline = lemonade_client.machine_capacity(lemonade.url)
    window = lemonade_client.fit_ctx_to_free_memory(MODEL, 65536, lemonade.url)
    _client(lemonade)._check_free_memory(MODEL, window)
    assert _client(lemonade)._default_llamacpp_backend() == "vulkan"
    assert _client(lemonade)._token_tables_go_on_gpu(None) is True

    assert time.monotonic() - started < 3
    assert (offline.memory_gb, window) == (capacity.memory_gb, online)
    # Lemonade works through every request, even ones nobody waits for.
    assert lemonade.reads == 1


def test_the_memory_check_still_refuses_a_model_that_does_not_fit_offline(
    lemonade, tmp_path, monkeypatch
):
    small = {**INFO, "devices": {}}
    lemonade.info = small
    _go_offline(lemonade, tmp_path)
    monkeypatch.setattr(
        model_fit,
        "read_os_memory",
        lambda: model_fit.OsMemory(ram_total_gb=64.0, ram_available_gb=1.0),
    )
    with pytest.raises(InsufficientMemoryError):
        _client(lemonade)._check_free_memory(MODEL, 32768)


def test_without_kept_facts_the_error_says_what_lemonade_waits_for(lemonade):
    lemonade.online.clear()
    with pytest.raises(lemonade_client.LemonadeClientError) as failed:
        _client(lemonade)._check_free_memory(MODEL, 32768)
    assert "internet" in str(failed.value)
    # Worded as a slow model it sent people to wait for a warm-up.
    assert classify_lemonade_exception(failed.value) is None


def test_without_kept_facts_a_late_answer_is_still_used(lemonade, monkeypatch):
    monkeypatch.setattr(hardware_facts, "FIRST_READ_WAIT_S", 10)
    lemonade.online.clear()
    threading.Timer(0.6, lemonade.online.set).start()
    assert _client(lemonade).get_hardware_info() == INFO


def test_a_server_that_answers_nothing_is_not_given_the_offline_wait(
    lemonade, monkeypatch
):
    monkeypatch.setattr(hardware_facts, "FIRST_READ_WAIT_S", 20.0)
    monkeypatch.setattr(hardware_facts, "SILENT_READ_WAIT_S", 0.5)
    monkeypatch.setattr(lemonade_client, "PROBE_TIMEOUT", (1.0, 0.3))
    lemonade.hung.set()

    started = time.monotonic()
    with pytest.raises(LemonadeUnresponsiveError):
        hardware_facts.read_system_info(
            lemonade.url, LemonadeClient(base_url=lemonade.url).get_system_info
        )

    assert time.monotonic() - started < 8


def test_a_server_that_only_lacks_the_internet_still_gets_the_long_wait(
    lemonade, monkeypatch
):
    monkeypatch.setattr(hardware_facts, "FIRST_READ_WAIT_S", 20.0)
    monkeypatch.setattr(hardware_facts, "SILENT_READ_WAIT_S", 0.1)
    lemonade.online.clear()
    threading.Timer(1.0, lemonade.online.set).start()

    info, live = hardware_facts.read_system_info(
        lemonade.url, LemonadeClient(base_url=lemonade.url).get_system_info
    )

    assert live and info["devices"]


@pytest.mark.parametrize("change", ["ram", "gpu"])
def test_kept_facts_are_dropped_when_the_pc_changed(
    lemonade, tmp_path, monkeypatch, change
):
    _go_offline(lemonade, tmp_path)
    if change == "ram":
        monkeypatch.setattr(model_fit, "ram_total_gb", lambda: 32.0)
    else:
        monkeypatch.setattr(hardware_facts, "_os_gpus", lambda: ["another card"])
    with pytest.raises(LemonadeUnresponsiveError):
        _client(lemonade).get_hardware_info()


def test_a_live_answer_replaces_kept_facts(lemonade, tmp_path):
    _go_offline(lemonade, tmp_path)
    kept = _client(lemonade).get_hardware_info()
    # Disk space and backend versions are not kept; whether a backend runs here (state) is.
    assert "model_storage" not in kept
    assert kept["recipes"] == {
        "llamacpp": {
            "default_backend": "vulkan",
            "backends": {"vulkan": {"state": "installed"}},
        }
    }

    lemonade.online.set()
    assert hardware_facts._REQUESTS[lemonade.url].done.wait(5)
    assert _client(lemonade).get_hardware_info() == INFO


def test_a_refusal_is_raised_not_covered_by_kept_facts(lemonade, tmp_path):
    _go_offline(lemonade, tmp_path)
    lemonade.online.set()
    lemonade.status = 401
    with pytest.raises(LemonadeAuthError):
        _client(lemonade).get_hardware_info()


def test_an_unanswered_request_is_not_repeated_at_once(lemonade, tmp_path, monkeypatch):
    monkeypatch.setattr(hardware_facts, "REQUEST_TIMEOUT", (1, 0.4))
    _go_offline(lemonade, tmp_path)
    for _ in range(3):
        _client(lemonade).get_hardware_info()
        time.sleep(0.2)
    assert lemonade.reads == 1


def test_gaias_own_server_keeps_its_facts_on_a_new_port(
    lemonade, tmp_path, monkeypatch
):
    monkeypatch.setattr(hardware_facts, "_is_gaias_server", lambda _url: True)
    _go_offline(lemonade, tmp_path)
    assert hardware_facts.kept_facts("http://localhost:1/api/v1") is not None
    monkeypatch.setattr(hardware_facts, "_is_gaias_server", lambda _url: False)
    assert hardware_facts.kept_facts("http://localhost:1/api/v1") is None
    assert hardware_facts.kept_facts("http://10.0.0.5:13305/api/v1") is None


def test_a_damaged_facts_file_is_ignored(lemonade, tmp_path):
    _go_offline(lemonade, tmp_path)
    (tmp_path / hardware_facts.FACTS_FILE).write_text("{not json", encoding="utf-8")
    with pytest.raises(LemonadeUnresponsiveError):
        _client(lemonade).get_hardware_info()


# -- the other things a first message waits on ------------------------------------


def test_the_last_model_is_restored_quickly_offline(lemonade, tmp_path, monkeypatch):
    """The Agent UI takes no message until this answers."""
    from gaia.ui.routers import providers

    monkeypatch.setenv("LEMONADE_BASE_URL", lemonade.url)
    _go_offline(lemonade, tmp_path)
    started = time.monotonic()
    assert providers._check_model_available(MODEL) is None
    assert time.monotonic() - started < 5
    assert lemonade.reads == 1


def test_an_engine_this_pc_cannot_run_is_still_refused_offline(
    lemonade, tmp_path, monkeypatch
):
    from gaia.ui.routers import providers

    monkeypatch.setenv("LEMONADE_BASE_URL", lemonade.url)
    backends = {"vulkan": {"state": "unsupported", "message": "no GPU"}}
    lemonade.info = {**INFO, "recipes": {"llamacpp": {"backends": backends}}}
    _go_offline(lemonade, tmp_path)
    assert "no GPU" in providers._check_model_available(MODEL)


def test_sending_does_not_ask_for_hardware_when_the_model_is_here(
    lemonade, monkeypatch
):
    from gaia.ui import setup_plan

    monkeypatch.setenv("LEMONADE_BASE_URL", lemonade.url)
    monkeypatch.setattr(setup_plan, "_job_model", lambda _job: MODEL)
    lemonade.online.clear()
    started = time.monotonic()
    assert setup_plan.model_need("chat")["needed"] is False
    assert time.monotonic() - started < 5
    assert lemonade.reads == 0


def test_the_image_model_list_opens_offline(lemonade, tmp_path, monkeypatch):
    from gaia.ui.routers import images

    monkeypatch.setenv("LEMONADE_BASE_URL", lemonade.url)
    _go_offline(lemonade, tmp_path)
    started = time.monotonic()
    images._choices()
    assert time.monotonic() - started < 5


@pytest.fixture
def key_replay(lemonade, monkeypatch):
    """The daemon's key replay, which waits for ``/system-info`` as the real one does."""
    monkeypatch.setenv("LEMONADE_BASE_URL", lemonade.url)
    monkeypatch.setattr("gaia.llm.local_only.cloud_blocked", lambda: False)
    monkeypatch.setattr("gaia.llm.cloud_keys.known_providers", lambda: ("fireworks",))
    monkeypatch.setattr(lemonade_client, "resolve_chat_model", lambda: "user.My.Local")
    done = threading.Event()

    def reconnect(_provider):
        _client(lemonade).get_system_info(timeout=20)
        done.set()
        return True

    monkeypatch.setattr("gaia.llm.cloud_keys.reconnect_provider", reconnect)
    return done


def test_starting_lemonade_does_not_wait_for_cloud_keys_offline(lemonade, key_replay):
    from gaia.daemon.lemonade import restore_cloud_keys_without_blocking

    lemonade.online.clear()
    started = time.monotonic()
    restore_cloud_keys_without_blocking()
    assert time.monotonic() - started < 5
    assert not key_replay.is_set()
    lemonade.online.set()
    assert key_replay.wait(5), "the keys were never handed over"


def test_a_cloud_chat_still_gets_its_keys_before_lemonade_is_handed_over(
    lemonade, key_replay, monkeypatch
):
    from gaia.daemon.lemonade import restore_cloud_keys_without_blocking

    monkeypatch.setattr(lemonade_client, "resolve_chat_model", lambda: "fireworks.glm")
    lemonade.online.clear()
    threading.Timer(1.0, lemonade.online.set).start()
    restore_cloud_keys_without_blocking()
    assert key_replay.is_set()


def test_a_chat_sharing_the_uis_request_gets_the_clients_own_error(
    lemonade, monkeypatch
):
    """The status poll often asks first; a chat then joins its request."""
    from gaia.ui.routers import providers

    monkeypatch.setenv("LEMONADE_BASE_URL", lemonade.url)
    lemonade.online.clear()
    lemonade.status = 401
    client = _client(lemonade)
    ui_joined = threading.Event()
    ui_errors = []

    # Hold the 401 until both callers have chosen their request.
    join_or_start = hardware_facts._join_or_start

    def join(url, fetch):
        request = join_or_start(url, fetch)
        if threading.current_thread() is asking:
            ui_joined.set()
        else:
            lemonade.online.set()
        return request

    def ui():
        try:
            providers._read_hardware()
        except providers.ProviderError as e:
            ui_errors.append(e)

    asking = threading.Thread(target=ui)
    monkeypatch.setattr(hardware_facts, "_join_or_start", join)
    monkeypatch.setattr(hardware_facts, "LIVE_WAIT_S", 5.0)
    asking.start()
    try:
        assert ui_joined.wait(5), "UI did not start its hardware request"
        with pytest.raises(LemonadeAuthError):
            client.get_hardware_info()
    finally:
        lemonade.online.set()
        asking.join(5)
    assert not asking.is_alive()
    assert lemonade.reads == 1
    assert [error.status for error in ui_errors] == [502]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows device manager")
def test_windows_lists_the_adapters_that_are_plugged_in():
    from gaia.llm.display_adapters import present_display_adapter_ids

    assert all("\\" in device_id for device_id in present_display_adapter_ids())


def test_starting_lemonade_hands_over_cloud_keys_first_online(lemonade, key_replay):
    from gaia.daemon.lemonade import restore_cloud_keys_without_blocking

    restore_cloud_keys_without_blocking()
    assert key_replay.is_set()
