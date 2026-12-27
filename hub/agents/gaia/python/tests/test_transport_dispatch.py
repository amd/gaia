# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One binary, two transports: what ``gaia_reference.server.main`` dispatches on.

``gaia-agent`` is spawned two different ways and neither invocation may land in
the other's parser:

* the daemon runs ``<binary> --host H --port P`` (``gaia.daemon.sidecars.
  manager``) and expects the HTTP sidecar — note it passes NO ``--serve``, which
  is why the bind flags have to select HTTP on their own;
* the TUI runs ``<binary> --json-events`` and then speaks newline-delimited JSON
  over the child's pipes (``tui/internal/catalog/catalog.go``).

Only the uvicorn entry was ever frozen, so the TUI's argv died on
``unrecognized arguments: --json-events`` and no shipped binary could serve it.
The tests here pin the split, and pin that a flag from the wrong transport is a
loud argparse error rather than a quiet switch to the other one.
"""

from __future__ import annotations

import logging
import sys

import pytest

pytest.importorskip("gaiapy")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from gaia_reference import server as server_mod  # noqa: E402
from gaia_reference import stdio as stdio_mod  # noqa: E402
from gaiapy import entry as entry_mod  # noqa: E402


@pytest.fixture
def launches(monkeypatch):
    from gaia import harness_cli

    calls = []
    monkeypatch.setattr(harness_cli, "resolve_gaiacpp", lambda: "verified-gaiacpp")
    monkeypatch.setattr(
        harness_cli, "run_program", lambda argv: calls.append(argv) or 7
    )
    for key in (
        "GAIA_GAIA_SIDECAR_TOKEN_FILE",
        "GAIA_GAIA_SIDECAR_TOKEN",
        "GAIA_HISTORY_FILE",
        "GAIA_SESSION_KIND",
        "GAIA_HOST_KEYCHAIN_SECRET_FILE",
    ):
        monkeypatch.delenv(key, raising=False)
    return calls


@pytest.mark.parametrize(
    "args, expected",
    [
        ([], ["--stdio"]),
        (["--history-file", "chat.db"], ["--stdio", "--history-file", "chat.db"]),
        (["--json-events", "--dev", "--model=m"], ["--stdio", "--model", "m", "--dev"]),
        (["--workspace"], ["--stdio", "--workspace"]),
        (["--use-claude"], ["--stdio", "--use-claude"]),
        (
            ["--use-claude", "--claude-model", "claude-test"],
            ["--stdio", "--use-claude", "--claude-model", "claude-test"],
        ),
        (["--accept-edits"], ["--stdio", "--accept-edits"]),
        (["--serve"], ["--host", "127.0.0.1", "--port", "8141"]),
        (["--host=::1", "--port=9000"], ["--host", "::1", "--port", "9000"]),
        (["--port", "8150"], ["--host", "127.0.0.1", "--port", "8150"]),
    ],
)
def test_native_dispatch_preserves_exit_status(launches, monkeypatch, args, expected):
    monkeypatch.setenv("GAIA_GAIA_SIDECAR_TOKEN", "test")
    monkeypatch.setattr(sys, "argv", ["gaia-agent", *args])
    assert server_mod.main(args) == 7
    assert launches == [["verified-gaiacpp", *expected]]


@pytest.mark.parametrize(
    "args",
    [
        ["--serve", "--json-events"],
        ["--host", "0.0.0.0"],
        ["--serve", "--use-claude"],
        ["--claude-model", "claude-test"],
        ["--workspace", "--full-access"],
        ["--serve", "--workspace"],
        ["--mcp"],
    ],
)
def test_invalid_transport_cannot_start_another_mode(launches, monkeypatch, args):
    monkeypatch.setenv("GAIA_GAIA_SIDECAR_TOKEN", "test")
    with pytest.raises(SystemExit) as exc:
        entry_mod.main(args)
    assert exc.value.code == 2
    assert launches == []


def test_http_without_token_cannot_drop_into_the_repl(launches):
    with pytest.raises(SystemExit) as exc:
        entry_mod.main(["--serve"])
    assert exc.value.code == 2
    assert launches == []


def test_the_asgi_app_stays_importable_at_module_level():
    """``uvicorn server:app --app-dir ...`` resolves it by attribute lookup.

    That is how the daemon starts the sidecar in dev mode, so the app must exist
    on the module without main() ever being called.
    """
    assert isinstance(getattr(server_mod, "app"), FastAPI)


def test_building_the_app_writes_nothing_to_the_log(caplog):
    """Importing this module is how the frozen binary reaches the stdio wire.

    ``app = build_app()`` runs at import, so a line logged from there lands on
    stdout ahead of the first JSON event and the TUI renders it as a malformed
    event. The caller-auth banner belongs to server startup instead.
    """
    with caplog.at_level(logging.DEBUG):
        server_mod.build_app()
    assert [r.getMessage() for r in caplog.records] == []


def test_the_caller_auth_banner_still_reaches_the_http_startup(caplog, monkeypatch):
    """Moving it to the lifespan must not lose it: it is a security notice."""
    monkeypatch.delenv("GAIA_GAIA_SIDECAR_TOKEN", raising=False)
    monkeypatch.delenv("GAIA_GAIA_SIDECAR_TOKEN_FILE", raising=False)
    monkeypatch.setenv("GAIA_SIDECAR_ALLOW_NO_TOKEN", "1")
    with caplog.at_level(logging.WARNING):
        with TestClient(server_mod.build_app()):
            pass
    assert any("authentication DISABLED" in r.getMessage() for r in caplog.records)


def test_the_two_transports_share_no_argv_spelling():
    """The dispatch is only unambiguous while the flag sets stay disjoint."""
    stdio_flags = {
        action.option_strings[0]
        for action in stdio_mod.build_parser()._actions
        if action.option_strings
    }
    assert stdio_flags.isdisjoint(entry_mod.HTTP_SELECTORS)


# ---------------------------------------------------------------------------
# The installed entry point
# ---------------------------------------------------------------------------
#
# Every test above calls ``server_mod.main`` directly, which is why they all
# passed while ``gaia-agent --serve`` was broken: the console script pointed at
# ``stdio:main``, past the dispatcher entirely, and importing the dispatcher
# cannot see that. These run the real thing.


def test_the_console_script_points_at_the_dispatcher():
    """Not at one transport's parser.

    ``pyproject.toml`` is the file that decides what the installed ``gaia-agent``
    runs, and it is not exercised by importing anything.
    """
    import tomllib
    from pathlib import Path

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    scripts = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["scripts"]
    assert scripts["gaia-agent"] == "gaiapy.entry:main", (
        "the console script must run the transport dispatcher; pointing it at "
        "stdio:main makes --serve unreachable, and at server:main makes the "
        "stdio wire import FastAPI"
    )


def test_the_dispatcher_does_not_import_fastapi_to_choose():
    """The stdio wire must not need an extras-only dependency to start.

    FastAPI ships in ``[ui]``/``[api]``, not the base install, and
    ``gaia_reference.server`` imports it at module scope and builds the ASGI app on
    import. A dispatcher that reached for it before deciding would make a plain
    ``gaia-agent`` fail on a machine that never wanted the HTTP transport.
    """
    import ast
    from pathlib import Path

    source = (Path(entry_mod.__file__)).read_text(encoding="utf-8")
    tree = ast.parse(source)
    module_level = [
        node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))
    ]
    names = {
        alias.name
        for node in module_level
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {node.module for node in module_level if isinstance(node, ast.ImportFrom)}
    for heavy in ("fastapi", "starlette", "uvicorn", "gaia_reference.server"):
        assert heavy not in names, f"{heavy} must not be imported to pick a transport"


@pytest.mark.parametrize(
    "argv", [["--serve"], ["--host", "127.0.0.1"], ["--port", "8150"]]
)
def test_every_http_selector_is_recognised_by_the_installed_script(argv):
    """Run the actual entry point the wheel installs, in a fresh interpreter.

    ``--serve`` reaching the stdio parser is the bug this whole module exists
    for, and it shows up as exit code 2 with 'unrecognized arguments'.
    """
    import subprocess

    # --help short-circuits before uvicorn binds anything, so this proves the
    # HTTP branch was selected without leaving a server running.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from gaiapy.entry import main; sys.exit(main(sys.argv[1:]))",
            *argv,
            "--help",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "unrecognized arguments" not in result.stderr, result.stderr
    assert (
        "gaia-agent --serve" in result.stdout
    ), f"the HTTP parser's help was expected, got:\n{result.stdout}\n{result.stderr}"


def test_the_dispatcher_runs_as_a_module_too():
    """`python -m gaiapy.entry` must behave like the installed script.

    That is how the CLI smoke test exercises an entry point without depending
    on PATH — and a module with no __main__ guard runs nothing under -m, which
    looks exactly like a binary that produces no output.
    """
    import subprocess

    result = subprocess.run(
        [sys.executable, "-m", "gaiapy.entry", "--help"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "usage:" in result.stdout.lower(), result.stdout + result.stderr
    assert "two transports" in result.stdout, "the transport help must lead"


def test_the_package_runs_as_a_module_too():
    """`python -m gaiapy` must reach the same dispatcher as the console script.

    The npm launcher's real-sidecar suite starts the source agent this way, and
    a package without ``__main__`` exits silently under ``-m``.
    """
    import subprocess

    result = subprocess.run(
        [sys.executable, "-m", "gaiapy", "--help"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "usage:" in result.stdout.lower(), result.stdout + result.stderr
    assert "two transports" in result.stdout, "the transport help must lead"


def test_the_freeze_entry_runs_a_python_file_before_building_the_agent(tmp_path):
    """The frozen binary is the only Python a release user has (#5088).

    ``run_python`` re-launches it with the runner flag. Run the freeze entry
    the way PyInstaller does (as ``__main__``) and check the script ran as
    ``__main__`` with its arguments, and that the agent stack was never
    imported — a child that builds the web app per snippet would be slow, and
    its import-time output would land in the script's.
    """
    import os
    import subprocess
    from pathlib import Path

    from gaiapy.python_runner import RUN_PYTHON_FILE_FLAG

    entry = Path(__file__).resolve().parents[1] / "packaging" / "server.py"
    script = tmp_path / "snippet.py"
    script.write_text(
        "import sys\n"
        "print(__name__, sys.argv[1:], 'gaia_reference.server' in sys.modules)\n"
        "sys.exit(5)\n",
        encoding="utf-8",
    )
    agent_root = Path(__import__("gaiapy").__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(agent_root), *filter(None, [env.get("PYTHONPATH")])]
    )

    result = subprocess.run(
        [sys.executable, str(entry), RUN_PYTHON_FILE_FLAG, str(script), "x"],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env=env,
        timeout=120,
    )

    assert result.returncode == 5, result.stderr
    assert result.stdout.strip() == "__main__ ['x'] False", result.stderr


@pytest.mark.parametrize(
    "argv",
    [["-p", "hi"], ["--print", "hi", "--model", "m"], ["--print=hi"], ["-p"]],
)
def test_print_keeps_legacy_permission_defaults(monkeypatch, launches, argv):
    import gaia.cli

    runs = []
    monkeypatch.setattr(gaia.cli, "main", runs.append)
    assert entry_mod.main(list(argv)) == 0
    assert runs == [[*argv, "--harness", "gaiapy"]]
    assert launches == []


@pytest.mark.parametrize(
    "frozen, fix",
    [(False, "Update the amd-gaia package"), (True, "Update GAIA")],
)
def test_print_needs_an_amd_gaia_that_knows_harness(
    monkeypatch, capsys, launches, frozen, fix
):
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a: None if name == "gaia.gaiacpp_client" else real(name, *a),
    )
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    assert entry_mod.main(["-p", "hi"]) == 1
    err = capsys.readouterr().err
    assert fix in err
    assert ("amd-gaia package" in err) is not frozen
    assert launches == []
