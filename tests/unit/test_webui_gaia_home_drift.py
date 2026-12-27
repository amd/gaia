# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The desktop app's copy of GAIA's home rules, run against Python's.

``services/gaia-home.cjs`` resolves the folders the Electron app shares with
the Python side. A drift here means the app reads one tree while the backend,
daemon and agents write another.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from gaia.config import gaia_agents_dir
from gaia.daemon.paths import host_dir, instance_path
from gaia.home import gaia_home

REPO = Path(__file__).resolve().parents[2]
HELPER = REPO / "src" / "gaia" / "apps" / "webui" / "services" / "gaia-home.cjs"

_RESOLVE = """
const h = require(process.argv[1]);
process.stdout.write(JSON.stringify({
  home: h.gaiaHome(),
  agents: h.gaiaAgentsDir(),
  host: h.daemonHostDir(),
  instance: h.daemonInstanceFile(),
}));
"""

_VARS = ("GAIA_HOME", "GAIA_CONFIG_DIR", "GAIA_DAEMON_HOME")


@pytest.fixture(name="node")
def _node():
    node = shutil.which("node")
    if node is None:
        pytest.skip("needs node to run the desktop app's helper")
    return node


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"GAIA_HOME": "{tmp}/alt"},
        {"GAIA_HOME": "  {tmp}/padded  "},
        {"GAIA_HOME": "~/under-home"},
        {"GAIA_HOME": "$GAIA_TEST_BASE/g", "GAIA_TEST_BASE": "{tmp}"},
        {"GAIA_HOME": "   ", "GAIA_CONFIG_DIR": "{tmp}/config-only"},
        {"GAIA_CONFIG_DIR": "{tmp}/config-only"},
        {"GAIA_HOME": "{tmp}/alt", "GAIA_DAEMON_HOME": "{tmp}/daemon"},
        {"GAIA_DAEMON_HOME": "  ~/$GAIA_TEST_SUB/d  ", "GAIA_TEST_SUB": "work"},
        {"GAIA_HOME": "{tmp}/alt", "GAIA_DAEMON_HOME": "   "},
    ],
    ids=[
        "default",
        "gaia-home",
        "padded",
        "tilde",
        "env-var",
        "blank-home-config-dir",
        "config-dir-only",
        "daemon-home",
        "daemon-home-expanded",
        "blank-daemon-home",
    ],
)
def test_helper_matches_python(node, mock_home, monkeypatch, env):
    for name in _VARS:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value.replace("{tmp}", mock_home.as_posix()))

    out = subprocess.run(
        [node, "-e", _RESOLVE, str(HELPER)],
        env=dict(os.environ),
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    js = {key: Path(value) for key, value in json.loads(out.stdout).items()}

    assert js == {
        "home": gaia_home(),
        "agents": gaia_agents_dir(),
        "host": host_dir(),
        "instance": instance_path(),
    }, f"{HELPER.relative_to(REPO)} resolves differently from Python for {env}"
