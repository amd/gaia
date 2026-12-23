# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check credentials and settings at the executable boundary for each Python launcher."""

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from gaia import config, harness_cli
from gaia.daemon.sidecars import native_launch
from gaia.gaiacpp_client import Session, run

URL = "https://lemonade.example:8443/api/v1"
KEY = "fixture-credential"


@pytest.fixture(autouse=True)
def saved(monkeypatch, tmp_path):
    from gaia.connectors import store

    for name in (
        "GAIA_BASE_URL",
        "GAIA_CPP_BASE_URL",
        "GAIA_API_KEY",
        "GAIA_CONFIG_DIR",
        "GAIA_CONFIG_FILE",
        "GAIACPP_CONFIG",
        "LEMONADE_BASE_URL",
        "LEMONADE_API_KEY",
        "GAIA_LEMONADE_EMBEDDED",
        "GAIA_FEATURE_TIER",
        "GAIA_MAX_HELPERS",
        "GAIA_DEVELOPER_MODE",
        "GAIA_ENGINEERING_PYTHON",
        "GAIA_HOST_KEYCHAIN_SECRET_FILE",
        "GAIA_GAIA_SIDECAR_TOKEN_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("GAIA_HOME", str(config.GAIA_CONFIG_DIR))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    config.GAIA_CONFIG_FILE.write_text(
        json.dumps(
            {
                "harness_mode": "full",
                "harness_parts": {
                    "helpers": False,
                    "web": False,
                    "image_reading": False,
                },
                "developer_mode": True,
                "feature_tier": "compact",
                "lemonade_mode": "external",
                "lemonade_base_url": URL,
                "lemonade_api_key_stored": True,
            }
        ),
        encoding="utf-8",
    )
    calls = []

    def secret(name):
        calls.append(name)
        return KEY

    monkeypatch.setattr(store, "peek_secret", secret)
    monkeypatch.setattr(
        native_launch.fetch,
        "native_flagship_flags",
        lambda _: {"--no-web", "--no-vision", "--max-helpers"},
    )
    return calls


@pytest.mark.parametrize("surface", ["cli", "session", "run", "stdio", "http", "exec"])
def test_every_launch_uses_saved_settings_and_a_private_key(
    surface, monkeypatch, tmp_path
):
    from gaiapy import entry

    from gaia.gaiacpp_client import oneshot, session

    binary = tmp_path / "gaiacpp"
    binary.touch()
    monkeypatch.setattr(harness_cli, "resolve_gaiacpp", lambda: binary)
    monkeypatch.setenv("GAIA_GAIA_SIDECAR_TOKEN", "sidecar-token")
    monkeypatch.setenv("GAIA_HOST_CUSTODY_SECRET", "daemon-only")
    launches = []

    class Captured(Exception):
        """Stop just before the OS would launch the process."""

    def capture(argv, *, env, **kwargs):
        launches.append((argv, env))
        raise Captured

    # Python's own platform.processor() can run uname on POSIX.
    # Intercept only the modules that spawn gaiacpp.
    launcher = SimpleNamespace(
        Popen=capture, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL
    )
    for module in (harness_cli, oneshot, session):
        monkeypatch.setattr(module, "subprocess", launcher)
    with pytest.raises(Captured):
        if surface == "cli":
            harness_cli.run_program([str(binary), "-p", "--", "--use-claude"])
        elif surface == "session":
            Session(binary=binary).start()
        elif surface == "run":
            run("--base-url", binary=binary)
        elif surface == "exec":
            monkeypatch.setattr(sys, "argv", ["gaia-agent"])
            monkeypatch.setattr(
                entry,
                "os",
                SimpleNamespace(
                    name="posix",
                    environ=os.environ,
                    execve=lambda path, cmd, env: capture(cmd, env=env),
                ),
            )
            entry.main()
        else:
            entry.main(["--serve"] if surface == "http" else ["--json-events"])

    ((argv, env),) = launches
    assert argv[argv.index("--feature-tier") + 1] == "compact"
    assert argv[argv.index("--max-helpers") + 1] == "0"
    assert "--no-web" in argv and "--no-vision" in argv
    assert KEY not in " ".join(argv)
    assert env["LEMONADE_BASE_URL"] == URL and env["LEMONADE_API_KEY"] == KEY
    assert env["GAIA_DATA_PYTHON"] == sys.executable
    assert env["GAIA_DEVELOPER_MODE"] == "1"
    assert "GAIA_HOST_CUSTODY_SECRET" not in env
    assert ("GAIA_GAIA_SIDECAR_TOKEN" in env) is (surface == "http")
    assert "LEMONADE_API_KEY" not in os.environ


@pytest.mark.parametrize(
    "args, extra",
    [
        (["--base-url", "http://127.0.0.1:5566"], {}),
        (["--base-url", URL + "/other"], {}),
        (["--base-url=http://localhost:1234"], {}),
        (["--provider", "fireworks"], {}),
        (["--use-claude"], {}),
        (["--api-key-env", "MY_TOKEN"], {}),
        ([], {"LEMONADE_BASE_URL": "http://localhost:13305"}),
        ([], {"GAIA_BASE_URL": "http://localhost:13305"}),
        ([], {"GAIA_CPP_BASE_URL": "http://localhost:13305"}),
        ([], {"GAIA_API_KEY": "explicit"}),
        ([], {"LEMONADE_API_KEY": "explicit"}),
        ([], {"LEMONADE_API_KEY": ""}),
        ([], {"GAIA_HOME": "another-profile"}),
        ([], {"GAIA_CONFIG_DIR": "another-profile"}),
        ([], {"GAIA_CONFIG_FILE": "another-profile.json"}),
        ([], {"HOME": "another-profile"}),
        ([], {"USERPROFILE": "another-profile"}),
    ],
)
def test_never_copy_a_saved_key_to_another_target_or_profile(args, extra, saved):
    argv, env = native_launch.prepare_launch(["gaiacpp", "--stdio", *args], extra)
    assert not saved
    assert KEY not in env.values()
    assert KEY not in " ".join(argv)
    assert all(env[key] == value for key, value in extra.items())


def test_sdk_home_override_keeps_helpers_without_importing_parent_permissions():
    argv, env = native_launch.prepare_launch(
        ["gaiacpp", "--stdio"], {"GAIA_HOME": "isolated"}
    )
    assert argv == ["gaiacpp", "--stdio"]
    assert "GAIA_DEVELOPER_MODE" not in env
    assert "GAIA_ENGINEERING_PYTHON" not in env
    assert env["GAIA_DATA_PYTHON"] == sys.executable


@pytest.mark.parametrize("name", ["GAIA_HOME", "GAIA_CONFIG_DIR", "GAIA_CONFIG_FILE"])
def test_parent_switching_profiles_after_import_gets_no_stale_key(
    name, monkeypatch, tmp_path, saved
):
    monkeypatch.setenv(name, str(tmp_path / "another-profile"))
    _, env = native_launch.prepare_launch(["gaiacpp", "--stdio"])
    assert not saved and "LEMONADE_API_KEY" not in env


def test_relative_profile_under_another_working_directory_gets_no_key(
    monkeypatch, saved
):
    monkeypatch.setenv("GAIA_HOME", "relative-home")
    _, env = native_launch.prepare_launch(["gaiacpp", "--stdio", "--cwd", "elsewhere"])
    assert not saved and "LEMONADE_API_KEY" not in env


def test_an_sdk_overlay_naming_the_saved_endpoint_can_use_its_key():
    _, env = native_launch.prepare_launch(
        ["gaiacpp", "--stdio"], {"LEMONADE_BASE_URL": URL}
    )
    assert env["LEMONADE_API_KEY"] == KEY


@pytest.mark.parametrize("source", ["flag", "env", "default", "relative"])
def test_native_config_target_is_checked_before_reading_a_key(source, saved, tmp_path):
    path = tmp_path / ("gaiacpp" if source == "default" else "project") / "config.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            {
                "baseUrl": "http://localhost:1234",
                "maxHelpers": 3,
                "featureTier": "full",
            }
        ),
        encoding="utf-8-sig",
    )
    args = ["gaiacpp", "-p"]
    extra = {}
    if source == "flag":
        args.extend(["--config", str(path)])
    elif source == "env":
        extra["GAIACPP_CONFIG"] = str(path)
    elif source == "relative":
        args.extend(["--cwd", str(path.parent), "--config", path.name])
    argv, env = native_launch.prepare_launch(args, extra)
    assert not saved and "LEMONADE_API_KEY" not in env
    assert "--max-helpers" not in argv and "--feature-tier" not in argv


def test_explicit_flags_win_and_prompts_cannot_change_the_target(monkeypatch):
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)
    args = [
        "gaiacpp",
        "-p",
        "--base-url",
        URL,
        "--feature-tier",
        "full",
        "--max-helpers",
        "3",
        "--no-web",
        "--vision-model",
        "reader",
        "--",
        "--use-claude",
    ]
    argv, env = native_launch.prepare_launch(args)
    assert argv == args
    assert env["LEMONADE_API_KEY"] == KEY


def test_per_session_env_overrides_saved_flags():
    argv, env = native_launch.prepare_launch(
        ["gaiacpp", "--stdio"], {"GAIA_FEATURE_TIER": "auto", "GAIA_MAX_HELPERS": "2"}
    )
    assert "--max-helpers" not in argv and "--feature-tier" not in argv
    assert env["GAIA_FEATURE_TIER"] == "auto" and env["GAIA_MAX_HELPERS"] == "2"


@pytest.mark.parametrize(
    "args",
    [["--api-key", KEY], ["--base-url", f"https://alice:{KEY}@lemonade.example"]],
)
def test_credentials_cannot_be_passed_in_argv(args, saved):
    with pytest.raises(ValueError, match="--api-key-env") as exc:
        native_launch.prepare_launch(["gaiacpp", "--stdio", *args])
    assert KEY not in str(exc.value)
    assert not saved


def test_sdk_keeps_skill_and_dynamic_tool_settings(monkeypatch):
    from gaia.gaiacpp_client._binary import native_command

    switches = {
        "GAIA_SKILL_SUGGEST": "1",
        "GAIA_SKILL_AUTOLOAD": "1",
        "GAIA_SKILL_AUTOLOAD_TAU": "0.8",
        "GAIA_SKILL_AUTOLOAD_MARGIN": "0.25",
        "GAIA_DYNAMIC_TOOLS": "0",
    }
    for name, value in switches.items():
        monkeypatch.setenv(name, value)
    _, inherited = native_command(["gaiacpp", "--stdio"], None)
    assert all(inherited[key] == value for key, value in switches.items())
    monkeypatch.setenv("GAIA_CHILD_ENV_DENY", ",".join(switches))
    _, explicit = native_command(["gaiacpp", "--stdio"], switches)
    assert all(explicit[key] == value for key, value in switches.items())
