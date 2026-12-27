# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""GAIA's programs reach servers on this PC with a company proxy configured.

Each real program runs in a scratch home with every proxy setting naming a proxy
that refuses all requests, and a stand-in Lemonade on this PC. It must answer, and
the proxy must be asked for nothing. ``test_tui_control_e2e.py`` does the same for
the terminal UI.

The native agent needs a gaiacpp: ``GAIA_TEST_GAIACPP``, else ``cpp/build``.
"""

import os
import re
import subprocess
import sys

import pytest

from tests.fixtures.daemons import TIED_TO_THIS_RUN, stop_daemons_in
from tests.fixtures.fake_lemonade import ANSWER, FakeLemonade
from tests.fixtures.fake_proxy import FakeProxy
from tests.integration.harness_contract.world import REPO, gaiacpp_binary

pytestmark = pytest.mark.integration

MODEL = "Gemma-4-E4B-it-GGUF"
_SCRUBBED = re.compile(
    r"^(GAIA_|GAIACPP_|LEMONADE_|PYTHONPATH$)|_proxy$", re.IGNORECASE
)
_PYTHON_AGENT = """
from gaia_reference.agent import GaiaAgent, GaiaAgentConfig
agent = GaiaAgent(GaiaAgentConfig(model_id=%r, silent_mode=True))
print(agent.process_query("hi")["result"])
""" % MODEL


def _run(argv, home, env=()):
    base = {k: v for k, v in os.environ.items() if not _SCRUBBED.search(k)}
    base.update(
        HOME=str(home),
        USERPROFILE=str(home),
        GAIA_HOME=str(home / ".gaia"),
        GAIA_MEMORY_DISABLED="1",
        PYTHONPATH=os.pathsep.join(
            [str(REPO / "src"), str(REPO / "hub" / "agents" / "gaia" / "python")]
        ),
        PYTHONIOENCODING="utf-8",
        **TIED_TO_THIS_RUN,
    )
    base.update(env)
    home.mkdir(parents=True, exist_ok=True)
    try:
        return subprocess.run(
            argv,
            cwd=home,
            env=base,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=False,
        )
    finally:
        stop_daemons_in(home / ".gaia")


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["-m", "gaia.cli", "llm", "hi", "--model", MODEL], id="gaia llm"),
        pytest.param(["-c", _PYTHON_AGENT], id="Python agent"),
        pytest.param(
            ["-m", "gaia.cli", "-p", "hi", "--model", MODEL, "--no-memory"],
            id="native agent",
        ),
    ],
)
def test_the_answer_comes_back_and_the_proxy_is_never_asked(argv, tmp_path):
    native = "-p" in argv
    binary = gaiacpp_binary() if native else None
    if native and binary is None:
        pytest.skip("no gaiacpp to run: build cpp/build or set GAIA_TEST_GAIACPP")

    with FakeLemonade(downloaded=[MODEL]) as server, FakeProxy() as proxy:
        env = {**proxy.env, "LEMONADE_BASE_URL": server.base_url}
        if native:
            env["GAIA_GAIACPP_PATH"] = str(binary)
        done = _run([sys.executable, *argv], tmp_path / "home", env)
        chats = server.chats

    said = f"stdout:\n{done.stdout[-2000:]}\nstderr:\n{done.stderr[-3000:]}"
    assert proxy.asked == [], said
    assert done.returncode == 0 and ANSWER in done.stdout, said
    assert chats, said
