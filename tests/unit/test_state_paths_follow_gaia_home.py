# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""With ``GAIA_HOME`` set, every store resolves inside it, never in ``~/.gaia``."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]

#: What each store resolves its path to, evaluated in a fresh process.
_PATHS = {
    "browser sign-ins": "gaia.browser.session:_sessions_path()",
    "memory settings": "gaia.agents.base.memory:_MEMORY_SETTINGS_PATH",
    "speaker models": "gaia.audio.diarize:MODEL_DIR",
    "code index": "gaia.code_index.sdk:CodeIndexConfig(repo_path='.').cache_dir",
    "engineering": "gaia.engineering.store:default_root()",
    "eval scenarios": "gaia.eval.runner:USER_SCENARIOS_DIR",
    "eval corpus": "gaia.eval.runner:USER_CORPUS_DIR",
    "session analytics": "gaia.factory.harvest.scan:DEFAULT_OUT",
    "schedules": "gaia.schedule.store:DEFAULT_STORE_PATH",
    "web research cache": "gaia.web.tavily:_DEFAULT_DB_PATH",
    "MCP bridge pid": "gaia.cli:_mcp_pid_path()",
}

_PRINT_PATHS = """
import importlib, json, sys
out = {}
for name, spec in json.loads(sys.argv[1]).items():
    module, _, expr = spec.partition(":")
    out[name] = str(eval(expr, vars(importlib.import_module(module))))
print(json.dumps(out))
"""


@pytest.fixture(scope="module")
def resolved(tmp_path_factory):
    root = tmp_path_factory.mktemp("home")
    env = {
        **os.environ,
        "HOME": str(root / "user"),
        "USERPROFILE": str(root / "user"),
        "GAIA_HOME": str(root / "gaia"),
        "PYTHONPATH": str(_REPO / "src"),
    }
    env.pop("GAIA_ENGINEERING_HOME", None)
    run = subprocess.run(
        [sys.executable, "-c", _PRINT_PATHS, json.dumps(_PATHS)],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    return root / "gaia", json.loads(run.stdout.splitlines()[-1])


@pytest.mark.parametrize("name", _PATHS)
def test_store_is_inside_gaia_home(resolved, name):
    home, paths = resolved
    assert Path(paths[name]).resolve().is_relative_to(home.resolve()), paths[name]


def test_purge_plans_to_delete_the_saved_sign_ins(tmp_path, monkeypatch):
    from gaia.browser import session
    from gaia.installer.uninstall_command import _purge_paths

    monkeypatch.setenv("GAIA_HOME", str(tmp_path))

    assert any(session._sessions_path().is_relative_to(p) for p in _purge_paths())
