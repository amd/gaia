# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Contract tests for gaia.llm.lemonade_launcher (issue #316).

Modern Lemonade Server (10.7/10.8) removed the ``lemonade-server`` CLI:
Windows ships ``LemonadeServer.exe`` (server) + ``lemonade.exe`` (client),
the modern server takes no context size at launch (no ``--ctx-size`` flag and
no environment variable — GAIA sends it per ``/load``), and Linux ships ``/usr/bin/lemonade`` +
``/usr/bin/lemond`` started via the ``lemond`` systemd unit. Legacy
Lemonade still uses ``lemonade-server ... serve --ctx-size N``.

This module does not exist yet — every test here is expected to fail at
collection (ImportError) or on the first call into the not-yet-implemented
primitives, until the fix lands.
"""

import os
from pathlib import Path

import pytest

from gaia.llm.lemonade_launcher import (
    build_start_command,
    get_installed_version,
    resolve_lemonade,
)


@pytest.fixture(autouse=True)
def _no_embedded_lemonade(monkeypatch, tmp_path):
    """These tests resolve a system install; GAIA's own server would win."""
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))


@pytest.fixture
def no_chosen_server(monkeypatch):
    """The unit suite plants a dead LEMONADE_BASE_URL; these model a PC with none."""
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)


# Real captured modern-client output (from `lemonade --version` on Windows
# 10.7.0) — must parse to exactly "10.7.0" via re.search(r"(\d+\.\d+\.\d+)").
MODERN_VERSION_OUTPUT = "lemonade version 10.7.0"


def only_these_paths_exist(mocker, *present):
    """Make Path.exists() report True for exactly *present* and nothing else.

    Lets the Windows / Linux / macOS answers all be proven on any runner: the
    host's real filesystem never leaks into the probe, so a macOS test passes
    on a Linux CI box and vice versa.
    """
    wanted = {str(Path(p).expanduser()) for p in present}
    mocker.patch(
        "pathlib.Path.exists",
        autospec=True,
        side_effect=lambda self: str(self.expanduser()) in wanted,
    )


def clear_env_keeping_home(mocker):
    """Empty the environment except the home dir, which ``~`` needs on Windows."""
    home = {k: os.environ[k] for k in ("HOME", "USERPROFILE") if k in os.environ}
    mocker.patch.dict(os.environ, home, clear=True)


# ---------------------------------------------------------------------------
# resolve_lemonade() precedence (AC3)
# ---------------------------------------------------------------------------


def test_lemonade_server_path_env_var_used_verbatim_and_which_not_called(mocker):
    """LEMONADE_SERVER_PATH set -> used verbatim; shutil.which never called."""
    mock_which = mocker.patch("shutil.which")
    mocker.patch.dict(
        os.environ, {"LEMONADE_SERVER_PATH": "/custom/path/to/lemonade-server"}
    )

    tooling = resolve_lemonade()

    assert tooling.found is True
    assert tooling.client_path == "/custom/path/to/lemonade-server"
    mock_which.assert_not_called()


def test_modern_canonical_path_wins_over_legacy_on_path(mocker):
    """Modern binary at its canonical path wins even when a legacy
    lemonade-server binary is ALSO discoverable via shutil.which.

    This guards against a stale legacy binary sitting earlier on PATH than
    the modern install — modern must win regardless of PATH order.
    """
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Linux")
    # Legacy IS on PATH...
    mocker.patch("shutil.which", return_value="/usr/local/bin/lemonade-server")
    # ...but the modern canonical path also exists.
    mocker.patch("pathlib.Path.exists", return_value=True)

    tooling = resolve_lemonade()

    assert tooling.found is True
    assert tooling.kind == "modern"


def test_a_pre_10_7_cli_alone_is_not_a_supported_install(mocker):
    """A leftover lemonade-server CLI is not a Lemonade GAIA can run."""
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Linux")
    mocker.patch("pathlib.Path.exists", return_value=False)
    mocker.patch("shutil.which", return_value="/usr/bin/lemonade-server")

    tooling = resolve_lemonade()

    assert tooling.found is False


def test_nothing_found_returns_not_found(mocker):
    """No env var, no modern canonical path, no legacy on PATH -> not found."""
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Linux")
    mocker.patch("pathlib.Path.exists", return_value=False)
    mocker.patch("shutil.which", return_value=None)

    tooling = resolve_lemonade()

    assert tooling.found is False


# ---------------------------------------------------------------------------
# get_installed_version() (AC1 — indirectly, via the primitive)
# ---------------------------------------------------------------------------


def test_get_installed_version_parses_modern_client_output(mocker):
    """Modern client's `--version` output parses to exactly '10.7.0'."""
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Windows")
    mocker.patch("pathlib.Path.exists", return_value=True)

    tooling = resolve_lemonade()
    assert tooling.kind == "modern"

    mock_run = mocker.patch("subprocess.run")
    mock_run.return_value.returncode = 0
    mock_run.return_value.stdout = MODERN_VERSION_OUTPUT
    mock_run.return_value.stderr = ""

    version = get_installed_version(tooling)

    assert version == "10.7.0"


# ---------------------------------------------------------------------------
# build_start_command() (AC4)
# ---------------------------------------------------------------------------


def test_build_start_command_modern_windows(mocker):
    """Modern Windows: argv=[<LemonadeServer.exe path>, '--silent'] and no
    env — modern Lemonade reads no context-size variable (#3320)."""
    from gaia.llm.lemonade_launcher import LemonadeTooling

    mocker.patch("platform.system", return_value="Windows")
    tooling = LemonadeTooling(
        found=True,
        kind="modern",
        client_path=r"C:\Users\test\AppData\Local\lemonade_server\bin\lemonade.exe",
        server_launcher=(
            r"C:\Users\test\AppData\Local\lemonade_server\bin\LemonadeServer.exe"
        ),
    )

    spec = build_start_command(tooling)

    assert spec.argv == [
        r"C:\Users\test\AppData\Local\lemonade_server\bin\LemonadeServer.exe",
        "--silent",
    ]
    assert spec.env == {}


def test_build_start_command_modern_linux_uses_systemctl(mocker):
    """Modern Linux best-effort path: systemctl --user start lemond, no env.

    Pins the host platform: the systemd form is Linux-only, and this assertion
    silently depended on the runner not being macOS before the Darwin branch
    existed."""
    from gaia.llm.lemonade_launcher import LemonadeTooling

    mocker.patch("platform.system", return_value="Linux")
    tooling = LemonadeTooling(
        found=True,
        kind="modern",
        client_path="/usr/bin/lemonade",
        server_launcher="/usr/bin/lemond",
    )

    spec = build_start_command(tooling)

    assert spec.argv == ["systemctl", "--user", "start", "lemond"]
    assert spec.env == {}


def test_env_override_modern_non_exe_launched_verbatim(mocker):
    """A modern-classified LEMONADE_SERVER_PATH override that is not a
    Windows .exe (e.g. an explicit Linux daemon path) is launched verbatim —
    never silently rerouted to systemctl."""
    mocker.patch.dict(os.environ, {"LEMONADE_SERVER_PATH": "/opt/lemonade/lemond"})
    mocker.patch("platform.system", return_value="Linux")

    tooling = resolve_lemonade()
    assert tooling.source == "env"
    assert tooling.kind == "modern"

    spec = build_start_command(tooling)

    assert spec.argv == ["/opt/lemonade/lemond"]
    assert spec.env == {}


@pytest.mark.parametrize(
    "system, tooling_kwargs",
    [
        (
            "Windows",
            {"kind": "modern", "server_launcher": r"C:\lemonade\LemonadeServer.exe"},
        ),
        ("Windows", {"kind": "legacy", "server_launcher": r"C:\lemonade-server.exe"}),
        ("Linux", {"kind": "legacy", "server_launcher": "lemonade-server"}),
    ],
)
def test_no_process_gaia_spawns_disables_vulkan_coopmat_globally(
    mocker, system, tooling_kwargs
):
    """The flag halved every chat model's prompt speed on Strix Halo (#1831)."""
    from gaia.llm.lemonade_launcher import LemonadeTooling

    mocker.patch("platform.system", return_value=system)
    spec = build_start_command(LemonadeTooling(found=True, **tooling_kwargs))

    assert "GGML_VK_DISABLE_COOPMAT" not in spec.env


def test_probe_resolved_modern_linux_still_uses_systemctl(mocker):
    """Guard: a probe-resolved modern Linux tooling (no env override) keeps
    the best-effort systemctl start — the override fast-path must not leak."""
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Linux")
    mocker.patch("pathlib.Path.exists", return_value=True)

    tooling = resolve_lemonade()
    assert tooling.source == "probe"
    assert tooling.kind == "modern"

    spec = build_start_command(tooling)

    assert spec.argv == ["systemctl", "--user", "start", "lemond"]


# ---------------------------------------------------------------------------
# Env-merge semantics the caller is expected to apply (AC4)
# ---------------------------------------------------------------------------


def test_caller_env_merge_pattern_preserves_existing_path(mocker):
    """The caller applies {**os.environ, **spec.env} — verify this merge
    pattern is additive and does not clobber an existing PATH value."""
    from gaia.llm.lemonade_launcher import StartSpec

    mocker.patch.dict(
        os.environ, {"PATH": "/usr/bin:/bin", "SOME_OTHER_VAR": "keep-me"}
    )
    spec = StartSpec(argv=["irrelevant"], env={"LEMONADE_API_KEY": "k"})

    merged = {**os.environ, **spec.env}

    assert merged["PATH"] == "/usr/bin:/bin"
    assert merged["SOME_OTHER_VAR"] == "keep-me"
    assert merged["LEMONADE_API_KEY"] == "k"


# ---------------------------------------------------------------------------
# resolve_lemonade() on macOS — the resolver reported "not installed" about a
# Lemonade that was answering requests on the port GAIA itself probes, because
# there was no Darwin branch at all (issue #1867).
#
# Every test here injects BOTH platform.system() and Path.exists(), so the
# macOS answer is provable on a Linux/Windows runner and vice versa.
# ---------------------------------------------------------------------------

MACOS_DAEMON = "/usr/local/bin/lemond"
MACOS_CLIENT = "/usr/local/bin/lemonade"


def test_darwin_canonical_daemon_resolves_as_modern(mocker):
    """The regression: macOS with lemond + lemonade installed must resolve as
    a found, modern install — not fall through to the legacy probe."""
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Darwin")
    mocker.patch("shutil.which", return_value=None)
    only_these_paths_exist(mocker, MACOS_DAEMON, MACOS_CLIENT)

    tooling = resolve_lemonade()

    assert tooling.found is True
    assert tooling.kind == "modern"
    assert tooling.server_launcher == MACOS_DAEMON
    assert tooling.client_path == MACOS_CLIENT
    assert tooling.source == "probe"


def test_darwin_resolves_even_when_only_the_daemon_is_present(mocker):
    """The daemon is what gets started; the client only serves the version
    query. A missing client must not make the install invisible."""
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Darwin")
    mocker.patch("shutil.which", return_value=None)
    only_these_paths_exist(mocker, MACOS_DAEMON)

    tooling = resolve_lemonade()

    assert tooling.found is True
    assert tooling.kind == "modern"
    assert tooling.server_launcher == MACOS_DAEMON
    assert tooling.client_path is None


def test_darwin_homebrew_prefix_is_probed(mocker):
    """Apple-Silicon Homebrew installs land under /opt/homebrew/bin."""
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Darwin")
    mocker.patch("shutil.which", return_value=None)
    only_these_paths_exist(mocker, "/opt/homebrew/bin/lemond")

    tooling = resolve_lemonade()

    assert tooling.found is True
    assert tooling.server_launcher == "/opt/homebrew/bin/lemond"


def test_darwin_daemon_found_on_path_outside_standard_prefixes(mocker):
    """A non-standard install prefix still counts when lemond is on PATH."""
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Darwin")
    only_these_paths_exist(mocker)  # nothing at any canonical path
    mocker.patch(
        "shutil.which",
        side_effect=lambda name: {
            "lemond": "/opt/custom/lemond",
            "lemonade": "/opt/custom/lemonade",
        }.get(name),
    )

    tooling = resolve_lemonade()

    assert tooling.found is True
    assert tooling.kind == "modern"
    assert tooling.server_launcher == "/opt/custom/lemond"
    assert tooling.client_path == "/opt/custom/lemonade"


def test_darwin_modern_wins_over_a_stale_legacy_binary_on_path(mocker):
    """Same precedence rule as Linux/Windows: modern beats a legacy CLI that
    happens to be on PATH."""
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Darwin")
    mocker.patch("shutil.which", return_value="/usr/local/bin/lemonade-server")
    only_these_paths_exist(mocker, MACOS_DAEMON, MACOS_CLIENT)

    tooling = resolve_lemonade()

    assert tooling.kind == "modern"
    assert tooling.server_launcher == MACOS_DAEMON


def test_darwin_with_nothing_installed_is_still_not_found(mocker):
    """The Darwin branch must not manufacture a phantom install."""
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Darwin")
    only_these_paths_exist(mocker)
    mocker.patch("shutil.which", return_value=None)

    tooling = resolve_lemonade()

    assert tooling.found is False
    assert tooling.kind == "none"


def test_darwin_env_override_still_wins_and_is_used_verbatim(mocker):
    """A user who names a binary means THAT binary — the new Darwin probe
    must not preempt LEMONADE_SERVER_PATH."""
    mocker.patch("platform.system", return_value="Darwin")
    mocker.patch.dict(os.environ, {"LEMONADE_SERVER_PATH": "/opt/mine/lemond"})
    mock_which = mocker.patch("shutil.which")
    only_these_paths_exist(mocker, MACOS_DAEMON, MACOS_CLIENT)

    tooling = resolve_lemonade()

    assert tooling.source == "env"
    assert tooling.server_launcher == "/opt/mine/lemond"
    mock_which.assert_not_called()


def test_darwin_probe_does_not_leak_into_linux_or_windows(mocker):
    """The macOS bin dirs must not be probed on other platforms — a Linux box
    with /usr/local/bin/lemond present is still resolved the Linux way."""
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Linux")
    mocker.patch("shutil.which", return_value=None)
    # ONLY the macOS-style path exists; the Linux canonical client does not.
    only_these_paths_exist(mocker, MACOS_DAEMON)

    tooling = resolve_lemonade()

    assert tooling.found is False, "macOS prefix must not satisfy the Linux probe"


# ---------------------------------------------------------------------------
# build_start_command() on macOS — systemctl is the Linux form and must never
# leak to a platform that has no systemd
# ---------------------------------------------------------------------------


def test_build_start_command_modern_macos_starts_the_daemon_not_systemctl(mocker):
    from gaia.llm.lemonade_launcher import LemonadeTooling

    mocker.patch("platform.system", return_value="Darwin")
    tooling = LemonadeTooling(
        found=True,
        kind="modern",
        client_path=MACOS_CLIENT,
        server_launcher=MACOS_DAEMON,
    )

    spec = build_start_command(tooling)

    assert spec.argv == [MACOS_DAEMON]
    assert "systemctl" not in spec.argv
    assert spec.env == {}


def test_build_start_command_modern_macos_without_launcher_fails_loudly(mocker):
    """No silent fallback: a modern macOS tooling object with no daemon path
    is a programming error, not something to guess at."""
    from gaia.llm.lemonade_launcher import LemonadeTooling

    mocker.patch("platform.system", return_value="Darwin")
    tooling = LemonadeTooling(
        found=True, kind="modern", client_path=MACOS_CLIENT, server_launcher=None
    )

    with pytest.raises(ValueError, match="lemond"):
        build_start_command(tooling)


def test_macos_end_to_end_resolve_then_start_command(mocker):
    """The whole chain the bug broke: probe -> resolve -> start command, with
    no mocking of resolve_lemonade itself (which would prove nothing)."""
    mocker.patch.dict(os.environ, {}, clear=True)
    mocker.patch("platform.system", return_value="Darwin")
    mocker.patch("shutil.which", return_value=None)
    only_these_paths_exist(mocker, MACOS_DAEMON, MACOS_CLIENT)

    spec = build_start_command(resolve_lemonade())

    assert spec.argv == [MACOS_DAEMON]
    assert spec.env == {}


# ---------------------------------------------------------------------------
# describe_start_hint() — the user-facing remedy must never name a command
# that does not exist on the host (issue #1867)
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("no_chosen_server")
def test_start_hint_modern_linux_names_systemctl_not_lemonade_server(mocker):
    """Modern Linux remedy is the systemd unit, never `lemonade-server serve`."""
    from gaia.llm.lemonade_launcher import LemonadeTooling, describe_start_hint

    mocker.patch("platform.system", return_value="Linux")
    mocker.patch(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        return_value=LemonadeTooling(
            found=True,
            kind="modern",
            client_path="/usr/bin/lemonade",
            server_launcher="/usr/bin/lemond",
        ),
    )

    hint = describe_start_hint(ctx_size=32768)

    assert hint.command is None
    assert "systemctl --user start lemond" in hint.instruction
    assert "32768" in hint.instruction
    assert "reload the model" in hint.instruction
    assert "lemonade-server" not in hint.instruction
    # systemctl returns immediately — callers must not append " &".
    assert hint.foreground is False
    # The Agent UI translates by this key, with the English sentence kept for
    # the CLI and TUI (#8080).
    assert hint.key == "service_context"
    assert hint.params == {
        "context_size": 32768,
        "command": "systemctl --user start lemond",
    }
    assert hint.instruction == (
        "If Lemonade is stopped, run `systemctl --user start lemond`. "
        "In Lemonade's model settings, set the context size to 32768 "
        "and reload the model. Starting an already running service "
        "does not change its context size."
    )


@pytest.mark.usefixtures("no_chosen_server")
def test_start_hint_modern_windows_points_at_the_tray_not_a_shell_command(mocker):
    """Modern Windows has no start command a user would run — the server is
    launched from the tray icon, so emit prose and NO command."""
    from gaia.llm.lemonade_launcher import LemonadeTooling, describe_start_hint

    mocker.patch("platform.system", return_value="Windows")
    mocker.patch(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        return_value=LemonadeTooling(
            found=True,
            kind="modern",
            client_path=r"C:\lemonade_server\bin\lemonade.exe",
            server_launcher=r"C:\lemonade_server\bin\LemonadeServer.exe",
        ),
    )

    hint = describe_start_hint(ctx_size=32768)

    assert hint.command is None
    assert "lemonade-server" not in hint.instruction
    assert "tray" in hint.instruction.lower()
    assert hint.key == "windows_tray"
    assert hint.params == {}


@pytest.mark.usefixtures("no_chosen_server")
def test_start_hint_windows_override_path_is_joined_for_cmd_not_posix(mocker):
    """A Windows path must not come back wrapped in POSIX single quotes —
    `'C:\\x\\lemond'` is not runnable in cmd.exe."""
    from gaia.llm.lemonade_launcher import LemonadeTooling, describe_start_hint

    mocker.patch("platform.system", return_value="Windows")
    mocker.patch(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        return_value=LemonadeTooling(
            found=True,
            kind="modern",
            client_path=r"C:\Program Files\lemonade\lemond",
            server_launcher=r"C:\Program Files\lemonade\lemond",
            source="env",
        ),
    )

    hint = describe_start_hint(ctx_size=None)

    # A quoted path needs `&` in PowerShell, so no one line serves both shells.
    assert hint.command is None
    assert hint.instruction == (
        'Run in Command Prompt: "C:\\Program Files\\lemonade\\lemond" '
        "— or in PowerShell: "
        "& 'C:\\Program Files\\lemonade\\lemond'"
    )
    assert hint.key == "windows_shells"
    assert hint.params == {
        "command": '"C:\\Program Files\\lemonade\\lemond"',
        "powershell_command": "& 'C:\\Program Files\\lemonade\\lemond'",
    }


def test_render_command_windows_renders_env_the_cmd_way_never_drops_it(mocker):
    """An env var must survive into the rendered command on Windows — as
    `set "VAR=..."`, not the POSIX `VAR=... cmd` form (which cmd.exe would
    treat as the program name). The quotes bound the value: unquoted, cmd.exe
    keeps the space before `&&` in it."""
    from gaia.llm.lemonade_launcher import _render_command

    mocker.patch("platform.system", return_value="Windows")

    rendered = _render_command([r"C:\lemonade\lemond"], {"LEMONADE_API_KEY": "k"})

    assert rendered == r'set "LEMONADE_API_KEY=k" && C:\lemonade\lemond'
    assert "k &&" not in rendered


@pytest.mark.usefixtures("no_chosen_server")
def test_start_hint_windows_modern_names_no_ctx_variable(mocker):
    """The hint must not tell a user to set a variable Lemonade never reads
    (#3320): with no env, cmd.exe and PowerShell agree on one bare command."""
    from gaia.llm.lemonade_launcher import LemonadeTooling, describe_start_hint

    mocker.patch("platform.system", return_value="Windows")
    mocker.patch(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        return_value=LemonadeTooling(
            found=True,
            kind="modern",
            client_path=r"C:\lemonade\lemonade.exe",
            server_launcher=r"C:\lemonade\lemond",  # non-.exe modern launcher
            source="env",
        ),
    )

    hint = describe_start_hint(ctx_size=32768)

    assert hint.command == r"C:\lemonade\lemond"
    assert hint.instruction == r"Run: C:\lemonade\lemond"
    assert "CTX" not in hint.instruction


@pytest.mark.usefixtures("no_chosen_server")
def test_start_hint_windows_keeps_one_command_when_both_shells_agree(mocker):
    """An unquoted path with no env runs as-is in cmd.exe and PowerShell, so
    the hint stays a single command the Agent UI can show as code."""
    from gaia.llm.lemonade_launcher import LemonadeTooling, describe_start_hint

    mocker.patch("platform.system", return_value="Windows")
    mocker.patch(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        return_value=LemonadeTooling(
            found=True,
            kind="modern",
            client_path=r"C:\lemonade\lemond",
            server_launcher=r"C:\lemonade\lemond",
            source="env",
        ),
    )

    hint = describe_start_hint(ctx_size=None)

    assert hint.command == r"C:\lemonade\lemond"
    assert hint.instruction == f"Run: {hint.command}"


@pytest.mark.parametrize(
    "argv, env, expected",
    [
        ([r"C:\x\lemond"], {}, r"C:\x\lemond"),
        (
            [r"C:\Users\Jane Doe\LemonadeServer.exe", "--silent"],
            {"LEMONADE_API_KEY": "k"},
            r"$env:LEMONADE_API_KEY=k; & 'C:\Users\Jane Doe\LemonadeServer.exe' --silent",
        ),
        # `$` and backtick stay literal only inside single quotes; `'` doubles.
        ([r"C:\O'Neil $x\lemond"], {}, r"& 'C:\O''Neil $x\lemond'"),
        (["lemond"], {"B": "2", "A": "1"}, "$env:A=1; $env:B=2; lemond"),
    ],
)
def test_render_powershell_quotes_for_powershell(argv, env, expected):
    from gaia.llm.lemonade_launcher import _render_powershell

    assert _render_powershell(argv, env) == expected


def test_start_hint_macos_names_the_daemon_via_real_detection(mocker):
    """macOS remedy on a working install, driven by the real probe — no
    mocking of resolve_lemonade, which would only prove we called it."""
    from gaia.llm.lemonade_launcher import describe_start_hint

    clear_env_keeping_home(mocker)
    mocker.patch("platform.system", return_value="Darwin")
    mocker.patch("shutil.which", return_value=None)
    only_these_paths_exist(mocker, MACOS_DAEMON, MACOS_CLIENT)

    hint = describe_start_hint(ctx_size=32768)

    assert hint.command == MACOS_DAEMON
    assert "lemonade-server" not in hint.instruction
    assert "systemctl" not in hint.instruction
    # The app is the normal macOS entry point, so name it alongside the CLI.
    assert "Lemonade app" in hint.instruction
    assert hint.foreground is True
    assert hint.instruction == (
        f"Start the Lemonade app from Applications, or run: {MACOS_DAEMON}"
    )
    assert hint.key == "macos_app_or_command"
    assert hint.params == {"command": MACOS_DAEMON}


def test_start_hint_macos_app_installed_but_no_binaries_describes_the_app(mocker):
    """App bundle present but no daemon on disk: describe the app, do NOT
    invent a shell command."""
    from gaia.llm.lemonade_launcher import StartHint, describe_start_hint

    clear_env_keeping_home(mocker)
    mocker.patch("platform.system", return_value="Darwin")
    mocker.patch("shutil.which", return_value=None)
    only_these_paths_exist(mocker, "/Applications/lemonade-app.app")

    hint = describe_start_hint()

    assert hint == StartHint(
        instruction="Start the Lemonade app from Applications, then retry.",
        key="macos_app",
    )


def test_start_hint_macos_nothing_installed_points_at_gaia_init(mocker):
    """Nothing installed on macOS: `gaia init` is the supported remedy."""
    from gaia.llm.lemonade_launcher import StartHint, describe_start_hint

    clear_env_keeping_home(mocker)
    mocker.patch("platform.system", return_value="Darwin")
    mocker.patch("shutil.which", return_value=None)
    only_these_paths_exist(mocker)

    hint = describe_start_hint()

    assert hint == StartHint(
        instruction=(
            "Lemonade Server is not installed. Run `gaia init` to install it, "
            "or set LEMONADE_SERVER_PATH to an existing install."
        ),
        key="not_installed",
    )


@pytest.mark.parametrize("system", ["Linux", "Windows"])
def test_start_hint_not_installed_on_supported_platform_points_at_gaia_init(
    mocker, system
):
    """Nothing installed on a supported platform: `gaia init` is the remedy,
    not a start command for software that isn't there."""
    from gaia.llm.lemonade_launcher import (
        LemonadeTooling,
        StartHint,
        describe_start_hint,
    )

    mocker.patch("platform.system", return_value=system)
    mocker.patch(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        return_value=LemonadeTooling(found=False, kind="none"),
    )
    # No server chosen: the run's own LEMONADE_BASE_URL would be one.
    mocker.patch("gaia.llm.lemonade_client.configured_lemonade_url", return_value=None)

    hint = describe_start_hint()

    assert hint == StartHint(
        instruction=(
            "Lemonade Server is not installed. Run `gaia init` to install it, "
            "or set LEMONADE_SERVER_PATH to an existing install."
        ),
        key="not_installed",
    )


@pytest.mark.parametrize("system", ["Linux", "Windows", "Darwin"])
def test_start_hint_for_a_chosen_server_never_says_not_installed(mocker, system):
    """A server the user pointed GAIA at is theirs to start; setup can't fix it."""
    from gaia.llm.lemonade_launcher import (
        OTHER_SERVER_START_HINT,
        LemonadeTooling,
        StartHint,
        describe_start_hint,
    )

    mocker.patch("platform.system", return_value=system)
    mocker.patch("gaia.llm.lemonade_launcher._macos_app_installed", return_value=False)
    mocker.patch(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        return_value=LemonadeTooling(found=False, kind="none"),
    )
    mocker.patch(
        "gaia.llm.lemonade_client.configured_lemonade_url",
        return_value="http://127.0.0.1:59999/api/v1",
    )

    hint = describe_start_hint()

    assert hint == StartHint(
        instruction=(
            f"The model server GAIA uses is at 127.0.0.1:59999. "
            f"{OTHER_SERVER_START_HINT}"
        ),
        key="chosen_server",
        params={"address": "127.0.0.1:59999"},
    )
    assert "gaia init" not in hint.instruction


@pytest.mark.parametrize(
    "launcher",
    [r"C:\lemonade_server\bin\LemonadeServer.exe", "/usr/bin/lemond"],
)
def test_start_hint_for_a_chosen_server_names_it_not_the_install_here(mocker, launcher):
    """The tray or local install starts the default server, not the chosen one."""
    from gaia.llm.lemonade_launcher import (
        OTHER_SERVER_START_HINT,
        LemonadeTooling,
        StartHint,
        describe_start_hint,
    )

    mocker.patch("platform.system", return_value="Windows")
    mocker.patch(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        return_value=LemonadeTooling(
            found=True, kind="modern", client_path=launcher, server_launcher=launcher
        ),
    )
    mocker.patch.dict(
        os.environ, {"LEMONADE_BASE_URL": "http://127.0.0.1:4328/api/v1"}, clear=False
    )

    hint = describe_start_hint(ctx_size=32768)

    assert hint == StartHint(
        instruction=(
            f"The model server GAIA uses is at 127.0.0.1:4328. "
            f"{OTHER_SERVER_START_HINT}"
        ),
        key="chosen_server",
        params={"address": "127.0.0.1:4328"},
    )
    for wrong in ("tray", "Start menu", "Run", "systemctl", "lemond"):
        assert wrong not in hint.instruction


@pytest.mark.usefixtures("no_chosen_server")
def test_start_hint_instruction_embeds_the_command_verbatim(mocker):
    """`instruction` is the single string call sites print — when a command
    exists it must contain it, so no call site has to re-render it."""
    from gaia.llm.lemonade_launcher import LemonadeTooling, describe_start_hint

    mocker.patch("platform.system", return_value="Linux")
    mocker.patch(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        return_value=LemonadeTooling(
            found=True,
            kind="modern",
            source="env",
            client_path="/usr/bin/lemonade",
            server_launcher="/usr/bin/lemond",
        ),
    )

    hint = describe_start_hint(ctx_size=65536)

    assert hint.command in hint.instruction
    assert hint.instruction == "Run: /usr/bin/lemond"
    assert hint.key == "run_command"
    assert hint.params == {"command": "/usr/bin/lemond"}


def test_start_hint_points_at_gaias_own_server_once_init_installed_it(
    tmp_path, gaia_owned_lemonade
):
    from gaia.llm.lemonade_embedded import EmbeddedLemonade
    from gaia.llm.lemonade_launcher import describe_start_hint

    daemon = EmbeddedLemonade().daemon_path
    daemon.parent.mkdir(parents=True)
    daemon.write_bytes(b"")
    hint = describe_start_hint()
    assert hint.command == "gaia lemonade embedded start"
    assert "not installed" not in hint.instruction


def test_start_hint_prefers_a_configured_lemonade_base_url_over_embedded(
    mocker, tmp_path
):
    """A user pointing GAIA at another server must not be told to start the
    embedded one, even if `gaia init` also installed it -- GAIA's own
    LemonadeManager.start_embedded_if_stopped skips the embedded server in
    this case, so the hint must agree."""
    from gaia.llm.lemonade_embedded import EmbeddedLemonade
    from gaia.llm.lemonade_launcher import LemonadeTooling, describe_start_hint

    daemon = EmbeddedLemonade().daemon_path
    daemon.parent.mkdir(parents=True)
    daemon.write_bytes(b"")
    mocker.patch.dict(
        os.environ, {"LEMONADE_BASE_URL": "http://localhost:9000"}, clear=False
    )
    mocker.patch(
        "gaia.llm.lemonade_launcher.resolve_lemonade",
        return_value=LemonadeTooling(found=False, kind="none"),
    )

    hint = describe_start_hint()

    assert hint.command != "gaia lemonade embedded start"


# ---------------------------------------------------------------------------
# Windows precedence and PowerShell parity (issue #1941). The Python
# contract is pinned here; the PowerShell sites are read as text and their
# probe order checked against the same contract, because PowerShell cannot
# run on every test host. Windows CI (test_lemonade_server.yml) compares
# the action and Python resolutions live on a runner.
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MODERN_PS_DIR = r"$env:LOCALAPPDATA\lemonade_server\bin"
_MODERN_PS_EXE = r"$env:LOCALAPPDATA\lemonade_server\bin\LemonadeServer.exe"
_MSI_PS_EXE = r"$env:ProgramFiles\Lemonade Server\bin\LemonadeServer.exe"
_STALE_PS_DIR = r"Programs\Lemonade Server\bin"
_PS_POINTER = "mirrors resolve_lemonade() in src/gaia/llm/lemonade_launcher.py"
_ACTION_YML = ".github/actions/install-lemonade/action.yml"
_ENSURE_PS1 = "installer/scripts/ensure-lemonade-running.ps1"
_RESET_PS1 = "installer/scripts/reset-lemonade.ps1"
_CLEANUP_PS1 = "installer/scripts/cleanup-lemonade.ps1"
_SMOKE_WORKFLOW = ".github/workflows/test_lemonade_server.yml"


def _read_repo_file(rel_path):
    return (_REPO_ROOT / rel_path).read_text(encoding="utf-8")


def _must_index(text, needle, where):
    idx = text.find(needle)
    assert idx != -1, f"{needle!r} not found in {where}"
    return idx


def test_windows_modern_canonical_path_resolves_exactly(mocker):
    """Windows: the modern canonical install resolves as probe-sourced, and
    a legacy binary on PATH is never consulted for it."""
    local_appdata = "/home/test/AppData/Local"
    modern_server = (
        Path(local_appdata) / "lemonade_server" / "bin" / "LemonadeServer.exe"
    )
    modern_client = Path(local_appdata) / "lemonade_server" / "bin" / "lemonade.exe"
    mocker.patch.dict(os.environ, {"LOCALAPPDATA": local_appdata}, clear=True)
    mocker.patch("platform.system", return_value="Windows")
    mock_which = mocker.patch(
        "shutil.which", return_value="/usr/local/bin/lemonade-server"
    )
    only_these_paths_exist(mocker, modern_server)

    tooling = resolve_lemonade()

    assert tooling.found is True
    assert tooling.kind == "modern"
    assert tooling.source == "probe"
    assert tooling.server_launcher == str(modern_server)
    assert tooling.client_path == str(modern_client)
    mock_which.assert_not_called()


def test_windows_env_override_beats_modern_canonical(mocker):
    """Windows: LEMONADE_SERVER_PATH wins verbatim even when the modern
    canonical install also exists."""
    local_appdata = "/home/test/AppData/Local"
    modern_server = (
        Path(local_appdata) / "lemonade_server" / "bin" / "LemonadeServer.exe"
    )
    mocker.patch.dict(
        os.environ,
        {
            "LOCALAPPDATA": local_appdata,
            "LEMONADE_SERVER_PATH": r"C:\custom\LemonadeServer.exe",
        },
        clear=True,
    )
    mocker.patch("platform.system", return_value="Windows")
    only_these_paths_exist(mocker, modern_server)

    tooling = resolve_lemonade()

    assert tooling.found is True
    assert tooling.source == "env"
    assert tooling.server_launcher == r"C:\custom\LemonadeServer.exe"
    assert tooling.client_path == r"C:\custom\LemonadeServer.exe"


def test_windows_legacy_on_path_alone_is_not_found(mocker):
    """Windows: a lone legacy lemonade-server on PATH is not a supported
    install (the PowerShell legacy fallbacks are a CI-action extra, not
    part of the Python contract)."""
    mocker.patch.dict(
        os.environ, {"LOCALAPPDATA": "/home/test/AppData/Local"}, clear=True
    )
    mocker.patch("platform.system", return_value="Windows")
    mock_which = mocker.patch(
        "shutil.which", return_value=r"C:\tools\lemonade-server.exe"
    )
    only_these_paths_exist(mocker)

    tooling = resolve_lemonade()

    assert tooling.found is False
    assert tooling.kind == "none"
    mock_which.assert_not_called()


def test_python_contract_is_written_down_in_the_module_docstring():
    """The single written contract lists the env override and the modern
    canonical path per OS, as implemented."""
    import gaia.llm.lemonade_launcher as launcher

    doc = launcher.__doc__ or ""
    for needle in (
        "LEMONADE_SERVER_PATH",
        "no existence check",
        "falls through to its probes when",
        r"%LOCALAPPDATA%\lemonade_server\bin\LemonadeServer.exe",
        "/usr/bin/lemonade",
        "/usr/bin/lemond",
        "/usr/local/bin/lemond",
        "/opt/homebrew/bin/lemond",
    ):
        assert needle in doc, needle


def test_powershell_sites_point_at_the_python_contract():
    """Each PowerShell detection site cites the contract it mirrors; the
    ensure launcher cites it at both of its resolution sites."""
    for rel_path in (_ACTION_YML, _ENSURE_PS1, _RESET_PS1):
        assert _PS_POINTER.lower() in _read_repo_file(rel_path).lower(), rel_path
    assert _read_repo_file(_ENSURE_PS1).lower().count(_PS_POINTER.lower()) >= 2


def test_stale_programs_probe_is_gone_from_the_action():
    """The stale per-user Programs probe must not outrank (or sit beside)
    the modern canonical path in the action."""
    assert _STALE_PS_DIR not in _read_repo_file(_ACTION_YML)


def test_action_env_then_modern_then_msi_then_legacy_then_path():
    """Find-LemonadeServer order: env override, modern canonical, MSI and
    other documented dirs, legacy names, then PATH."""
    action = _read_repo_file(_ACTION_YML)
    start = _must_index(action, "function Find-LemonadeServer", _ACTION_YML)
    end = _must_index(action, "function Refresh-EnvPath", _ACTION_YML)
    block = action[start:end]

    env_i = _must_index(block, "$env:LEMONADE_SERVER_PATH", "Find-LemonadeServer")
    modern_i = _must_index(block, _MODERN_PS_DIR, "Find-LemonadeServer")
    msi_i = _must_index(
        block, r"$env:ProgramFiles\Lemonade Server\bin", "Find-LemonadeServer"
    )
    legacy_i = _must_index(
        block, 'Join-Path $path "lemonade-server.exe"', "Find-LemonadeServer"
    )
    path_i = _must_index(block, "Get-Command $name", "Find-LemonadeServer")

    assert env_i < modern_i < msi_i
    assert modern_i < legacy_i < path_i


def test_ensure_env_then_modern_then_msi_at_both_sites():
    """Both ensure-lemonade-running.ps1 resolution sites keep the ServerExe
    parameter (defaulting to the env override) and the modern canonical
    probe ahead of the MSI layouts; the persistent site probes its
    existing ServerExe before any canonical path."""
    text = _read_repo_file(_ENSURE_PS1)

    env_i = _must_index(text, "$env:LEMONADE_SERVER_PATH", _ENSURE_PS1)
    first_modern_i = _must_index(text, _MODERN_PS_EXE, _ENSURE_PS1)
    first_msi_i = _must_index(text, _MSI_PS_EXE, _ENSURE_PS1)
    assert env_i < first_modern_i < first_msi_i

    persistent_start = _must_index(
        text, "if (-not $ServerExe -or -not (Test-Path $ServerExe))", _ENSURE_PS1
    )
    persistent = text[persistent_start:]
    persistent_modern_i = _must_index(persistent, _MODERN_PS_EXE, "persistent site")
    persistent_glob_i = _must_index(
        persistent, r"C:\Program Files*\Lemonade Server\bin", "persistent site"
    )
    assert persistent_modern_i < persistent_glob_i


def test_reset_env_then_modern_then_msi():
    """reset-lemonade.ps1 verifies the install with the same opening
    order: env override, modern canonical, then MSI layouts."""
    text = _read_repo_file(_RESET_PS1)

    env_i = _must_index(text, "$env:LEMONADE_SERVER_PATH", _RESET_PS1)
    modern_i = _must_index(text, _MODERN_PS_EXE, _RESET_PS1)
    msi_i = _must_index(text, _MSI_PS_EXE, _RESET_PS1)

    assert env_i < modern_i < msi_i


def test_cleanup_lemonade_has_no_binary_detection_to_mirror():
    """cleanup-lemonade.ps1 only reaps processes by name and frees a port;
    it resolves no binary path, so there is no probe order to mirror."""
    text = _read_repo_file(_CLEANUP_PS1)

    assert _MODERN_PS_DIR not in text
    assert "LEMONADE_SERVER_PATH" not in text


def test_windows_smoke_workflow_compares_action_and_python_resolution():
    """The Windows smoke workflow keeps the live comparison step: the
    action output against resolve_lemonade() on the same runner."""
    workflow = _read_repo_file(_SMOKE_WORKFLOW)

    assert "id: install-lemonade" in workflow
    assert "steps.install-lemonade.outputs.lemonade-path" in workflow
    assert "from gaia.llm.lemonade_launcher import resolve_lemonade" in workflow


def test_action_set_but_missing_override_fails_before_probes():
    """Find-LemonadeServer mirrors Python on a set-but-missing override:
    resolve_lemonade() uses the value verbatim with no existence check,
    so the action errors and exits 1 instead of falling through to its
    probes and reporting a different binary than GAIA would use."""
    action = _read_repo_file(_ACTION_YML)
    start = _must_index(action, "function Find-LemonadeServer", _ACTION_YML)
    end = _must_index(action, "function Refresh-EnvPath", _ACTION_YML)
    block = action[start:end]

    err_i = _must_index(
        block, "::error::LEMONADE_SERVER_PATH is set to", "Find-LemonadeServer"
    )
    assert "but that file does not exist" in block
    exit_i = block.find("exit 1", err_i)
    assert exit_i != -1, "set-but-missing override must exit 1 in the action"
    search_i = _must_index(block, "$searchPaths = @(", "Find-LemonadeServer")
    modern_i = _must_index(block, _MODERN_PS_DIR, "Find-LemonadeServer")

    assert err_i < exit_i < search_i < modern_i
    assert _STALE_PS_DIR not in action


def test_reset_set_but_missing_override_fails_before_probe():
    """reset-lemonade.ps1 stops on a set-but-missing override before its
    probe loop (installer error idiom, no GitHub ::error:: syntax), so
    the loop guard only ever covers the unset case."""
    text = _read_repo_file(_RESET_PS1)

    err_i = _must_index(text, "ERROR: LEMONADE_SERVER_PATH is set to", _RESET_PS1)
    assert "but that file does not exist" in text
    exit_i = text.find("exit 1", err_i)
    assert exit_i != -1, "set-but-missing override must exit 1 in reset"
    foreach_i = _must_index(text, "foreach ($cand in @(", _RESET_PS1)

    assert err_i < exit_i < foreach_i
    assert "::error::" not in text


def test_smoke_step_keeps_python_stderr_and_checks_exit_codes():
    """Both parity python calls let stderr reach the log (no 2>$null and
    no 2>&1 merge, per the PowerShell 5.1 NativeCommandError trap the
    action documents) and check $LASTEXITCODE after each call."""
    workflow = _read_repo_file(_SMOKE_WORKFLOW)
    start = _must_index(
        workflow, "Verify Lemonade resolution parity with Python", _SMOKE_WORKFLOW
    )
    end = _must_index(
        workflow, "Start Lemonade Server, Load Model, and Test", _SMOKE_WORKFLOW
    )
    step = workflow[start:end]

    assert step.count("python -c") >= 2
    assert "2>$null" not in step
    assert "2>&1" not in step
    assert step.count("$LASTEXITCODE -ne 0") >= 2


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
