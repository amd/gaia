# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Every use of ``sys.executable`` in GAIA works in the frozen app, or says why not.

There it is ``gaia`` itself, not Python: only ``-m <GAIA module>`` and ``-c``
run (``gaia.frozen.dispatch``). A script path or another package's module
starts from source and fails only in the packaged app.
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

import gaia
from gaia import frozen

SRC = Path(gaia.__file__).resolve().parent

NOT_STARTED = "compared or used as a path; nothing is started with it"
SOURCE_ONLY = "checks for the frozen app first and takes another way there"
NEEDS_PYTHON = "needs a real Python; in the frozen app it fails and says so"

#: ``file::function`` of each use that is not a form the frozen app runs.
REVIEWED = {
    "agents/install_hints.py::pip_install_hint": SOURCE_ONLY,
    "agents/install_hints.py::resolve_pip_frontend": SOURCE_ONLY,
    "audio/media_url.py::_command": SOURCE_ONLY,
    "browser/dev_servers.py::static_spec": SOURCE_ONLY,
    "browser/errors.py::_install_chromium_command": SOURCE_ONLY,
    "cli_agent.py::cmd_version": NEEDS_PYTHON,
    "computer/app_worker.py::_from_harness": NOT_STARTED,
    "computer/providers/windows/apps.py::_protected": NOT_STARTED,
    "daemon/instance.py::runs_replaced_install": NOT_STARTED,
    "daemon/sidecars/fetch.py::installer_placed_flagship": NOT_STARTED,
    "daemon/sidecars/fetch.py::native_flagship_candidates": NOT_STARTED,
    "daemon/sidecars/manager.py::_own_gaia_cli": "locates the GAIA command for --desktop-app-worker",
    "daemon/sidecars/native_launch.py::helper_env": SOURCE_ONLY,
    "developer_mode.py::interpreter": SOURCE_ONLY,
    "engineering/coder.py::gaia_command": SOURCE_ONLY,
    "engineering/service.py::connection": SOURCE_ONLY,
    "env.py::expose_shipped_gaia": NOT_STARTED,
    "gaiacpp_client/agent.py::session": SOURCE_ONLY,
    "harness_cli.py::_is_this_program": NOT_STARTED,
    "hub/installer.py::_pip_frontends": SOURCE_ONLY,
    "hub/packager.py::pack": NEEDS_PYTHON,
    "hub/publisher.py::_publish_pypi": NEEDS_PYTHON,
    "installer/uninstall_command.py::_is_running_from_venv": NOT_STARTED,
    "messaging/discord/adapter.py::_gaia_launcher": SOURCE_ONLY,
    "sidecar/bundle_freshness.py::_unpacked_bundle": NOT_STARTED,
    "workspace_command.py::_run": NOT_STARTED,
}

#: Benchmarks for a source checkout, and the desktop app's own JavaScript tree.
SKIPPED = {"eval", "apps"}


def _is_sys_executable(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "executable"
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _runs_frozen(argv: ast.AST) -> bool:
    """``[sys.executable, "-c", ...]``, or ``-m`` with a module the frozen app runs."""
    if not isinstance(argv, (ast.List, ast.Tuple)) or not argv.elts:
        return False
    words = [getattr(e, "value", None) for e in argv.elts[1:3]]
    if not _is_sys_executable(argv.elts[0]) or len(words) < 2:
        return False
    if words[0] == "-c":
        return True
    return (
        words[0] == "-m"
        and isinstance(words[1], str)
        and frozen._runs_here(words[1])
        and importlib.util.find_spec(words[1]) is not None
    )


def unmapped(source: str, name: str) -> set[str]:
    """``name::function`` of each ``sys.executable`` that isn't a frozen-safe start."""
    found = set()

    def visit(node: ast.AST, where: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            where = node.name
        if isinstance(node, ast.JoinedStr):
            return  # text for a person
        if _is_sys_executable(node):
            found.add(f"{name}::{where}")
        skip = node.elts[0] if _runs_frozen(node) else None
        for child in ast.iter_child_nodes(node):
            if child is not skip:
                visit(child, where)

    visit(ast.parse(source), "<module>")
    return found


def test_every_use_works_in_the_frozen_app_or_is_reviewed():
    found = set()
    for entry in SRC.iterdir():
        if entry.name in SKIPPED:
            continue
        for path in entry.rglob("*.py") if entry.is_dir() else [entry]:
            source = path.read_bytes()
            if path.suffix == ".py" and b"sys.executable" in source:
                name = path.relative_to(SRC).as_posix()
                found |= unmapped(source.decode("utf-8"), name)
    new = sorted(found - set(REVIEWED))
    assert not new, (
        f"{new}: "
        "sys.executable is `gaia` itself in the desktop app, which runs only "
        "`-m gaia.<module>` and `-c`. Use one of those, or test the call in the "
        "packaged app and add it to REVIEWED with the reason."
    )
    gone = sorted(set(REVIEWED) - found)
    assert not gone, f"{gone}: no longer there; drop them from REVIEWED"


@pytest.mark.parametrize(
    "argv",
    [
        '[sys.executable, "-I", script]',
        "[sys.executable, script]",
        '[sys.executable, "-m", "pip", "install"]',
        '[sys.executable, "-m", "gaia.no_such_module"]',
        '[sys.executable, "-m", module]',
        "python",
    ],
)
def test_a_start_the_frozen_app_cannot_run_is_found(argv):
    source = f"import sys\npython = sys.executable\ndef start(): run({argv})\n"
    expected = {"x.py::<module>"} | (set() if argv == "python" else {"x.py::start"})
    assert unmapped(source, "x.py") == expected


def test_the_forms_the_frozen_app_runs_pass():
    source = (
        'import sys\nrun([sys.executable, "-m", "gaia.daemon"])\n'
        'run([sys.executable, "-c", code])\n'
        'run((sys.executable, "-m", "uvicorn", "x:app"))\n'
    )
    assert unmapped(source, "x.py") == set()
