# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check the public environment reference and the readers behind its shared names."""

import re
import sys
from pathlib import Path

import pytest

from gaia.agents.base.agent import default_max_steps
from gaia.connectors.providers.microsoft import MicrosoftOAuthProvider
from gaia.env import is_internal_secret
from gaia.llm.lemonade_client import configured_lemonade_url, resolve_ctx_size
from gaia.ui.sidecar.proxy import SidecarProxy
from util import gen_env_reference as gen
from util.env_registry import INTERNAL, PUBLIC, SHARED

ROOT = Path(__file__).resolve().parents[2]


def test_every_public_setting_has_one_row_and_no_private_entries_leak():
    gen.check_registry(gen.source_names())
    reference = gen.REFERENCE.read_text(encoding="utf-8")
    assert reference == gen.render(), f"Run {gen.FIX}"
    rows = re.findall(r"^\| `(\w+)` \|", reference, re.MULTILINE)
    assert sorted(rows) == sorted(name for group in PUBLIC.values() for name in group)
    assert not set(rows).intersection(INTERNAL)
    assert not any(is_internal_secret(name) for name in rows)
    assert "GAIA_GAIA_SIDECAR_TOKEN" in INTERNAL
    assert "GAIA_GUARDED_FOLDERS" in INTERNAL
    assert {"GAIA_COPY_TEXT", "GAIA_NOTIFY_MS"} <= INTERNAL.keys()
    assert "GAIA_SKILL_" not in rows and "GAIA_SKILL_" not in INTERNAL
    assert "GAIA_SKILL_SUGGEST_TAU" in rows
    tools = ("BROWSER", "DATA", "ENGINEERING", "MAIL", "MEDIA", "SKILL", "WORKSPACE")
    for tool in tools:
        assert f"GAIA_{tool}_PYTHON" in rows
    assert "GAIA_GATEWAY_BASE_URL" in rows
    assert "GAIA_MAX_INDEXED_FILES" in rows
    assert "GAIA_DB_PATH" not in rows  # A Python constant, never an environment lookup.
    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    active = re.findall(r"^([A-Z][A-Z0-9_]+)=", template, re.MULTILINE)
    assert set(active) <= set(rows)


def test_shared_names_reach_both_harnesses(monkeypatch, tmp_path):
    # Run the actual Python readers with no server, model load or saved choices.
    monkeypatch.setenv("GAIA_CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.delenv("GAIA_LEMONADE_EMBEDDED", raising=False)
    settings = {
        "GAIA_AGENT_MAX_STEPS": "37",
        "GAIA_CTX_SIZE": "50000",
        "LEMONADE_BASE_URL": "http://127.0.0.1:1/api/v1",
    }
    assert settings.keys() == SHARED.keys()
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    assert default_max_steps() == 37
    assert resolve_ctx_size(device="cpu") == 50000
    assert configured_lemonade_url() == settings["LEMONADE_BASE_URL"]

    # Count uses of native Setting IDs in the executable, not declarations in
    # cpp/src/settings.cpp or mentions in help. Native CLI tests cover precedence.
    table = (ROOT / gen.cpp.SETTINGS_TABLE).read_text(encoding="utf-8")
    names = dict(gen.cpp.SETTING_ROW.findall(table))
    native = ROOT / "cpp/agents/gaiacpp"
    consumed = {
        names[setting]
        for filename in ("main.cpp", "gaia_setup.cpp")
        for setting in gen.cpp.SETTING_USE.findall(
            (native / filename).read_text(encoding="utf-8")
        )
        if setting in names
    }
    assert SHARED.keys() <= consumed


def test_composed_names_match_their_readers(monkeypatch):
    monkeypatch.setattr(
        "gaia.connectors.store.peek_provider_credentials", lambda _id: {}
    )
    names = {"GAIA_GAIA_SIDECAR_TIMEOUT"}
    monkeypatch.setenv("GAIA_GAIA_SIDECAR_TIMEOUT", "23")
    proxy = SidecarProxy("http://127.0.0.1:1", agent_id="gaia", session=object())
    assert proxy.timeout == 23
    for provider in ("microsoft", "microsoft_work"):
        prefix = f"GAIA_{provider.upper()}_CLIENT"
        for suffix in ("ID", "SECRET"):
            name = f"{prefix}_{suffix}"
            names.add(name)
            monkeypatch.setenv(name, f"{provider}-{suffix}")
        connector = MicrosoftOAuthProvider(provider_id=provider)
        assert connector.client_id == f"{provider}-ID"
        assert connector.client_secret == f"{provider}-SECRET"
    assert names == gen.DERIVED


def test_finds_constants_direct_lookups_and_native_settings(tmp_path):
    files = {
        "src/gaia/one.py": (
            '# "GAIA_COMMENT"\nGAIA_CONSTANT = 1\n'
            'env_name = "GAIA_ONE"\nvalue = os.getenv(env_name)\n'
            'other = os.environ.get("GAIA_TWO")\n'
        ),
        "src/gaia/apps/webui/services/host.cjs": "if (process.env.GAIA_DESKTOP) launch()",
        "src/gaia/apps/webui/node_modules/module.cjs": "process.env.GAIA_VENDOR",
        "hub/agents/gaia/python/gaiapy/demo.py": "os.getenv('GAIA_AGENT_TEST')",
        "hub/agents/gaia/npm/src/demo.ts": "process.env.GAIA_SIDECAR",
        "tui/internal/theme.go": 'const name = "GAIA_THEME"',
        "tui/internal/install.go": (
            'cmd.Env = append(os.Environ(), "GAIA_PIN="+tag, "GAIA_CLI_ONLY=1")'
        ),
        "src/gaia/apps/webui/services/shell.cjs": (
            "spawn(shell, [], {env: { GAIA_ZDOTDIR: dir, GAIA_USER_ZDOTDIR: user }})"
        ),
        "tui/internal/demo_test.go": 'os.Getenv("GAIA_FIXTURE")',
        gen.cpp.SETTINGS_TABLE: '{Setting::Window, "GAIA_NATIVE", ""},',
        "cpp/agents/gaiacpp/main.cpp": "auto x = setting(Setting::Window);",
    }
    for path, content in files.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    assert gen.source_names(tmp_path) == {
        "GAIA_ONE",
        "GAIA_TWO",
        "GAIA_DESKTOP",
        "GAIA_AGENT_TEST",
        "GAIA_SIDECAR",
        "GAIA_THEME",
        "GAIA_PIN",
        "GAIA_CLI_ONLY",
        "GAIA_ZDOTDIR",
        "GAIA_USER_ZDOTDIR",
        "GAIA_NATIVE",
    }


def test_non_settings_are_excluded_only_in_their_source_files(tmp_path):
    examples = {
        "src/gaia/ui/sidecar/profiles.py": '__all__ = ["GAIA_PROFILE"]',
        "src/gaia/llm/npu_linux.py": 'delimiter = "GAIA_EOF"',
        "src/gaia/gaiacpp_client/agent.py": 'key.startswith("GAIA_SKILL_")',
    }
    for path, content in examples.items():
        source = tmp_path / path
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(content, encoding="utf-8")
    assert gen.source_names(tmp_path) == set()
    lookups = {"profiles.py": "GAIA_PROFILE", "npu_linux.py": "GAIA_EOF"}
    for filename, name in lookups.items():
        source = tmp_path / "src/gaia" / filename
        source.write_text(f'os.getenv("{name}")', encoding="utf-8")
    assert gen.source_names(tmp_path) == set(lookups.values())


def test_reports_new_and_stale_names_together(monkeypatch):
    monkeypatch.setattr(gen, "PUBLIC", {"Example": {"GAIA_GONE": "Old setting."}})
    monkeypatch.setattr(gen, "INTERNAL", {})
    monkeypatch.setattr(gen, "DERIVED", set())
    with pytest.raises(ValueError, match=r"GAIA_NEW\n.*GAIA_GONE"):
        gen.check_registry({"GAIA_NEW"})


def test_ambiguous_and_blank_descriptions_fail(monkeypatch):
    monkeypatch.setattr(gen, "PUBLIC", {"Example": {"GAIA_HOME": "Folder."}})
    monkeypatch.setattr(gen, "INTERNAL", {"GAIA_HOME": "Duplicate."})
    with pytest.raises(ValueError, match="more than one group"):
        gen.check_registry(set())
    monkeypatch.setattr(gen, "INTERNAL", {"GAIA_EMPTY": " "})
    with pytest.raises(ValueError, match="one-line description"):
        gen.check_registry(set())


def test_check_rejects_stale_reference_without_overwriting(
    monkeypatch, tmp_path, capsys
):
    target = tmp_path / "environment.mdx"
    target.write_text("stale", encoding="utf-8")
    monkeypatch.setattr(gen, "REFERENCE", target)
    monkeypatch.setattr(gen, "source_names", set)
    monkeypatch.setattr(gen, "check_registry", lambda _names: None)
    monkeypatch.setattr(sys, "argv", ["gen_env_reference.py", "--check"])
    assert gen.main() == 1
    assert gen.FIX in capsys.readouterr().err
    assert target.read_text(encoding="utf-8") == "stale"


def test_inventory_lists_private_names_without_values(monkeypatch, capsys):
    monkeypatch.setenv("GAIA_GAIA_SIDECAR_TOKEN", "secret-value-must-not-leak")
    monkeypatch.setattr(sys, "argv", ["gen_env_reference.py", "--list"])
    assert gen.main() == 0
    output = capsys.readouterr().out
    assert "GAIA_GAIA_SIDECAR_TOKEN\tinternal\t" in output
    assert "LEMONADE_BASE_URL\tpublic\t" in output
    assert "secret-value-must-not-leak" not in output
