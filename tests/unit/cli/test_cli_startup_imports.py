# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia` starts without the libraries only some commands need.

`gaia -p` is a thin wrapper around gaiacpp, so every module it imports first is
time the user waits. Each case runs a fresh interpreter and checks
``sys.modules``, never seconds, so a busy runner can't fail it.
"""

import json
import os
import subprocess
import sys

import pytest

HTTP_AND_UI = ["httpx", "httpx2", "httpcore", "openai", "rich", "asyncio"]
HEAVY = [
    *HTTP_AND_UI,
    "requests",
    "psutil",
    "watchdog",
    "gaia.agents.base",
    "gaia.llm.lemonade_client",
    "gaia.skills",
]

#: Runs `gaia` with its arguments, with a stand-in for starting gaiacpp and the
#: model server, then reports the exit code and which watched modules loaded.
_CHILD = """
import json, sys
from pathlib import Path
from gaia import harness_cli, print_mode
harness_cli.resolve_gaiacpp = lambda: Path("gaiacpp")
harness_cli.run_program = lambda argv: 0
print_mode._start_server = lambda *a, **k: None
from gaia.cli import main
watched = json.loads(sys.argv.pop(1))
code = 0
try:
    main()
except SystemExit as e:
    code = e.code
print("\\nRESULT " + json.dumps([code, [m for m in watched if m in sys.modules]]))
"""


def _run(code, *args, tmp_path):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    for name in ("GAIA_HOME", "HOME", "USERPROFILE"):
        env[name] = str(tmp_path)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    for name in ("GAIA_MODEL_ID", "GAIA_BASE_URL", "LEMONADE_BASE_URL"):
        env.pop(name, None)
    done = subprocess.run(
        [sys.executable, "-c", code, *args],
        env=env,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    lines = [ln for ln in done.stdout.splitlines() if ln.startswith("RESULT ")]
    assert lines, done.stdout + done.stderr
    return json.loads(lines[-1][len("RESULT ") :])


@pytest.mark.parametrize(
    "argv, exit_code",
    [
        (["--version"], 0),
        (["-h"], 0),
        (["-p", ""], 1),
        (["-p", "hi", "--no-such-flag"], 2),
        (["-p", "hi", "--provider", "openai"], 0),
        (["--cli"], 0),
        (["-p", "hi", "--harness", "gaiapy", "--provider", "openai"], 0),
        (["--cli", "--harness", "gaiapy"], 0),
    ],
    ids=[
        "version",
        "help",
        "empty-prompt",
        "wrong-flag",
        "print",
        "cli",
        "old-p",
        "old-cli",
    ],
)
def test_entry_point_loads_no_heavy_module(argv, exit_code, tmp_path):
    code, loaded = _run(_CHILD, json.dumps(HEAVY), *argv, tmp_path=tmp_path)
    assert (code, loaded) == (exit_code, [])


def test_starting_the_model_server_loads_no_second_http_library(tmp_path):
    """What a normal `gaia -p` adds: the Lemonade client, over requests alone."""
    child = (
        "import json, sys\n"
        "import gaia.llm.lemonade_manager, gaia.llm.lemonade_service\n"
        "print('RESULT ' + json.dumps([m for m in json.loads(sys.argv[1])"
        " if m in sys.modules]))"
    )
    loaded = _run(child, json.dumps(HTTP_AND_UI), tmp_path=tmp_path)
    assert loaded == []


def test_help_is_the_same_when_the_skill_parser_is_deferred():
    from gaia.cli import build_parser

    assert build_parser(["-h"]).format_help() == build_parser().format_help()


def test_skill_command_gets_its_full_parser():
    from gaia.cli import build_parser

    argv = ["skill", "list", "--json"]
    args = build_parser(argv).parse_args(argv)
    assert (args.action, args.skill_action, args.as_json) == ("skill", "list", True)
