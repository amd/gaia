# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One binary, two transports: what ``gaiapy.server.main`` dispatches on.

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
import os
import sys

import pytest

pytest.importorskip("gaiapy")

import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from gaiapy import entry as entry_mod  # noqa: E402
from gaiapy import server as server_mod  # noqa: E402
from gaiapy import stdio as stdio_mod  # noqa: E402


@pytest.fixture
def served(monkeypatch):
    """Records ``(app, kwargs)`` for every uvicorn boot main() asks for."""
    calls = []
    # Every real launcher passes a caller token; the sidecar refuses to start without.
    monkeypatch.delenv("GAIA_GAIA_SIDECAR_TOKEN_FILE", raising=False)
    monkeypatch.setenv("GAIA_GAIA_SIDECAR_TOKEN", "launch-test-token")
    monkeypatch.setattr(
        uvicorn, "run", lambda app, **kwargs: calls.append((app, kwargs))
    )
    return calls


@pytest.fixture
def piped(monkeypatch):
    """Records the argv main() forwards to the stdio transport."""
    calls = []
    monkeypatch.setattr(stdio_mod, "main", lambda argv=None: calls.append(argv) or 0)
    return calls


def test_no_arguments_at_all_is_the_stdio_wire(served, piped):
    assert server_mod.main([]) == 0
    assert piped == [[]]
    assert served == []


def test_the_tui_argv_reaches_the_stdio_parser_verbatim(served, piped):
    argv = ["--json-events", "--dev", "--model", "Gemma-4-E4B-it-GGUF"]
    server_mod.main(list(argv))
    assert piped == [argv]
    assert served == []


def test_the_claude_flags_are_forwarded_untouched(served, piped):
    argv = ["--use-claude", "--claude-model", "claude-opus-5"]
    server_mod.main(list(argv))
    assert piped == [argv]
    assert served == []


def test_serve_runs_the_http_sidecar_on_the_loopback_defaults(served, piped):
    assert server_mod.main(["--serve"]) == 0
    assert len(served) == 1
    app, kwargs = served[0]
    assert app is server_mod.app
    assert kwargs["host"] == server_mod.DEFAULT_HOST
    assert kwargs["port"] == server_mod.DEFAULT_PORT
    assert piped == []


def test_the_daemons_bind_flags_select_http_without_serve(served, piped):
    """The daemon spawns the installed binary with no ``--serve`` at all."""
    server_mod.main(["--host", "127.0.0.1", "--port", "8141"])
    assert [kwargs["port"] for _, kwargs in served] == [8141]
    assert piped == []


def test_an_equals_form_bind_flag_still_selects_http(served, piped):
    server_mod.main(["--host=::1", "--port=9000"])
    assert [(kw["host"], kw["port"]) for _, kw in served] == [("::1", 9000)]
    assert piped == []


def test_serve_with_an_explicit_bind_is_accepted(served, piped):
    server_mod.main(["--serve", "--host", "127.0.0.1", "--port", "8199"])
    assert [(kw["host"], kw["port"]) for _, kw in served] == [("127.0.0.1", 8199)]
    assert piped == []


def test_a_stdio_flag_on_the_http_transport_is_refused_not_reinterpreted(served, piped):
    """Mixing the two transports must fail loudly.

    Silently serving HTTP (or silently dropping to stdio) would leave the caller
    running a transport it did not ask for, which is unreadable from the outside.
    """
    with pytest.raises(SystemExit) as excinfo:
        server_mod.main(["--serve", "--json-events"])
    assert excinfo.value.code == 2
    assert served == []
    assert piped == []


def test_argv_defaults_to_the_process_command_line(served, piped, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["gaia-agent", "--json-events"])
    server_mod.main()
    assert piped == [["--json-events"]]
    assert served == []


def test_the_stdio_exit_code_is_the_binarys_exit_code(monkeypatch):
    monkeypatch.setattr(stdio_mod, "main", lambda argv=None: 1)
    assert server_mod.main(["--json-events"]) == 1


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


def test_the_stdio_branch_takes_console_logging_off_stdout(monkeypatch, piped):
    """A log line written while the stdio graph imports would corrupt the wire."""
    calls = []
    import gaia.logger

    # Patched at the SOURCE module: gaiapy.entry imports this inside the
    # stdio branch (so the HTTP branch never pays for it), and a patch on the
    # importing module would silently miss a function-scope import.
    monkeypatch.setattr(
        gaia.logger, "route_console_logging_to_stderr", lambda: calls.append(1)
    )
    server_mod.main(["--json-events"])
    assert calls == [1]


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
    ``gaiapy.server`` imports it at module scope and builds the ASGI app on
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
    for heavy in ("fastapi", "starlette", "uvicorn", "gaiapy.server"):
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

    from gaia_python_runner import RUN_PYTHON_FILE_FLAG

    entry = Path(__file__).resolve().parents[1] / "packaging" / "server.py"
    script = tmp_path / "snippet.py"
    script.write_text(
        "import sys\n"
        "print(__name__, sys.argv[1:], 'gaiapy.server' in sys.modules)\n"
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
def test_print_runs_gaia_p_on_the_python_agent(monkeypatch, served, piped, argv):
    import gaia.cli

    runs = []
    monkeypatch.setattr(gaia.cli, "main", runs.append)
    assert entry_mod.main(list(argv)) == 0
    assert runs == [[*argv, "--harness", "gaiapy"]]
    assert piped == [] and served == []


@pytest.mark.parametrize(
    "frozen, fix",
    [(False, "Update the amd-gaia package"), (True, "Update GAIA")],
)
def test_print_needs_an_amd_gaia_that_knows_harness(
    monkeypatch, capsys, piped, frozen, fix
):
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a: None if name == "gaia.harness_cli" else real(name, *a),
    )
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    assert entry_mod.main(["-p", "hi"]) == 1
    err = capsys.readouterr().err
    assert fix in err
    assert ("amd-gaia package" in err) is not frozen
    assert piped == []


def test_a_python_command_line_runs_as_python_not_as_the_agent(served, piped):
    """gaiacpp names `gaia-agent` as its tool host's Python: `-I -X utf8 -m <module>` runs it."""
    code = entry_mod.main(["-u", "-c", "raise SystemExit(7)"])

    assert code == 7
    assert served == [] and piped == []


def _checkout_paths():
    """This checkout's gaia, gaiapy and runner, as the parent process found them."""
    import gaiapy

    import gaia
    import gaia_python_runner

    return [
        os.path.dirname(os.path.dirname(gaia.__file__)),
        os.path.dirname(os.path.dirname(gaiapy.__file__)),
        os.path.dirname(gaia_python_runner.__file__),
    ]


def test_the_installed_script_serves_gaiacpps_tool_host():
    """The console script answers MCP's initialize as gaiacpp's tool host."""
    import json
    import subprocess

    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            # Imported first: -I then drops PYTHONPATH, which is how this checkout is found.
            "import sys, gaia.toolhost, gaia_python_runner; "
            "from gaiapy.entry import main; sys.exit(main())",
            "-I",
            "-X",
            "utf8",
            "-m",
            "gaia.toolhost",
            "--builtin",
            "app_help",
        ],
        input="".join(json.dumps(r) + "\n" for r in requests),
        capture_output=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONPATH": os.pathsep.join(_checkout_paths())},
        timeout=120,
        check=False,
    )
    replies = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    tools = [t["name"] for t in replies[-1]["result"]["tools"]]
    assert result.returncode == 0, result.stderr
    assert tools == ["app_help"]
