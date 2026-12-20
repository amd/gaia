# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The frozen ``gaia`` carries every extra a command it lists needs.

v0.26.0-rc18 froze only ``[ui]``: ``gaia mcp serve``/``tui``/``code-index``
died on "No module named 'mcp'", ``gaia talk`` on a missing sounddevice, and the
Windows schedule notification fell back to a message box. A frozen app has no
pip, so the build has to carry them, and the smoke test has to start them.
"""

from __future__ import annotations

import ast
import importlib.metadata
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
CORE = REPO / "installer" / "core"
BUILD_CORE = REPO / ".github" / "workflows" / "build_core.yml"
README = REPO / "installer" / "README.md"
CLI = REPO / "src" / "gaia" / "cli.py"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"core_extras_{name}", CORE / f"{name}.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


freeze = _load("freeze")
smoke = _load("smoke_test")


def _setup_extras() -> dict:
    tree = ast.parse((REPO / "setup.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "setup":
            for kw in node.keywords:
                if kw.arg == "extras_require":
                    return ast.literal_eval(kw.value)
    raise AssertionError("no extras_require in setup.py")


LOCK_INPUT = CORE / "requirements-freeze.in"
LOCK = "installer/core/requirements-freeze.txt"


def _installed_extras(text: str) -> tuple[str, ...]:
    match = re.search(r"^\.\[([^\]]+)\]$", text, re.MULTILINE)
    assert match, "no checkout-with-extras line found"
    return tuple(match.group(1).split(","))


def test_freeze_carries_the_extras_listed_commands_need():
    for extra in ("ui", "mcp", "talk", "notify", "slack", "computer"):
        assert extra in freeze.FREEZE_EXTRAS
    declared = _setup_extras()
    for extra in freeze.FREEZE_EXTRAS:
        assert extra in declared, f"setup.py declares no [{extra}] extra"
    assert any(r.startswith("plyer") for r in declared["notify"])


def test_the_freeze_job_installs_exactly_those_extras():
    assert _installed_extras(LOCK_INPUT.read_text(encoding="utf-8")) == (
        freeze.FREEZE_EXTRAS
    )
    steps = yaml.safe_load(BUILD_CORE.read_text(encoding="utf-8"))["jobs"]["freeze"][
        "steps"
    ]
    install = next(s for s in steps if s.get("name", "").startswith("Install the core"))
    for text in (
        install["run"],
        README.read_text(encoding="utf-8"),
        freeze.install_command(),
    ):
        assert f"--require-hashes -r {LOCK}" in text
        assert "--no-deps --no-build-isolation -e ." in text


def test_freeze_refuses_an_environment_without_them(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text('<div id="root"></div>', encoding="utf-8")
    monkeypatch.setattr(freeze, "WEBUI_DIST", dist)
    absent = {"mcp", "sounddevice", "plyer", "slack_sdk"}
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, _real=importlib.util.find_spec: (
            None if name in absent else _real(name) if name == "gaia" else object()
        ),
    )
    with pytest.raises(SystemExit) as exc:
        freeze._verify_freeze_env()
    message = str(exc.value)
    for module in absent:
        assert module in message
    assert f"--require-hashes -r {LOCK}" in message


def test_freeze_collects_what_is_imported_by_name():
    assert "mcp" in freeze.FILTERED_SUBMODULES
    assert {"sounddevice", "plyer", "mcp", "slack_sdk"} <= set(freeze.REQUIRED_MODULES)


def test_mcp_is_collected_without_its_cli():
    """``mcp.cli`` calls sys.exit(1) on import without typer: the rc18 fix build died."""
    assert "mcp" not in freeze.COLLECT_SUBMODULES
    assert "mcp.cli" in freeze.EXCLUDES
    seen = {}

    def fake_collect(package, filter):  # noqa: A002 - PyInstaller's keyword
        seen[package] = filter
        return [package]

    assert freeze.filtered_submodules(collect=fake_collect) == ["mcp"]
    keep = seen["mcp"]
    for name in ("mcp", "mcp.server", "mcp.server.stdio", "mcp.client"):
        assert keep(name), name
    for name in ("mcp.cli", "mcp.cli.cli", "mcp.cli.claude"):
        assert not keep(name), name


def test_real_collect_skips_mcp_cli():
    pytest.importorskip("mcp")
    pytest.importorskip("PyInstaller")
    names = freeze.filtered_submodules()
    assert "mcp.server" in names
    assert not [n for n in names if n == "mcp.cli" or n.startswith("mcp.cli.")]


def test_smoke_imports_the_new_modules_in_the_executable():
    for module in ("mcp.server", "gaia.audio.audio_recorder", "plyer"):
        assert module in smoke.BUNDLED_MODULES


#: A ``gaia`` subcommand the packaged app lists, and the extra it can't run without.
COMMAND_EXTRAS = {
    "mcp": "mcp",
    "talk": "talk",
    "slack": "slack",
    "computer-use": "computer",
}


@pytest.mark.parametrize("command, extra", sorted(COMMAND_EXTRAS.items()))
def test_every_listed_command_has_its_extra_frozen(command, extra):
    """Packaged GAIA shipped without slack-sdk, so `gaia slack` could never start."""
    cli = "".join(
        p.read_text(encoding="utf-8")
        for p in [CLI, *sorted(CLI.parent.glob("*_cli.py"))]
    )
    assert re.search(rf'subparsers\.add_parser\(\s*"{command}"', cli), command
    assert extra in freeze.FREEZE_EXTRAS


def test_slack_sdk_is_required_and_imported_by_the_smoke_test():
    declared = _setup_extras()
    assert any(r.startswith("slack-sdk") for r in declared["slack"])
    assert "slack_sdk" in freeze.REQUIRED_MODULES
    assert not freeze.is_excluded("slack_sdk")
    for module in (
        "slack_sdk",
        "slack_sdk.socket_mode",
        "slack_sdk.socket_mode.response",
        "gaia.messaging.slack.adapter",
    ):
        assert module in smoke.BUNDLED_MODULES, module


def test_slack_adapter_imports_only_what_the_smoke_test_checks():
    """A new ``slack_sdk`` import in the adapter must be imported by the smoke test too."""
    adapter = REPO / "src" / "gaia" / "messaging" / "slack" / "adapter.py"
    imported = {
        node.module
        for node in ast.walk(ast.parse(adapter.read_text(encoding="utf-8")))
        if isinstance(node, ast.ImportFrom)
        and node.module
        and node.module.split(".")[0] == "slack_sdk"
    }
    assert imported, "the adapter no longer imports slack_sdk"
    assert imported <= set(smoke.BUNDLED_MODULES), imported - set(smoke.BUNDLED_MODULES)


def test_smoke_starts_every_stdio_mcp_server_the_cli_lists():
    commands = smoke.mcp_stdio_commands("http://127.0.0.1:9", Path("repo"))
    cli = CLI.read_text(encoding="utf-8")
    for args in commands.values():
        assert args[0] == "mcp"
        assert f'mcp_subparsers.add_parser(\n        "{args[1]}"' in cli
    assert {args[1] for args in commands.values()} == {"serve", "tui", "code-index"}
    assert "--stdio" in commands["gaia mcp serve"]
    assert "--stdio" in commands["gaia mcp tui"]


@pytest.mark.parametrize(
    "stdout, answered",
    [
        (
            '{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-06-18",'
            '"serverInfo":{"name":"GAIA TUI","version":""}}}\n',
            True,
        ),
        ("Starting...\n" '{"jsonrpc":"2.0","id":1,"result":{"serverInfo":{}}}', True),
        ('{"jsonrpc":"2.0","id":1,"error":{"code":-32600,"message":"x"}}', False),
        ("Traceback (most recent call last):\nModuleNotFoundError: mcp", False),
        ("", False),
    ],
)
def test_smoke_recognises_an_initialize_answer(stdout, answered):
    assert smoke.answered_initialize(stdout) is answered


def test_smoke_talk_check_runs_against_this_checkout():
    """The script the smoke test hands the executable is valid where audio is."""
    try:
        importlib.metadata.distribution("sounddevice")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("sounddevice is not installed")
    if sys.platform.startswith("linux"):
        pytest.skip("Linux wheels carry no PortAudio")
    # A fresh interpreter, like the executable: another test's sounddevice stub
    # in sys.modules makes find_spec raise.
    result = subprocess.run(
        [sys.executable, "-c", smoke.TALK_AUDIO_CHECK],
        env={**os.environ, "PYTHONPATH": str(REPO / "src")},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_core_and_agent_freezes_share_one_licence_exclusion_list():
    """A GPL module added to the agent's list must stay out of the core too."""
    agent = importlib.util.spec_from_file_location(
        "core_extras_agent_freeze",
        REPO / "hub" / "agents" / "gaia" / "python" / "packaging" / "freeze.py",
    )
    agent_freeze = importlib.util.module_from_spec(agent)
    agent.loader.exec_module(agent_freeze)

    assert freeze.GPL_EXCLUDES == agent_freeze.GPL_EXCLUDES
    assert freeze.LGPL_EXCLUDES == agent_freeze.LGPL_EXCLUDES
    for name in (
        agent_freeze.GPL_EXCLUDES
        + agent_freeze.LGPL_EXCLUDES
        + agent_freeze.ML_EXCLUDES
    ):
        assert freeze.is_excluded(name), name


COMPUTER = REPO / "src" / "gaia" / "computer"


def _computer_sources():
    return sorted(COMPUTER.rglob("*.py"))


def _get_module_calls(path: Path):
    """``(line, argument)`` for each ``GetModule(...)`` call in *path*."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "attr", getattr(node.func, "id", "")) == "GetModule"
        ):
            arg = node.args[0] if node.args else None
            literal = arg.value if isinstance(arg, ast.Constant) else None
            yield node.lineno, literal


def test_every_comtypes_typelib_a_provider_loads_is_pregenerated():
    """A frozen app cannot write ``comtypes.gen``: an unlisted type library fails there."""
    found = {}
    for path in _computer_sources():
        for line, typelib in _get_module_calls(path):
            where = f"{path.relative_to(REPO)}:{line}"
            assert isinstance(typelib, str), (
                f"{where} passes GetModule a computed argument; name the type "
                "library literally so the freeze can generate it"
            )
            found[typelib] = where
    assert found, "no provider calls GetModule; drop COMTYPES_TYPELIBS"
    missing = set(found) - set(freeze.COMTYPES_TYPELIBS)
    assert not missing, (
        f"add {sorted(missing)} to COMTYPES_TYPELIBS in installer/core/freeze.py "
        f"(used at {[found[t] for t in sorted(missing)]})"
    )


def _install_requires() -> set[str]:
    tree = ast.parse((REPO / "setup.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "setup":
            for kw in node.keywords:
                if kw.arg == "install_requires":
                    return {
                        re.split(r"[<>=!~;\[ ]", r, maxsplit=1)[0].lower()
                        for r in ast.literal_eval(kw.value)
                    }
    raise AssertionError("no install_requires in setup.py")


#: Import name -> distribution, where they differ.
_DISTRIBUTION = {
    "PIL": "pillow",
    "win32api": "pywin32",
    "win32con": "pywin32",
    "win32gui": "pywin32",
}


def test_computer_use_bindings_are_collected():
    """gaia.computer imports only core packages and the ones collected for it."""
    stdlib = set(sys.stdlib_module_names)
    third_party = set()
    for path in _computer_sources():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module]
            else:
                continue
            third_party |= {
                n.split(".")[0]
                for n in names
                if n.split(".")[0] not in stdlib | {"gaia", "__future__"}
            }
    collected = set(
        freeze.WINDOWS_COMPUTER_COLLECT_SUBMODULES + freeze.WINDOWS_COMPUTER_COLLECT_ALL
    )
    core = _install_requires()
    stray = {
        name
        for name in third_party - collected
        if _DISTRIBUTION.get(name, name).lower() not in core
    }
    assert not stray, (
        f"gaia.computer imports {sorted(stray)}, which neither the core install "
        "nor WINDOWS_COMPUTER_COLLECT_* in installer/core/freeze.py carries"
    )


def test_freeze_generates_the_wrappers_it_lists(monkeypatch):
    monkeypatch.setattr(freeze.sys, "platform", "win32")
    calls = []

    def fake(typelib):
        calls.append(typelib)
        return type(sys)(freeze.COMTYPES_TYPELIBS[typelib])

    assert freeze.pregenerate_comtypes_wrappers(get_module=fake) == list(
        freeze.COMTYPES_TYPELIBS.values()
    )
    assert calls == list(freeze.COMTYPES_TYPELIBS)

    def wrong(typelib):
        return type(sys)("comtypes.gen.Elsewhere")

    with pytest.raises(SystemExit, match="COMTYPES_TYPELIBS"):
        freeze.pregenerate_comtypes_wrappers(get_module=wrong)


@pytest.mark.skipif(sys.platform != "win32", reason="comtypes is Windows-only")
def test_real_comtypes_generates_the_listed_modules():
    pytest.importorskip("comtypes")
    assert freeze.pregenerate_comtypes_wrappers() == list(
        freeze.COMTYPES_TYPELIBS.values()
    )


def test_computer_use_is_only_collected_on_windows(monkeypatch):
    monkeypatch.setattr(freeze.sys, "platform", "linux")
    assert freeze.windows_computer_collect() == ([], [])
    assert freeze.windows_computer_required() == []
    assert freeze.pregenerate_comtypes_wrappers() == []
    monkeypatch.setattr(freeze.sys, "platform", "win32")
    submodules, collect_all = freeze.windows_computer_collect()
    assert {"comtypes", "pycaw"} <= set(submodules) and "winrt" in collect_all
    assert "winrt.windows.media.control" in freeze.windows_computer_required()


def test_smoke_checks_computer_use_without_changing_the_saved_level():
    assert "computer-use disable" in smoke.NEVER_STARTED
    assert smoke.never_started(["computer-use", "disable"])
    assert smoke.never_started(["computer-use", "status"]) is None
    assert "UIAutomationCore.dll" in smoke.COMPUTER_COM_CHECK
    assert "oleacc.dll" in smoke.COMPUTER_COM_CHECK
    assert "AppSession(pc)" in smoke.COMPUTER_COM_CHECK
    assert "apps_only=True" in smoke.COMPUTER_COM_CHECK
    if sys.platform == "win32":
        assert "gaia.computer.app_worker" in smoke.BUNDLED_MODULES
        assert "gaia.computer.providers.windows.managed_site" in smoke.BUNDLED_MODULES
        assert "gaia.computer.providers.windows" in smoke.BUNDLED_MODULES


def test_desktop_smoke_uses_only_a_simulated_pc(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "windows")
    monkeypatch.setenv("GAIA_COMPUTER_SIM_STATE", str(tmp_path / "state.json"))
    check = smoke.Smoke(Path(sys.executable), tmp_path)
    check.env["PYTHONPATH"] = str(REPO / "src")
    assert "GAIA_COMPUTER_SIM_STATE" not in check.env
    check.computer_dispatch()
    assert not check.failures
    assert not (tmp_path / "state.json").exists()
    assert os.environ["GAIA_COMPUTER_BACKEND"] == "windows"
