# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check credentials and settings at the executable boundary for each Python launcher."""

import json
import os
import subprocess
import sys
from pathlib import Path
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
        "GAIACPP_ISOLATED",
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
    assert argv[argv.index("--feature-tier") + 1] == "compact"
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


@pytest.mark.parametrize("switch", ["1", " true ", "YES", "On"])
def test_isolated_launch_uses_the_app_settings_before_selecting_saved_defaults(
    switch, monkeypatch, tmp_path, saved
):
    personal = tmp_path / "gaiacpp" / "config.json"
    personal.parent.mkdir()
    personal.write_text("{}", encoding="utf-8")
    app = config.GAIA_CONFIG_DIR / "gaiacpp.json"
    app.write_text(
        json.dumps(
            {"baseUrl": "http://localhost:1234", "maxHelpers": 3, "featureTier": "full"}
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GAIACPP_ISOLATED", switch)
    argv, env = native_launch.prepare_launch(["gaiacpp", "-p", "hello"])
    assert "LEMONADE_API_KEY" not in env and not saved
    assert "--max-helpers" not in argv and "--feature-tier" not in argv


@pytest.mark.parametrize("switch", ["0", "false", "NO", " Off "])
def test_nonisolated_launch_still_uses_the_personal_config(switch, tmp_path):
    personal = tmp_path / "gaiacpp" / "config.json"
    personal.parent.mkdir()
    personal.write_text('{"maxHelpers":4}', encoding="utf-8")
    env = {**os.environ, "GAIACPP_ISOLATED": switch}
    assert native_launch._native_settings({}, env) == {"maxHelpers": 4}


def test_isolated_launch_does_not_consult_the_personal_config(tmp_path, saved):
    personal = tmp_path / "gaiacpp" / "config.json"
    personal.parent.mkdir()
    personal.write_text('{"baseUrl":"http://localhost:1234"}', encoding="utf-8")
    _, env = native_launch.prepare_launch(
        ["gaiacpp", "--stdio"], {"GAIACPP_ISOLATED": "1"}
    )
    assert env["LEMONADE_API_KEY"] == KEY and saved


def test_isolated_config_priority_uses_child_paths(tmp_path):
    env = {
        "GAIACPP_ISOLATED": "1",
        "GAIA_HOME": "  $APP_DIR  ",
        "APP_DIR": "app",
        "GAIA_CONFIG_DIR": "elsewhere",
    }
    options = {"--cwd": str(tmp_path)}
    for name, n in [("app/gaiacpp.json", 1), ("env.json", 2), ("explicit.json", 3)]:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"maxHelpers": n}), encoding="utf-8")
    assert native_launch._native_settings(options, env) == {"maxHelpers": 1}
    env["GAIACPP_CONFIG"] = "env.json"
    assert native_launch._native_settings(options, env) == {"maxHelpers": 2}
    options["--config"] = "explicit.json"
    assert native_launch._native_settings(options, env) == {"maxHelpers": 3}


@pytest.mark.parametrize(
    "switch, home", [("1", ""), ("true", "  "), ("on", "$EMPTY"), ("maybe", "app")]
)
def test_invalid_isolation_has_no_safe_key_target(switch, home):
    env = {"GAIACPP_ISOLATED": switch, "GAIA_HOME": home, "EMPTY": ""}
    assert native_launch._native_settings({}, env) is None


def test_isolation_uses_the_same_whitespace_as_gaiacpp(tmp_path):
    env = {"GAIA_HOME": " \tapp\u00a0\n", "GAIACPP_ISOLATED": "1\u00a0"}
    assert native_launch._child_path("GAIA_HOME", env) == Path("app\u00a0")
    explicit = tmp_path / "settings.json"
    explicit.write_text("{}", encoding="utf-8")
    assert native_launch._native_settings({"--config": str(explicit)}, env) is None


def test_launch_expands_the_same_home_as_gaiacpp():
    fixture = Path(__file__).parents[1] / "fixtures" / "gaia_home_expand_cases.json"
    cases = json.loads(fixture.read_text(encoding="utf-8"))
    platform = "windows" if sys.platform == "win32" else "posix"
    key = "USERPROFILE" if sys.platform == "win32" else "HOME"
    env = {**cases["env"], key: cases[f"{platform}_home"]}
    for item in cases["cases"]:
        env["GAIA_HOME"] = item["raw"]
        expected = Path(item[platform]) if item[platform] else None
        assert native_launch._child_path("GAIA_HOME", env) == expected, item["name"]


_CONFIG_FILE_CASES = json.loads(
    (
        Path(__file__).parents[1] / "fixtures" / "gaiacpp_config_file_cases.json"
    ).read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", _CONFIG_FILE_CASES["cases"], ids=lambda c: c["name"])
def test_the_settings_file_is_the_one_gaiacpp_reads(case, tmp_path):
    for name in case["files"]:
        path = tmp_path / _CONFIG_FILE_CASES["files"][name]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"picked": name}), encoding="utf-8")
    env = {
        **dict.fromkeys(("USERPROFILE", "HOME"), str(tmp_path / "user")),
        **dict.fromkeys(
            ("APPDATA", "XDG_CONFIG_HOME"), str(tmp_path / "user" / "settings")
        ),
        **{k: v.replace("{root}", str(tmp_path)) for k, v in case["env"].items()},
    }
    settings = native_launch._native_settings({}, env)
    reads = "refused" if settings is None else settings.get("picked", "none")
    assert reads == case["reads"]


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


def test_authenticated_sidecar_ignores_terminal_endpoint_and_tier(tmp_path):
    path = tmp_path / "native.json"
    path.write_text(
        json.dumps({"baseUrl": "http://localhost:1234", "featureTier": "full"}),
        encoding="utf-8",
    )
    argv, env = native_launch.prepare_launch(
        ["gaiacpp", "--host", "127.0.0.1", "--port", "0", "--config", str(path)],
        {"GAIA_GAIA_SIDECAR_TOKEN": "fixture-token"},
    )
    assert argv[argv.index("--feature-tier") + 1] == "compact"
    assert env["LEMONADE_API_KEY"] == KEY
    assert env["LEMONADE_BASE_URL"] == URL


@pytest.mark.parametrize(
    "saved_mode,overrides,want_tier",
    [
        (False, {}, False),
        (True, {}, True),
        (False, {"GAIA_DEVELOPER_MODE": "1"}, True),
        (True, {"GAIA_DEVELOPER_MODE": "0"}, False),
        (True, {"GAIA_FEATURE_TIER": "auto"}, False),
    ],
)
def test_isolated_feature_tier_respects_the_childs_developer_mode(
    tmp_path, saved_mode, overrides, want_tier
):
    path = tmp_path / "child.json"
    path.write_text(
        json.dumps({"feature_tier": "full", "developer_mode": saved_mode}),
        encoding="utf-8",
    )
    extra = {"GAIA_CONFIG_FILE": str(path), **overrides}
    argv, _ = native_launch.prepare_launch(["gaiacpp", "--stdio"], extra)
    assert ("--feature-tier" in argv) == want_tier
    if want_tier:
        assert argv[argv.index("--feature-tier") + 1] == "full"
    options = ["gaiacpp", "--stdio", "--feature-tier", "compact"]
    assert native_launch.prepare_launch(options, extra)[0] == options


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
