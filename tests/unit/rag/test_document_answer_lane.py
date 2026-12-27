# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Keep the real document checks on jobs that supply all of their dependencies."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def _workflow(name):
    path = ROOT / ".github" / "workflows" / name
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


@pytest.mark.parametrize("trigger", ["push", "pull_request"])
def test_rag_lane_runs_the_sdk_checks_with_the_model_it_installs(trigger):
    workflow = _workflow("test_rag.yml")
    job = workflow["jobs"]["test-rag-integration"]
    script = "\n".join(step.get("run", "") for step in job["steps"])
    commands = [line for line in script.splitlines() if "python -m pytest" in line]
    for name in ("test_pptx_rag_e2e", "test_rag_document_answers"):
        test = f"tests/integration/{name}.py"
        assert test in workflow["on"][trigger]["paths"]
        assert any(test in line for line in commands)
    assert not any("test_chat_rag_pdf_chat_e2e" in line for line in commands)
    for path in (
        "tests/integration/test_chat_rag_pdf_chat_e2e.py",
        ".github/workflows/eval_flagship.yml",
    ):
        assert path in workflow["on"][trigger]["paths"]
    assert job["env"]["GAIA_REQUIRE_LEMONADE"] == "1"
    assert "tests/ci_lemonade_check.py --model $env:GAIA_RAG_TEST_MODEL" in script
    assert job["env"]["GAIA_RAG_TEST_MODEL"]
    assert (
        "github.event.pull_request.head.repo.full_name == github.repository"
        in job["if"]
    )


def test_document_cli_runs_on_the_native_build_before_its_server_stops():
    job = _workflow("eval_flagship.yml")["jobs"]["flagship-tasks"]
    steps = job["steps"]
    tests = [
        i
        for i, step in enumerate(steps)
        if "tests/integration/test_chat_rag_pdf_chat_e2e.py" in step.get("run", "")
    ]
    assert len(tests) == 1
    i = tests[0]
    limits = sum(int(step.get("timeout-minutes", 0)) for step in steps)
    assert int(job["timeout-minutes"]) >= limits + 10  # Reserve time for setup.
    assert any(step.get("id") == "task_model" for step in steps[:i])
    assert any(step.get("name") == "Measure dynamic tool loading" for step in steps[:i])
    condition = steps[i]["if"]
    assert "!cancelled()" in condition
    for dependency in ("native", "task_model"):
        assert f"steps.{dependency}.outcome == 'success'" in condition
    assert any(
        step.get("uses") == "./.github/actions/load-eval-gaiacpp" for step in steps[:i]
    )
    assert any("embedded stop" in step.get("run", "") for step in steps[i + 1 :])
    run = steps[i]["run"]
    assert (
        run.index("env.ps1")
        < run.index("$env:GAIA_LEMONADE_EMBEDDED = $null")
        < run.index("& $env:VENV_PY -m pytest")
    )
    assert steps[i]["env"]["GAIA_REQUIRE_LEMONADE"] == "1"
    assert steps[i]["env"]["GAIA_RAG_TEST_MODEL"] == "${{ env.TASK_MODEL }}"
