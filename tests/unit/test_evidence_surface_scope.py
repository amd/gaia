# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The evidence stage must cover the C++ agent and the terminal app (#10789).

Before this, ``claude-run.yml``'s "Detect testable surface" counted only
``src/gaia/`` and ``hub/agents/``, so a PR changing only ``cpp/`` or ``tui/``
skipped evidence and the review log said "No runnable source changed
(docs/tests/CI only)". These tests run the surface steps' real scripts, pin the
C++/Go build steps to the commands ``build_cpp.yml`` / ``build_tui.yml`` already
use, and keep those builds in their own job: no secrets, a read-only token, and
the only job that reaches the Go module proxy.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
WORKFLOW = WORKFLOWS / "claude-run.yml"
SURFACE = "surface"
TREES = "trees"
NATIVE_JOB = "native-build"
GO_HOSTS = ("proxy.golang.org", "sum.golang.org")
NATIVE_STEP_IDS = (
    "cpp_deps",
    "cpp_configure",
    "cpp_build",
    "cpp_test",
    "tui_setup",
    "tui_build",
    "tui_test",
)


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def workflow() -> dict:
    return _load(WORKFLOW)


@pytest.fixture(scope="module")
def steps(workflow) -> list[dict]:
    return workflow["jobs"]["run"]["steps"]


@pytest.fixture(scope="module")
def native(workflow) -> list[dict]:
    return workflow["jobs"][NATIVE_JOB]["steps"]


def _step(steps: list[dict], step_id: str) -> dict:
    for step in steps:
        if step.get("id") == step_id:
            return step
    raise AssertionError(f"claude-run.yml has no step {step_id!r}")


def _job_steps(path: Path, job: str) -> list[dict]:
    return _load(path)["jobs"][job]["steps"]


def _run_text(steps: list[dict]) -> str:
    return "\n".join(str(step.get("run", "")) for step in steps)


def _step_outputs(
    steps: list[dict], step_id: str, tmp_path: Path, changed: dict[str, str]
) -> dict:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash not available")
    (tmp_path / "pr-files.txt").write_text(
        "".join(f"{status}\t{path}\n" for path, status in changed.items()),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    res = subprocess.run(
        [bash, "-c", _step(steps, step_id)["run"]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_OUTPUT": str(out)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    return dict(
        line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines()
    )


@pytest.mark.parametrize(
    "changed, testable, cpp, tui",
    [
        ({"cpp/agents/gaiacpp/main.cpp": "M"}, "true", "true", "false"),
        ({"tui/internal/ui/chat/model.go": "M"}, "true", "false", "true"),
        (
            {"cpp/src/core.cpp": "A", "tui/cmd/gaia/main.go": "M"},
            "true",
            "true",
            "true",
        ),
        ({"src/gaia/cli.py": "M"}, "true", "false", "false"),
        ({"docs/guides/tui.mdx": "M"}, "false", "false", "false"),
        ({"cpp/tests/core_test.cpp": "M"}, "false", "false", "false"),
        ({"tui/internal/ui/chat/model_test.go": "M"}, "false", "false", "false"),
    ],
)
def test_the_surface_steps_count_cpp_and_tui_as_runnable(
    steps, native, tmp_path, changed, testable, cpp, tui
):
    surface = _step_outputs(steps, SURFACE, tmp_path, changed)
    assert surface.get("testable") == testable
    trees = _step_outputs(native, TREES, tmp_path, changed)
    expected_native = "true" if "true" in (cpp, tui) else "false"
    assert (trees.get("cpp"), trees.get("tui"), trees.get("native")) == (
        cpp,
        tui,
        expected_native,
    )


def test_cpp_evidence_reuses_the_build_cpp_steps(native):
    evidence = _run_text(
        [s for s in native if "trees.outputs.cpp" in str(s.get("if", ""))]
    )
    source = _run_text(_job_steps(WORKFLOWS / "build_cpp.yml", "build-and-test"))
    for command in (
        "sudo apt-get install -y libssl-dev",
        "cmake -B cpp/build -S cpp -DCMAKE_BUILD_TYPE=Release -DGAIA_BUILD_INTEGRATION_TESTS=OFF",
        "cmake --build cpp/build --config Release --parallel 4",
        "ctest --test-dir cpp/build -C Release --output-on-failure",
    ):
        assert command in evidence, f"claude-run.yml no longer runs: {command}"
        assert (
            command in source
        ), f"build_cpp.yml changed; update the evidence lane: {command}"


def test_tui_evidence_reuses_the_build_tui_steps(native):
    evidence = _run_text(
        [s for s in native if "trees.outputs.tui" in str(s.get("if", ""))]
    )
    test_job = _job_steps(WORKFLOWS / "build_tui.yml", "test")
    source = _run_text(test_job)
    for command in ("go test ./... -v -count=1 -race -timeout=15m", "go vet ./..."):
        assert command in evidence, f"claude-run.yml no longer runs: {command}"
        assert (
            command in source
        ), f"build_tui.yml changed; update the evidence lane: {command}"
    release = _run_text(_job_steps(WORKFLOWS / "build_tui.yml", "build"))
    assert "./cmd/gaia" in evidence and "./cmd/gaia" in release
    # pull_request_target scope: a PR must not seed cache entries that main restores.
    assert _step(native, "tui_setup")["with"].get("cache") is False


def test_the_native_builds_are_gated_to_same_repo_evidence_runs(workflow, native):
    job = workflow["jobs"][NATIVE_JOB]
    assert "inputs.generate_evidence" in job["if"]
    assert "github.event_name == 'pull_request_target'" in job["if"]
    assert "github.event.pull_request.head.repo.fork == false" in job["if"]
    assert "github.event.pull_request.head.repo.fork == false" in str(
        _step(native, "files")["if"]
    )
    for step_id in NATIVE_STEP_IDS:
        assert "steps.trees.outputs." in _step(native, step_id)["if"], step_id
        assert _step(native, step_id).get("continue-on-error") is True, step_id


def test_the_native_builds_hold_no_secrets(workflow, native):
    job = workflow["jobs"][NATIVE_JOB]
    assert job["permissions"] == {"contents": "read"}
    assert "secrets." not in yaml.safe_dump(job)
    checkout = next(
        s for s in native if str(s.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout["with"]["persist-credentials"] is False


def test_the_token_holding_job_builds_no_native_code(steps):
    assert not {s.get("id") for s in steps} & set(NATIVE_STEP_IDS)
    text = _run_text(steps)
    for command in ("cmake ", "ctest ", "go build", "go test"):
        assert command not in text, command
    assert not any(
        str(s.get("uses", "")).startswith("actions/setup-go@") for s in steps
    )


@pytest.mark.parametrize(
    "file, job",
    [
        ("claude-run.yml", "run"),
        ("claude.yml", "auto-fix"),
        ("claude-auth-canary.yml", "canary"),
    ],
)
def test_only_the_native_build_reaches_the_go_proxy(file, job):
    endpoints = _job_steps(WORKFLOWS / file, job)[0]["with"]["allowed-endpoints"]
    assert not any(host in endpoints for host in GO_HOSTS), f"{file}:{job}"


def test_the_native_build_allowlists_the_go_proxy(native):
    endpoints = native[0]["with"]["allowed-endpoints"]
    assert all(host in endpoints for host in GO_HOSTS)


def test_the_run_job_fetches_the_native_builds(workflow, steps):
    run = workflow["jobs"]["run"]
    assert run["needs"] == NATIVE_JOB
    assert run["if"] == "${{ !cancelled() }}"
    fetch = _step(steps, "native_fetch")
    assert "needs.native-build.outputs.uploaded == 'true'" in fetch["if"]
    assert fetch["with"]["name"] == "native-evidence"
    upload = _step(workflow["jobs"][NATIVE_JOB]["steps"], "upload")
    assert upload["with"]["name"] == "native-evidence"
