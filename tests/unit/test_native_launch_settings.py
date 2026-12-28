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
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GAIA_HARNESS_RAM_GB", "64")
    monkeypatch.setenv("GAIA_HOME", str(config.GAIA_CONFIG_DIR))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    config.GAIA_CONFIG_FILE.write_text(
        json.dumps(
            {
                "harness_mode": "full",
                "harness_parts": {
                    "memory": False,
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
        lambda _: {
            "--no-web",
            "--no-vision",
            "--max-helpers",
            "--no-memory",
            "--no-skills",
        },
    )
    return calls


@pytest.mark.parametrize(
    "surface", ["cli", "session", "run", "draft", "stdio", "http", "exec", "api"]
)
def test_every_launch_uses_saved_settings_and_a_private_key(
    surface, monkeypatch, tmp_path
):
    from gaia.gaiacpp_client import oneshot, session

    if surface in ("exec", "stdio", "http"):
        entry = pytest.importorskip("gaiapy.entry")

    binary = tmp_path / "gaiacpp-bin"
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
        elif surface == "draft":
            from gaia import attempts

            monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "outer-index"))
            monkeypatch.setattr(attempts.gaiacpp_client, "find_gaiacpp", lambda: binary)
            monkeypatch.setattr(attempts, "_run", capture)
            attempts._run_attempt("Read the table", tmp_path, [], piped=b"row")
        elif surface == "session":
            Session(binary=binary).start()
        elif surface == "run":
            run("--base-url", binary=binary)
        elif surface == "api":
            from gaia.api.native_agent import NativeApiAgent

            monkeypatch.setenv("GAIA_API_KEY", "listener-only")
            monkeypatch.setattr(session, "find_gaiacpp", lambda _: binary)
            NativeApiAgent(output_handler=None).start()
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
    if surface == "draft":
        assert "GIT_INDEX_FILE" not in env
        assert "--prompt-file" in argv
    assert "--feature-tier" not in argv
    assert argv[argv.index("--max-helpers") + 1] == "0"
    assert "--no-web" in argv and "--no-vision" in argv
    assert KEY not in " ".join(argv)
    assert env["LEMONADE_BASE_URL"] == URL and env["LEMONADE_API_KEY"] == KEY
    if surface == "api":
        assert "--api-request" in argv
        assert env["GAIA_API_KEY"] == ""
        assert "listener-only" not in env.values()
        assert "listener-only" not in " ".join(argv)
        assert os.environ["GAIA_API_KEY"] == "listener-only"
    assert env["GAIA_DATA_PYTHON"] == sys.executable
    assert env["GAIA_DEVELOPER_MODE"] == "1"
    assert "GAIA_HOST_CUSTODY_SECRET" not in env
    assert ("GAIA_GAIA_SIDECAR_TOKEN" in env) is (surface == "http")
    assert "LEMONADE_API_KEY" not in os.environ


@pytest.mark.parametrize("name", ["GAIA_BASE_URL", "GAIA_CPP_BASE_URL"])
def test_external_launch_checks_the_named_server(monkeypatch, saved, name):
    monkeypatch.setenv(name, "https://other.example/v1")
    assert native_launch.external_key_env() == {}
    assert not saved


def test_api_listener_does_not_authorize_an_unrelated_model_server(monkeypatch, saved):
    from gaia.api.native_agent import NativeApiAgent

    monkeypatch.setenv("GAIA_API_KEY", "listener-only")
    monkeypatch.setenv("GAIA_BASE_URL", "http://127.0.0.1:5432/v1")
    agent = NativeApiAgent(output_handler=None)
    _, env = native_launch.prepare_launch(
        ["gaiacpp", "--stdio", "--api-request"], agent._env
    )
    assert not saved
    assert env["GAIA_API_KEY"] == ""
    assert "LEMONADE_API_KEY" not in env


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


def test_sdk_home_override_keeps_helpers_without_importing_parent_permissions(
    monkeypatch,
):
    monkeypatch.setenv("GAIA_HARNESS_RAM_GB", "8")
    argv, env = native_launch.prepare_launch(
        ["gaiacpp", "--stdio"], {"GAIA_HOME": "isolated"}
    )
    assert argv == ["gaiacpp", "--stdio"]
    assert "GAIA_DEVELOPER_MODE" not in env
    assert "GAIA_ENGINEERING_PYTHON" not in env
    assert env["GAIA_DATA_PYTHON"] == sys.executable


def test_profile_loaded_from_an_explicit_file_outside_the_config_dir(
    monkeypatch, tmp_path
):
    path = tmp_path / "settings.json"
    path.write_bytes(config.GAIA_CONFIG_FILE.read_bytes())
    monkeypatch.setattr(config, "GAIA_CONFIG_FILE", path)
    monkeypatch.setenv("GAIA_CONFIG_FILE", str(path))
    argv, env = native_launch.prepare_launch(["gaiacpp", "--stdio"])
    assert "--no-memory" in argv
    assert env["LEMONADE_API_KEY"] == KEY
    assert env["GAIA_DEVELOPER_MODE"] == "1"


@pytest.mark.parametrize("name", ["GAIA_HOME", "GAIA_CONFIG_DIR", "GAIA_CONFIG_FILE"])
def test_parent_switching_profiles_after_import_gets_no_stale_settings_or_key(
    name, monkeypatch, tmp_path, saved
):
    monkeypatch.setenv(name, str(tmp_path / "another-profile"))
    argv, env = native_launch.prepare_launch(["gaiacpp", "--stdio"])
    assert not saved and "LEMONADE_API_KEY" not in env
    assert argv == ["gaiacpp", "--stdio"]
    assert "GAIA_DEVELOPER_MODE" not in env and "GAIA_ENGINEERING_PYTHON" not in env


@pytest.mark.parametrize("location", ["home", "directory", "file", "cwd", "variable"])
def test_an_isolated_child_keeps_its_own_feature_restrictions(
    location, monkeypatch, tmp_path, saved
):
    child = tmp_path / "child"
    child.mkdir()
    path = child / "config.json"
    path.write_text(
        json.dumps(
            {
                "harness_mode": "full",
                "harness_parts": {"memory": False, "skills": False},
                "lemonade_mode": "external",
                "lemonade_base_url": URL,
                "lemonade_api_key_stored": True,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GAIA_API_KEY", "parent-token")
    monkeypatch.setenv("LEMONADE_API_KEY", "parent-token")
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    monkeypatch.setenv("GAIA_AUTO_APPROVE_TOOLS", "1")
    overrides = {
        "home": {"GAIA_HOME": str(child)},
        "directory": {"GAIA_CONFIG_DIR": str(child)},
        "file": {"GAIA_CONFIG_FILE": str(path)},
        "cwd": {"GAIA_CONFIG_FILE": "config.json"},
        "variable": {"GAIA_HOME": "$PROFILE_DIR", "PROFILE_DIR": str(child)},
    }[location]
    args = ["gaiacpp", "--stdio", "--cwd", str(child)]
    argv, env = native_launch.prepare_launch(args, overrides)
    assert argv == [*args, "--no-memory", "--no-skills"]
    assert not saved and "parent-token" not in env.values()
    assert "GAIA_AUTO_APPROVE_TOOLS" not in env
    assert "GAIA_DEVELOPER_MODE" not in env and "GAIA_ENGINEERING_PYTHON" not in env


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


@pytest.mark.parametrize("mode", ["default", "explicit", "broken"])
def test_unavailable_native_settings_never_lift_saved_restrictions(
    mode, tmp_path, saved
):
    path = tmp_path / "missing.json"
    args = ["gaiacpp", "--stdio"]
    extra = {}
    if mode == "explicit":
        args += ["--config", str(path)]
    else:
        extra["GAIACPP_CONFIG"] = str(path)
    if mode == "broken":
        path.write_text("{", encoding="utf-8")
    argv, env = native_launch.prepare_launch(args, extra)
    assert "--no-memory" in argv and "--no-web" in argv
    if mode == "default":
        assert env["LEMONADE_API_KEY"] == KEY
    else:
        assert not saved and "LEMONADE_API_KEY" not in env


def test_authenticated_sidecar_ignores_terminal_endpoint_and_retired_tier(tmp_path):
    path = tmp_path / "native.json"
    path.write_text(
        json.dumps({"baseUrl": "http://localhost:1234", "featureTier": "full"}),
        encoding="utf-8",
    )
    argv, env = native_launch.prepare_launch(
        ["gaiacpp", "--host", "127.0.0.1", "--port", "0", "--config", str(path)],
        {"GAIA_GAIA_SIDECAR_TOKEN": "fixture-token"},
    )
    assert "--feature-tier" not in argv
    assert env["LEMONADE_API_KEY"] == KEY
    assert env["LEMONADE_BASE_URL"] == URL


@pytest.mark.parametrize("developer", [True, False])
def test_isolated_profile_ignores_a_saved_legacy_tier(tmp_path, developer):
    path = tmp_path / "child.json"
    path.write_text(
        json.dumps({"feature_tier": "full", "developer_mode": developer}),
        encoding="utf-8",
    )
    args = ["gaiacpp", "--stdio"]
    extra = {"GAIA_CONFIG_FILE": str(path)}
    assert native_launch.prepare_launch(args, extra)[0] == args
    for request, settings in [
        (args + ["--feature-tier", "compact"], extra),
        (args, {**extra, "GAIA_FEATURE_TIER": "auto"}),
    ]:
        with pytest.raises(ValueError, match="removed"):
            native_launch.prepare_launch(request, settings)


@pytest.mark.parametrize(
    "saved_model, flags, limited",
    [
        ("small-local", ["--use-claude"], False),
        ("small-local", ["--use-claude", "--claude-model", "claude-sonnet-5"], False),
        ("small-local", ["--provider", "fireworks"], False),
        ("small-local", ["--model", "fireworks.x"], False),
        ("small-local", ["-m", "Qwen4-35B-A3B-GGUF"], False),
        ("small-local", ["--", "--use-claude"], True),
        ("fireworks.x", ["-m", "small-local"], True),
        ("fireworks.x", ["--model", "small-local"], True),
        ("fireworks.x", ["--model", "fireworks.x", "-m", "small-local"], True),
        ("small-local", ["-m", "small-local", "--model", "fireworks.x"], False),
    ],
)
def test_automatic_uses_the_model_that_will_run(
    monkeypatch, saved_model, flags, limited
):
    config.GAIA_CONFIG_FILE.write_text(
        json.dumps({"last_model": saved_model, "run_mode": "local"}), encoding="utf-8"
    )
    monkeypatch.setenv("GAIA_HARNESS_RAM_GB", "16")
    argv, _ = native_launch.prepare_launch(["gaiacpp", "-p", *flags])
    assert ("--no-memory" in argv) is limited
    assert ("--no-skills" in argv) is limited
    assert ("--no-vision" in argv) is limited
    if "--" in flags:
        assert argv[-2:] == flags


def test_an_explicit_cloud_request_still_respects_restrictions():
    argv, _ = native_launch.prepare_launch(["gaiacpp", "-p", "--use-claude"])
    assert "--no-memory" in argv and "--no-web" in argv


@pytest.mark.parametrize(
    "flag, kept, omitted",
    [
        ("--image-model", "--no-audio-tools", "--no-pictures"),
        ("--transcribe-model", "--no-pictures", "--no-audio-tools"),
    ],
)
def test_explicit_media_models_are_independent(flag, kept, omitted, monkeypatch):
    config.GAIA_CONFIG_FILE.write_text(
        json.dumps({"harness_mode": "light"}), encoding="utf-8"
    )
    monkeypatch.setattr(
        native_launch.fetch,
        "native_flagship_flags",
        lambda _: {"--no-pictures", "--no-audio-tools", "--no-email", "--all-features"},
    )
    argv, _ = native_launch.prepare_launch(["gaiacpp", "-p", flag, "local"])
    assert kept in argv and omitted not in argv
    assert "--no-email" in argv and "--all-features" in argv


@pytest.mark.parametrize("flag", ["--image-model", "--transcribe-model"])
def test_combined_media_flag_preserves_explicit_model(monkeypatch, flag, caplog):
    config.GAIA_CONFIG_FILE.write_text(
        json.dumps({"harness_mode": "light"}), encoding="utf-8"
    )
    monkeypatch.setattr(
        native_launch.fetch,
        "native_flagship_flags",
        lambda _: {"--no-media", "--no-image-generation"},
    )
    argv, _ = native_launch.prepare_launch(["gaiacpp", "-p", flag, "local"])
    assert "--no-media" not in argv
    if flag == "--transcribe-model":
        assert "--no-image-generation" in argv
    else:
        assert "--no-image-generation" not in argv
        assert "media" in caplog.text


def test_explicit_flags_win_and_prompts_cannot_change_the_target(monkeypatch):
    monkeypatch.setenv("LEMONADE_BASE_URL", URL)
    args = [
        "gaiacpp",
        "-p",
        "--base-url",
        URL,
        "--all-features",
        "--max-helpers",
        "3",
        "--no-web",
        "--no-memory",
        "--vision-model",
        "reader",
        "--",
        "--use-claude",
    ]
    argv, env = native_launch.prepare_launch(args)
    assert argv == args
    assert env["LEMONADE_API_KEY"] == KEY


def test_explicit_document_or_media_choice_overrides_saved_off_switch(monkeypatch):
    config.GAIA_CONFIG_FILE.write_text(
        json.dumps(
            {
                "harness_mode": "full",
                "harness_parts": {
                    "memory": False,
                    "helpers": False,
                    "web": False,
                    "image_reading": False,
                    "document_search": False,
                    # Older engines can only disable pictures and audio together.
                    "pictures": False,
                    "media": False,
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
    monkeypatch.setattr(
        native_launch.fetch,
        "native_flagship_flags",
        lambda _: {
            "--no-web",
            "--no-vision",
            "--max-helpers",
            "--no-memory",
            "--no-skills",
            "--no-documents",
            "--no-media",
        },
    )

    base_argv, _ = native_launch.prepare_launch(["gaiacpp", "--stdio"])
    assert "--no-documents" in base_argv
    assert "--no-media" in base_argv

    for option in ("--index", "--watch", "--library-document", "--embedding-model"):
        argv, _ = native_launch.prepare_launch(["gaiacpp", "--stdio", option, "x"])
        assert "--no-documents" not in argv
        assert "--no-media" in argv

    for option in ("--image-model", "--transcribe-model"):
        argv, _ = native_launch.prepare_launch(["gaiacpp", "--stdio", option, "x"])
        assert "--no-media" not in argv
        assert "--no-documents" in argv


@pytest.mark.parametrize(
    "option",
    ["--append-system-prompt", "--model", "-m", "--history-file", "--library-document"],
)
@pytest.mark.parametrize(
    "literal", ["--no-memory", "--base-url", "--api-key", "--use-claude", "--"]
)
def test_option_operands_never_override_real_flags_or_credentials(option, literal):
    args = ["gaiacpp", "-p", option, literal]
    argv, env = native_launch.prepare_launch([*args, "--", "--api-key"])
    assert argv[: len(args)] == args
    assert argv[-2:] == ["--", "--api-key"]
    assert argv[len(args) : -2].count("--no-memory") == 1
    assert env["LEMONADE_API_KEY"] == KEY


def test_endpoint_looking_operand_cannot_send_a_key_to_a_different_server(saved):
    argv, env = native_launch.prepare_launch(
        [
            "gaiacpp",
            "--stdio",
            "--base-url",
            "http://127.0.0.1:6543",
            "--append-system-prompt",
            "--base-url=" + URL,
        ]
    )
    assert "--no-memory" in argv
    assert not saved and "LEMONADE_API_KEY" not in env


def test_per_session_env_overrides_saved_flags():
    argv, env = native_launch.prepare_launch(
        ["gaiacpp", "--stdio"], {"GAIA_MAX_HELPERS": "2"}
    )
    assert "--max-helpers" not in argv and "--feature-tier" not in argv
    assert env["GAIA_MAX_HELPERS"] == "2"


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
