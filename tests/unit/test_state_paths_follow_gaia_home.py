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


# ---------------------------------------------------------------------------
# Upgrading with GAIA_HOME already set: older versions wrote to ~/.gaia
# ---------------------------------------------------------------------------


@pytest.fixture
def homes(tmp_path, monkeypatch):
    """``(older, new)``: ``~/.gaia`` and the ``GAIA_HOME`` set beside it."""
    older, new = tmp_path / "user" / ".gaia", tmp_path / "gaia"
    older.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(older.parent))
    monkeypatch.setenv("USERPROFILE", str(older.parent))
    monkeypatch.setenv("GAIA_HOME", str(new))
    return older, new


def test_memory_choices_made_before_the_upgrade_still_hold(homes, monkeypatch):
    from gaia.agents.base import memory
    from gaia.agents.base.skill_synthesis import load_synthesis_config

    older, new = homes
    monkeypatch.setattr(memory, "_MEMORY_SETTINGS_PATH", new / "memory_settings.json")
    old_file = older / "memory_settings.json"
    old_file.write_text('{"skill_synthesis": {"enabled": false}}', encoding="utf-8")

    assert not load_synthesis_config(memory._load_memory_settings()).enabled

    memory._save_memory_settings({"system_context_enabled": True})

    settings = memory._load_memory_settings()
    assert settings["system_context_enabled"]
    assert not load_synthesis_config(settings).enabled
    assert "system_context_enabled" not in old_file.read_text(encoding="utf-8")


def test_schedules_made_before_the_upgrade_still_run(homes):
    from gaia.schedule.store import Schedule, TomlScheduleStore

    older, new = homes
    TomlScheduleStore(older / "schedules.toml").add(
        Schedule(name="daily", cron="0 9 * * *", prompt="hi")
    )
    store = TomlScheduleStore(new / "schedules.toml")
    assert list(store.load()) == ["daily"]

    store.remove("daily")
    assert not store.load()


def test_a_sign_in_saved_before_the_upgrade_works_until_forgotten(homes, monkeypatch):
    from gaia.browser import session

    older, new = homes
    monkeypatch.setattr(session, "_load_key", lambda: b"k" * 32)
    site = "https://example.com"
    monkeypatch.setenv("GAIA_HOME", str(older))
    session.save(site, {"cookies": [{"name": "old"}]})
    monkeypatch.setenv("GAIA_HOME", str(new))

    assert session.has_saved(site)
    assert session.load(site) == {"cookies": [{"name": "old"}]}
    assert [s["origin"] for s in session.listing()] == [site]

    session.save(site, {"cookies": [{"name": "new"}]})
    assert session.load(site) == {"cookies": [{"name": "new"}]}
    assert [s["origin"] for s in session.listing()] == [site]

    assert session.forget(site)
    assert not session.has_saved(site)
    assert not session.listing()
