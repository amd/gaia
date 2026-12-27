# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""With ``GAIA_HOME`` set, every store resolves inside it, never in ``~/.gaia``."""

import json
import os
import subprocess
import sys
from contextlib import closing
from importlib.util import find_spec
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


def test_new_profile_writes_only_to_its_own_home(tmp_path, monkeypatch):
    from gaia.agents.base.memory_store import MemoryStore
    from gaia.connectors import grants
    from gaia.ui.database import ChatDatabase

    user, home = tmp_path / "user", tmp_path / "gaia"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))
    monkeypatch.setenv("GAIA_HOME", str(home))
    monkeypatch.delenv("GAIA_MEMORY_DB", raising=False)

    with closing(ChatDatabase()) as db:
        session = db.create_session(title="Trip", model="fixture")["id"]
        db.add_message(session, "user", "Train to Oslo")
    with closing(MemoryStore()) as memory:
        memory.store_turn(session, "user", "Train to Oslo")
    grants.grant_agent("mcp-github", "installed:gaia", [])

    with closing(ChatDatabase()) as db:
        assert db.get_messages(session)[0]["content"] == "Train to Oslo"
    with closing(MemoryStore()) as memory:
        assert memory.get_history(session)[0]["content"] == "Train to Oslo"
    assert grants.load_grants()["mcp-github"] == {"installed:gaia": []}
    for name in ("chat/gaia_chat.db", "memory.db", "connectors/grants.json"):
        assert (home / name).is_file()
    assert not (user / ".gaia").exists()


@pytest.mark.parametrize("explicit", [False, True], ids=["gaia-home", "overrides"])
def test_stores_expand_only_a_tilde_in_the_original_path(
    tmp_path, monkeypatch, explicit
):
    from gaia.code_index.sdk import CodeIndexConfig, CodeIndexSDK
    from gaia.engineering.store import default_root
    from gaia.filesystem.index import FileSystemIndexService
    from gaia.scratchpad.service import ScratchpadService

    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.chdir(tmp_path)
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(user))
    monkeypatch.setenv("GAIA_HOME", "$PROFILE_DIR")
    monkeypatch.setenv("PROFILE_DIR", "~/.gaia")
    monkeypatch.delenv("GAIA_ENGINEERING_HOME", raising=False)

    # A tilde introduced by a variable is literal. An explicit override can
    # still point at a folder under the user's home.
    expected = tmp_path / "~" / ".gaia"
    options = {}
    if explicit:
        expected = user / "custom"
        monkeypatch.setenv("GAIA_ENGINEERING_HOME", "~/custom/engineering")
        options["cache_dir"] = "~/custom/code_index"

    sdk = CodeIndexSDK(CodeIndexConfig(repo_path=".", **options))
    assert sdk._cache_dir.resolve().parent == expected.resolve() / "code_index"
    assert default_root() == expected.resolve() / "engineering"
    for service, name in (
        (FileSystemIndexService, "file_index.db"),
        (ScratchpadService, "scratchpad.db"),
    ):
        path = f"~/custom/{name}" if explicit else None
        with closing(service(db_path=path)):
            assert (expected / name).is_file()
    assert not (user / ".gaia").exists()


@pytest.mark.skipif(
    find_spec("gaia_reference") is None,
    reason="The checkout-only reference agent requires the optional hub package",
)
def test_reference_agent_uses_the_selected_store_defaults(tmp_path, monkeypatch):
    from gaia_reference.chat_agent import ChatAgentConfig

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GAIA_HOME", "$PROFILE_DIR")
    monkeypatch.setenv("PROFILE_DIR", "~/selected")
    profile = tmp_path / "~" / "selected"
    config = ChatAgentConfig()
    assert Path(config.filesystem_index_path) == profile / "file_index.db"
    assert Path(config.scratchpad_db_path) == profile / "scratchpad.db"
    custom = ChatAgentConfig(filesystem_index_path="~/custom/files.db")
    assert custom.filesystem_index_path == "~/custom/files.db"


@pytest.mark.parametrize("name", ["GAIA_HOME", "GAIA_CONFIG_DIR"])
def test_profile_roots_follow_the_selected_directory(tmp_path, monkeypatch, name):
    from gaia import security
    from gaia.agents.base.workspace_sandbox import hidden_paths
    from gaia.home import gaia_home

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GAIA_HOME", raising=False)
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.setenv(name, "$PROFILE_DIR")
    monkeypatch.setenv("PROFILE_DIR", "~/selected")
    profile = (tmp_path / "~" / "selected").resolve()
    (profile / "chat").mkdir(parents=True)
    assert gaia_home().resolve() == profile
    assert str(profile) in security._gaia_state_dirs()
    assert str(profile) in hidden_paths()
    assert str(profile / "devices") in security._secret_directories()
    assert security._chat_data_root(profile / "chat" / "uploads") == profile / "chat"


def test_audio_tool_and_media_view_use_the_same_profile(tmp_path, monkeypatch):
    from gaia import config
    from gaia.agents.tools import audio_generation_tools
    from gaia.home import gaia_home
    from gaia.ui.generated_media import media_dir

    monkeypatch.chdir(tmp_path)
    user = tmp_path / "user"
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(user))
    monkeypatch.setenv("GAIA_HOME", "$PROFILE_DIR")
    monkeypatch.setenv("PROFILE_DIR", "~/selected")
    monkeypatch.setattr(config, "GAIA_CONFIG_DIR", gaia_home())
    monkeypatch.setattr(audio_generation_tools, "LemonadeClient", lambda **_: None)
    monkeypatch.setattr("gaia.agents.base.tools.tool", lambda **_: lambda fn: fn)

    host = audio_generation_tools.AudioGenerationToolsMixin()
    host.init_audio_generation()
    assert host.audio_gen_output_dir == media_dir("audio").resolve()
    assert host.audio_gen_output_dir.is_dir()
    assert not user.exists()
    host.init_audio_generation(output_dir="~/custom")
    assert host.audio_gen_output_dir == (user / "custom").resolve()


def test_embedded_client_follows_the_server_when_a_variable_contains_tilde(
    tmp_path, monkeypatch
):
    from gaia.llm import lemonade_client
    from gaia.llm.lemonade_embedded import EmbeddedLemonade

    monkeypatch.chdir(tmp_path)
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(tmp_path / "user"))
    monkeypatch.setenv("GAIA_HOME", "$PROFILE_DIR/gaia")
    monkeypatch.setenv("PROFILE_DIR", "~/nested")

    # Only a tilde in the original value expands, not one introduced by a variable.
    server = EmbeddedLemonade().root
    assert server == (tmp_path / "~" / "nested" / "gaia" / "lemonade").resolve()
    for root, port in [(server, 3001), (tmp_path / "user/nested/gaia/lemonade", 3002)]:
        root.mkdir(parents=True)
        (root / "state.json").write_text(json.dumps({"port": port}), encoding="utf-8")
    assert lemonade_client.gaia_lemonade_port() == 3001
    log = lemonade_client.embedded_lemonade_log_path("http://localhost:3001")
    assert log == server / "lemond.log"


def test_config_dir_alone_keeps_the_runtime_with_its_daemon(tmp_path, monkeypatch):
    from gaia.daemon.paths import host_dir
    from gaia.llm.lemonade_embedded import EmbeddedLemonade
    from gaia.ui.database import default_db_path
    from gaia.ui.utils import uploads_dir

    user, config = tmp_path / "user", tmp_path / "config"
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(user))
    monkeypatch.delenv("GAIA_HOME", raising=False)
    monkeypatch.delenv("GAIA_DAEMON_HOME", raising=False)
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(config))

    assert default_db_path() == config / "chat" / "gaia_chat.db"
    assert uploads_dir() == user / ".gaia" / "chat" / "uploads"
    assert host_dir() == user / ".gaia" / "host"
    assert EmbeddedLemonade().root == host_dir().parent / "lemonade"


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
