# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The frozen compatibility launcher must use the native sidecar."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, call

import pytest

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"
_spec = importlib.util.spec_from_file_location(
    "gaia_native_smoke", PACKAGING / "smoke_test.py"
)
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)


@pytest.mark.parametrize("ready", [False, True])
def test_native_routes_need_auth_and_validate_queries(monkeypatch, ready):
    request = Mock(
        side_effect=[
            (401, {}),
            (200 if ready else 503, {"ready": ready, "model": {}, "lemonade": {}}),
            (422, {"detail": "query must be a non-empty string"}),
        ]
    )
    monkeypatch.setattr(smoke, "_api_request", request)
    assert smoke.check_native_routes("secret")
    assert request.call_args_list == [
        call("/v1/gaia/init"),
        call("/v1/gaia/init", "secret"),
        call("/v1/gaia/query", "secret", b"{}"),
    ]


@pytest.mark.parametrize(
    "responses",
    [
        [(200, {})],
        [(401, {}), (503, {"detail": "down"})],
        [(401, {}), (200, {"ready": True, "model": {}, "lemonade": {}}), (404, {})],
    ],
)
def test_missing_protection_or_broken_routes_fail(monkeypatch, responses):
    monkeypatch.setattr(smoke, "_api_request", Mock(side_effect=responses))
    assert not smoke.check_native_routes("secret")


def test_status_followed_by_a_crash_fails():
    code = """import sys
print('{"type": "status"}', flush=True)
sys.stdin.read()
sys.exit(3)
"""
    assert not smoke.check_stdio_handshake(Path(sys.executable), ["-c", code])


@pytest.mark.parametrize("http", [False, True])
def test_frozen_entry_routes_claude_only_to_native_stdio(tmp_path, http):
    script = """import os, runpy, sys
from gaia import harness_cli
sys.modules["gaiapy.server"] = None
def launch(argv):
    assert argv == ["gaiacpp-test", "--stdio", "--use-claude"]
    raise SystemExit(41)
harness_cli.resolve_gaiacpp = lambda: "gaiacpp-test"
harness_cli.run_program = launch
os.execve = lambda executable, argv, env: launch(argv)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
    env = dict(os.environ, GAIA_HOME=str(tmp_path))
    env["PYTHONPATH"] = os.pathsep.join(
        [str(PACKAGING.parent), str(PACKAGING.parents[4] / "src")]
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(PACKAGING / "server.py"),
            *(["--serve"] if http else []),
            "--use-claude",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    if http:
        assert result.returncode == 2, result.stderr
        assert "--use-claude" in result.stderr
    else:
        assert result.returncode == 41, result.stderr
