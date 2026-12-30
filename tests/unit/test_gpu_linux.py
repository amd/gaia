# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A Linux GPU Lemonade lists but this account can't use (#12072)."""

import json
import stat
import sys
from unittest.mock import Mock, patch

import pytest
import responses

from gaia.llm import gpu_linux
from gaia.llm import lemonade_client as lc
from gaia.llm.lemonade_client import (
    CHAT_LLAMACPP_ARGS,
    LemonadeClient,
    LemonadeClientError,
)

BASE = "http://localhost:13305/api/v1"
MODEL = "Gemma-4-E4B-it-GGUF"
INFO = {
    "devices": {"amd_gpu": [{"name": "Radeon 8060S", "available": True}]},
    "recipes": {"llamacpp": {"default_backend": "vulkan"}},
}
BLOCKED = "Your account can't open the GPU. Add your account to the render group."
# llama-server's own words, from the Strix Halo run in the issue.
ENGINE_SAID = (
    '[Error] (Process) error while handling argument "--override-tensor": '
    "unknown buffer type\n"
)


@pytest.fixture
def pc(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")

    def add(name="renderD128", vendor="0x1002", node=True):
        device = tmp_path / "sys/class/drm" / name / "device"
        device.mkdir(parents=True)
        (device / "vendor").write_text(vendor + "\n")
        (tmp_path / "dev/dri").mkdir(parents=True, exist_ok=True)
        if node:
            (tmp_path / "dev/dri" / name).touch()

    add.root = tmp_path
    return add


@pytest.mark.gpu_host_probe
class TestAccessProblem:
    def test_no_gpu_or_one_that_opens_is_no_problem(self, pc):
        assert gpu_linux.access_problem(pc.root) is None
        pc()
        assert gpu_linux.access_problem(pc.root) is None

    def test_a_blocked_gpu_names_the_group_that_opens_it(self, pc, monkeypatch):
        pc()
        monkeypatch.setattr(gpu_linux, "_can_open", lambda node: False)
        monkeypatch.setattr(gpu_linux, "_group_name", lambda gid: "render")
        problem = gpu_linux.access_problem(pc.root)
        assert "dev/dri/renderD128" in problem
        assert "Add your account to the render group" in problem
        assert "restart GAIA" in problem

    def test_a_device_owned_by_root_only_asks_for_access(self, pc, monkeypatch):
        pc()
        monkeypatch.setattr(gpu_linux, "_can_open", lambda node: False)
        monkeypatch.setattr(gpu_linux, "_group_name", lambda gid: None)
        assert "read and write access" in gpu_linux.access_problem(pc.root)

    def test_a_missing_device_is_named(self, pc):
        pc(node=False)
        assert "is missing" in gpu_linux.access_problem(pc.root)

    def test_one_gpu_that_opens_is_enough(self, pc):
        pc(node=False)
        pc("renderD129")
        assert gpu_linux.access_problem(pc.root) is None

    def test_an_nvidia_gpu_is_not_judged_by_its_render_node(self, pc):
        pc(vendor="0x10de", node=False)
        assert gpu_linux.access_problem(pc.root) is None

    def test_other_systems_are_not_checked(self, pc, monkeypatch):
        pc(node=False)
        monkeypatch.setattr(sys, "platform", "win32")
        assert gpu_linux.access_problem(pc.root) is None


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(lc, "preferred_llamacpp_backend", lambda: "vulkan")
    monkeypatch.setattr(lc.time, "sleep", lambda _s: None)
    monkeypatch.setattr(LemonadeClient, "is_users_server", lambda self: False)
    return LemonadeClient(base_url=BASE, verbose=False)


def _load(client, on_load, model=MODEL):
    """Load *model* with ``/load`` answered by *on_load*; (error, sent bodies)."""
    bodies, error = [], None

    def answer(request):
        bodies.append(json.loads(request.body))
        return on_load()

    with (
        responses.RequestsMock(assert_all_requests_are_fired=False) as rsps,
        patch.object(client, "get_hardware_info", return_value=INFO),
    ):
        catalog = [{"id": model, "recipe": "llamacpp", "downloaded": True}]
        rsps.add(responses.GET, f"{BASE}/models", json={"data": catalog})
        rsps.add_callback(responses.POST, f"{BASE}/load", callback=answer)
        try:
            client.load_model(model, ctx_size=65536, prompt=False, load_retries=0)
        except LemonadeClientError as e:
            error = str(e)
    return error, bodies


def _loads():
    return 200, {}, '{"status": "success"}'


def _crashes():
    body = {
        "error": {"code": "model_load_error", "message": "llama-server failed to start"}
    }
    return 500, {}, json.dumps(body)


def test_a_gpu_that_opens_gets_the_token_tables(client):
    error, bodies = _load(client, _loads)
    assert error is None
    assert bodies[0]["llamacpp_args"] == lc.with_gpu_token_embd(CHAT_LLAMACPP_ARGS)


def test_a_blocked_gpu_loads_without_the_vulkan_flag(client, monkeypatch):
    monkeypatch.setattr(gpu_linux, "access_problem", lambda: BLOCKED)
    with patch.object(client.log, "warning") as warned:
        error, bodies = _load(client, _loads)
    assert error is None
    assert bodies[0]["llamacpp_args"] == CHAT_LLAMACPP_ARGS
    assert any(BLOCKED in str(c) for c in warned.call_args_list)


def test_a_failed_load_on_a_blocked_gpu_names_the_group(client, monkeypatch):
    monkeypatch.setattr(gpu_linux, "access_problem", lambda: BLOCKED)
    error, _ = _load(client, _crashes)
    assert BLOCKED in error
    assert "graphics driver" not in error
    assert "GGML_VK_DISABLE_COOPMAT" not in error


def test_qwen4_on_a_blocked_gpu_is_warned_about_too(client, monkeypatch):
    qwen4 = "Qwen4-35B-A3B-GGUF"
    with patch.object(client.log, "warning") as warned:
        _load(client, _loads, qwen4)
        assert not any("on the CPU" in str(c) for c in warned.call_args_list)
        monkeypatch.setattr(gpu_linux, "access_problem", lambda: BLOCKED)
        error, bodies = _load(client, _loads, qwen4)
    assert error is None
    assert bodies[0]["llamacpp_args"] == CHAT_LLAMACPP_ARGS
    assert any(BLOCKED in str(c) for c in warned.call_args_list)


def test_a_load_short_of_memory_says_so_on_a_blocked_gpu(client, monkeypatch, tmp_path):
    monkeypatch.setattr(gpu_linux, "access_problem", lambda: BLOCKED)
    log = tmp_path / "lemond.log"
    log.write_text("")
    monkeypatch.setattr(lc, "embedded_lemonade_log_path", lambda _url=None: log)

    def crash():
        log.write_text("ggml_backend_cpu_buffer_type_alloc_buffer: failed to allocate")
        return _crashes()

    error, _ = _load(client, crash)
    assert error.index("ran out of memory") < error.index(BLOCKED)


@pytest.mark.parametrize("this_load", [True, False])
def test_the_servers_log_says_whether_llamacpp_found_a_gpu(
    client, monkeypatch, tmp_path, this_load
):
    log = tmp_path / "lemond.log"
    log.write_text("started\n" if this_load else ENGINE_SAID)
    monkeypatch.setattr(lc, "embedded_lemonade_log_path", lambda _url=None: log)

    def crash():
        with log.open("a") as f:
            f.write(ENGINE_SAID if this_load else "something else\n")
        return _crashes()

    error, _ = _load(client, crash)
    assert ("found no GPU it can use" in error) is this_load
    assert ("update your graphics driver" in error) is not this_load


def test_log_rotating_before_load_does_not_block_model(client, monkeypatch):
    log = Mock()
    log.is_file.return_value = True
    log.stat.side_effect = FileNotFoundError("log rotated")
    monkeypatch.setattr(lc, "embedded_lemonade_log_path", lambda _url=None: log)
    with patch.object(lc.log, "debug") as debug:
        error, sent = _load(client, _loads)
    assert error is None and len(sent) == 1
    assert any("log rotated" in str(c) for c in debug.call_args_list)


def test_busy_log_does_not_hide_the_server_error(client, monkeypatch):
    log = Mock()
    log.is_file.return_value = True
    log.stat.return_value.st_mode = stat.S_IFREG
    log.stat.return_value.st_size = 10
    log.open.side_effect = PermissionError("log busy")
    monkeypatch.setattr(lc, "embedded_lemonade_log_path", lambda _url=None: log)
    with patch.object(lc.log, "warning") as warned:
        error, sent = _load(client, _crashes)
    assert len(sent) == 1 and "llama-server failed to start" in error
    assert any("log busy" in str(c) for c in warned.call_args_list)


def test_log_stat_error_does_not_reuse_an_older_gpu_error(
    client, monkeypatch, tmp_path
):
    old = tmp_path / "lemond.log"
    old.write_text(ENGINE_SAID)
    unreadable = Mock()
    # On Python 3.14 is_file() can return False for a permissions error.
    unreadable.is_file.return_value = False
    unreadable.stat.side_effect = PermissionError("cannot check size")
    paths = Mock(side_effect=[unreadable, old])
    monkeypatch.setattr(lc, "embedded_lemonade_log_path", paths)

    with patch.object(lc.log, "warning") as warned:
        error, sent = _load(client, _crashes)
    assert len(sent) == 1 and "llama-server failed to start" in error
    assert "found no GPU it can use" not in error
    assert any("cannot check size" in str(c) for c in warned.call_args_list)


def test_first_load_can_read_the_newly_created_log(monkeypatch, tmp_path):
    log = tmp_path / "lemond.log"
    monkeypatch.setattr(lc, "embedded_lemonade_log_path", lambda _url=None: log)
    start = lc._server_log_size(BASE)
    log.write_bytes(ENGINE_SAID.encode())
    assert lc._server_log_since(BASE, start) == ENGINE_SAID


def test_no_matching_server_at_start_does_not_read_another_log(monkeypatch, tmp_path):
    unrelated = tmp_path / "lemond.log"
    unrelated.write_text(ENGINE_SAID)
    paths = Mock(side_effect=[None, unrelated])
    monkeypatch.setattr(lc, "embedded_lemonade_log_path", paths)
    assert lc._server_log_since(BASE, lc._server_log_size(BASE)) == ""
    paths.assert_called_once_with(BASE)


def test_log_tail_after_truncation_is_limited_to_the_latest_bytes(
    monkeypatch, tmp_path
):
    log = tmp_path / "lemond.log"
    monkeypatch.setattr(lc, "embedded_lemonade_log_path", lambda _url=None: log)
    log.write_bytes(b"x" * (300 * 1024))
    start = lc._server_log_size(BASE)
    log.write_bytes(b"old line" + b"y" * (256 * 1024 - 3) + b"end")
    assert lc._server_log_since(BASE, start) == "y" * (256 * 1024 - 3) + "end"
