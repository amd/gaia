# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia init` on a Lemonade the user runs installs no backend there.

Init promises a user's server that it "does not change the server's own
settings". The llama.cpp step kept that promise; the NPU step installed
FastFlowLM on every PC with an NPU, the user's server included. Driven over
real HTTP against the stand-in server, so the test sees what reached it.
"""

import pytest

from gaia.installer.init_command import InitCommand
from tests.fixtures.fake_lemonade import FakeLemonade

# The stand-in server answers on a loopback socket.
pytestmark = pytest.mark.allow_network


@pytest.fixture
def tried(monkeypatch):
    """Backends init set out to install; the real method still runs."""
    specs = []
    real = InitCommand._install_backend

    def record(self, backend_spec=None, recipe=None):
        specs.append(backend_spec)
        return real(self, backend_spec, recipe)

    monkeypatch.setattr(InitCommand, "_install_backend", record)
    return specs


@pytest.fixture
def npu_server(monkeypatch):
    with FakeLemonade(env={"FAKE_LEMONADE_NPU": "1"}) as server:
        monkeypatch.setenv("LEMONADE_BASE_URL", server.base_url)
        yield server


def _installs(server):
    return [
        r for r in server.requests if r.method == "POST" and r.path.endswith("/install")
    ]


def test_users_server_gets_no_npu_or_llamacpp_backend(npu_server, tried, capsys):
    cmd = InitCommand(profile="chat", yes=True)
    assert cmd._lemonade_base_url == npu_server.base_url

    cmd._enable_npu_if_present()
    assert cmd._ensure_llamacpp_backend()

    assert tried == []
    assert _installs(npu_server) == []
    out = capsys.readouterr().out
    assert "NPU detected" in out
    assert "flm:npu" in out


def test_gaias_own_server_still_gets_the_npu_backend(npu_server, tried, monkeypatch):
    """The control: the same NPU PC on GAIA's own server installs FastFlowLM."""
    cmd = InitCommand(profile="chat", yes=True)
    monkeypatch.setattr(cmd, "_lemonade_base_url", None)

    cmd._enable_npu_if_present()

    assert tried == ["flm:npu"]
