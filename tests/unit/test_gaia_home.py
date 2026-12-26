# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""GAIA_HOME must relocate every listed write site, not only config.json."""

from pathlib import Path

import pytest


def test_gaia_home_prefers_gaia_home_over_config_dir(tmp_path, monkeypatch):
    from gaia.config import gaia_home

    relocated = tmp_path / "relocated"
    other = tmp_path / "config-dir"
    monkeypatch.setenv("GAIA_HOME", str(relocated))
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(other))
    assert gaia_home() == relocated


def test_gaia_home_falls_back_to_config_dir(tmp_path, monkeypatch):
    from gaia.config import gaia_home

    other = tmp_path / "config-dir"
    monkeypatch.delenv("GAIA_HOME", raising=False)
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(other))
    assert gaia_home() == other


def test_gaia_home_defaults_to_dot_gaia(tmp_path, monkeypatch):
    from gaia.config import gaia_home

    monkeypatch.delenv("GAIA_HOME", raising=False)
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert gaia_home() == tmp_path / ".gaia"


def test_listed_write_sites_stay_out_of_real_home(tmp_path, monkeypatch):
    """HOME/.gaia must stay empty when GAIA_HOME points somewhere else."""
    fake_home = tmp_path / "home"
    relocated = tmp_path / "gaia-home"
    fake_home.mkdir()
    relocated.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("GAIA_HOME", str(relocated))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    from gaia.filesystem.index import FileSystemIndexService
    from gaia.mcp.context7_cache import Context7Cache, Context7RateLimiter
    from gaia.scratchpad.service import ScratchpadService
    from gaia.security import PathValidator
    from gaia.ui.database import ChatDatabase, default_db_path

    pytest.importorskip("gaiapy")
    from gaia_reference.chat_agent import ChatAgentConfig

    validator = PathValidator(allowed_paths=[])
    cache = Context7Cache()
    limiter = Context7RateLimiter()
    index = FileSystemIndexService()
    scratchpad = ScratchpadService()
    db = ChatDatabase()
    try:
        config = ChatAgentConfig()
        assert validator.cache_dir == relocated / "cache"
        assert cache.cache_dir == relocated / "cache" / "context7"
        assert limiter.state_file.parent == relocated / "cache" / "context7"
        assert Path(db._db_path) == default_db_path()
        assert default_db_path() == relocated / "chat" / "gaia_chat.db"
        assert Path(config.filesystem_index_path) == relocated / "file_index.db"
        assert Path(config.scratchpad_db_path) == relocated / "scratchpad.db"
        assert (relocated / "file_index.db").exists()
        assert (relocated / "scratchpad.db").exists()
        assert not (fake_home / ".gaia").exists()
    finally:
        db.close()


def test_gaia_home_carries_config_json(tmp_path, monkeypatch, reload_module):
    """A run with its own GAIA_HOME must not read or write ~/.gaia/config.json.

    CI's cold `gaia init --profile npu` runs under a scratch GAIA_HOME, yet saved
    default_device=npu to the runner's real home, where a later job read it.
    """
    from gaia import config as config_mod

    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "run-home"))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.delenv("GAIA_CONFIG_FILE", raising=False)
    config_mod = reload_module(config_mod)
    assert config_mod.GAIA_CONFIG_FILE == tmp_path / "run-home" / "config.json"
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(tmp_path / "cfg"))
    config_mod = reload_module(config_mod)
    assert config_mod.GAIA_CONFIG_FILE == tmp_path / "cfg" / "config.json"


@pytest.mark.parametrize(
    "env, expected",
    [
        ({"GAIA_CONFIG_FILE": "~/mine.json"}, "user/mine.json"),
        ({"GAIA_CONFIG_FILE": "  ~/$SUB/mine.json  "}, "user/work/mine.json"),
        ({"GAIA_CONFIG_FILE": ""}, "run-home/config.json"),
        ({"GAIA_CONFIG_FILE": "   "}, "run-home/config.json"),
        (
            {"GAIA_CONFIG_FILE": "", "GAIA_CONFIG_DIR": "~/$SUB"},
            "user/work/config.json",
        ),
    ],
    ids=["tilde", "tilde-and-variable", "empty", "blank", "config-dir"],
)
def test_gaia_config_file_expands_and_blank_is_unset(
    tmp_path, monkeypatch, reload_module, env, expected
):
    """An unexpanded ~ quietly read defaults, and a blank value crashed on "."."""
    from gaia import config as config_mod

    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "user"))
    monkeypatch.setenv("SUB", "work")
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "run-home"))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    path = tmp_path / expected
    path.parent.mkdir(parents=True)
    path.write_text('{"default_model": "Saved-GGUF"}', encoding="utf-8")

    config_mod = reload_module(config_mod)
    assert config_mod.GAIA_CONFIG_FILE == path
    assert config_mod.GaiaConfig.load().default_model == "Saved-GGUF"


def test_gaia_home_expansion_matches_shared_table(monkeypatch):
    """Every reader of these paths is held to tests/fixtures/gaia_home_expand_cases.json."""
    import json
    import ntpath
    import os
    import posixpath
    import sys

    from gaia.daemon import strays
    from gaia.daemon.paths import host_dir
    from gaia.home import gaia_home

    fixture_path = (
        Path(__file__).resolve().parents[1] / "fixtures" / "gaia_home_expand_cases.json"
    )
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))

    monkeypatch.delenv("GAIA_DAEMON_HOME", raising=False)
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.delenv("UNDEF", raising=False)
    monkeypatch.delenv("UNCLOSED", raising=False)
    for k, v in fixture["env"].items():
        monkeypatch.setenv(k, v)

    os_key = "windows" if sys.platform == "win32" else "posix"
    native_home = (
        fixture["windows_home"] if sys.platform == "win32" else fixture["posix_home"]
    )
    monkeypatch.setenv("HOME", fixture["posix_home"])
    monkeypatch.setenv("USERPROFILE", fixture["windows_home"])

    for case in fixture["cases"]:
        raw = case["raw"]
        assert posixpath.expandvars(posixpath.expanduser(raw)) == case["posix"], case[
            "name"
        ]
        assert ntpath.expandvars(ntpath.expanduser(raw)) == case["windows"], case[
            "name"
        ]
        if not raw:
            continue
        monkeypatch.setenv("GAIA_HOME", raw)
        expected = Path(case[os_key])
        assert gaia_home() == expected, case["name"]
        assert host_dir() == expected / "host", case["name"]
        monkeypatch.setenv("GAIA_DAEMON_HOME", raw)
        assert host_dir() == expected, case["name"]
        assert strays.home_from_environ(dict(os.environ)) == expected, case["name"]
        monkeypatch.delenv("GAIA_DAEMON_HOME")

    # Confirm HOME/USERPROFILE weren't confused: bare ~ reaches native_home.
    monkeypatch.setenv("GAIA_HOME", "~")
    assert gaia_home() == Path(native_home)
