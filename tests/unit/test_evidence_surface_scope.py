# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The evidence stage must cover the C++ agent and the terminal app (#10789).

Before this, ``claude-run.yml``'s "Detect testable surface" counted only
``src/gaia/`` and ``hub/agents/``, so a PR changing only ``cpp/`` or ``tui/``
skipped evidence and the review log said "No runnable source changed
(docs/tests/CI only)". These tests run the surface step's real script and pin
the C++/Go build steps to the commands ``build_cpp.yml`` / ``build_tui.yml``
already use, so the evidence lane cannot drift from the real recipes.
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


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def steps() -> list[dict]:
    return _load(WORKFLOW)["jobs"]["run"]["steps"]


def _step(steps: list[dict], step_id: str) -> dict:
    for step in steps:
        if step.get("id") == step_id:
            return step
    raise AssertionError(f"claude-run.yml has no step {step_id!r}")


def _job_steps(path: Path, job: str) -> list[dict]:
    return _load(path)["jobs"][job]["steps"]


def _run_text(steps: list[dict]) -> str:
    return "\n".join(str(step.get("run", "")) for step in steps)


def _surface_outputs(
    steps: list[dict], tmp_path: Path, changed: dict[str, str]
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
        [bash, "-c", _step(steps, SURFACE)["run"]],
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
def test_the_surface_step_counts_cpp_and_tui_as_runnable(
    steps, tmp_path, changed, testable, cpp, tui
):
    outputs = _surface_outputs(steps, tmp_path, changed)
    assert (outputs.get("testable"), outputs.get("cpp"), outputs.get("tui")) == (
        testable,
        cpp,
        tui,
    )


def test_cpp_evidence_reuses_the_build_cpp_steps(steps):
    evidence = _run_text(
        [s for s in steps if "surface.outputs.cpp" in str(s.get("if", ""))]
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


def test_tui_evidence_reuses_the_build_tui_steps(steps):
    evidence = _run_text(
        [s for s in steps if "surface.outputs.tui" in str(s.get("if", ""))]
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
    assert _step(steps, "tui_setup")["with"].get("cache") is False


def test_the_evidence_builds_are_gated_like_the_rest_of_the_stage(steps):
    surface = _step(steps, SURFACE)
    assert "github.event.pull_request.head.repo.fork == false" in surface["if"]
    for step_id in (
        "cpp_deps",
        "cpp_configure",
        "cpp_build",
        "cpp_test",
        "tui_setup",
        "tui_build",
        "tui_test",
    ):
        assert (
            "steps.surface.outputs.testable == 'true'" in _step(steps, step_id)["if"]
        ), step_id
