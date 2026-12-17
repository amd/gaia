# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""util/check_workflow_ancestor_skip.py: a job with `needs:` and a custom `if:`
but no status function is silently skipped when any ancestor skips (#3929, #3948).

Most tests write workflows to a tmp dir; the last ones run the check against the
REAL .github/workflows/ and through util/lint.py, where it now blocks.
"""

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import check_workflow_ancestor_skip as cwas  # noqa: E402
import lint  # noqa: E402


@pytest.fixture
def workflow_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(cwas, "WORKFLOW_DIR", tmp_path)
    return tmp_path


def _job_if(
    workflow_dir: Path,
    condition: str,
    name: str = "w.yml",
    needs_line: str = "    needs: a\n",
) -> int:
    body = (
        "on: push\n"
        "jobs:\n"
        "  a:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps: [{run: 'true'}]\n"
        "  b:\n"
        f"{needs_line}"
        f"    if: {condition}\n"
        "    runs-on: ubuntu-latest\n"
        "    steps: [{run: 'true'}]\n"
    )
    (workflow_dir / name).write_text(body, encoding="utf-8")
    return cwas.run_check()


@pytest.mark.parametrize(
    "condition",
    [
        "needs.a.outputs.go == 'true'",
        "needs.a.result == 'success'",
        "${{ needs.a.outputs.go == 'true' }}",
        # A status-function name inside a string literal is not a call.
        "needs.a.outputs.mode == 'always()'",
        "contains(needs.a.outputs.list, 'cancelled()')",
        "needs.a.outputs.x == 'it''s always()'",
        # Lookalike identifiers are not status functions.
        "needs.a.outputs.always_run == 'true'",
        "needs.a.outputs.success == 'true'",
        # No needs. reference at all: the job has `needs:`, so GitHub still
        # implicitly ANDs success() and a skipped ancestor silently skips it.
        "github.event_name == 'workflow_dispatch' && inputs.deploy",
        "startsWith(github.ref, 'refs/tags/v')",
        "github.event_name != 'pull_request' || github.event.pull_request.draft == false",
        "github.repository == 'amd/gaia'",
        # `needs.` only inside a string literal is not a reference, and the
        # condition still carries no status function.
        "github.ref_name == 'needs.a'",
        # A status-function name inside a string literal is not a call.
        "contains(github.ref, 'always()')",
    ],
)
def test_flags_needs_without_a_status_call(workflow_dir, condition, capsys):
    assert _job_if(workflow_dir, f'"{condition}"') == 1
    assert "job `b`" in capsys.readouterr().err


def test_error_message_covers_every_need_and_the_whole_chain(workflow_dir, capsys):
    assert _job_if(workflow_dir, "\"github.event_name == 'push'\"") == 1
    err = capsys.readouterr().err
    # One result check per needed job, not just one parent.
    assert "check per job in `needs:`" in err
    # A parent that itself bypasses implicit success() breaks the chain
    # implication, so required ancestors need their own guards.
    assert "also guard every ancestor whose success is required here" in err
    assert "acknowledge the loosening explicitly" in err
    # Both fix shapes stay in the message.
    assert "`!cancelled() &&`" in err
    assert "`always() &&`" in err


@pytest.mark.parametrize(
    "condition",
    [
        "!cancelled() && needs.a.outputs.go == 'true'",
        "always() && needs.a.result != 'failure'",
        "success() && needs.a.outputs.go == 'true'",
        "failure() || needs.a.result == 'failure'",
        "${{ !cancelled() && needs.a.result == 'success' }}",
        # Explicit status function, even with no needs. reference.
        "!cancelled() && github.event_name == 'workflow_dispatch'",
        "success() && startsWith(github.ref, 'refs/tags/v')",
        "always() && github.repository == 'amd/gaia'",
    ],
)
def test_accepts(workflow_dir, condition):
    assert _job_if(workflow_dir, f'"{condition}"') == 0


@pytest.mark.parametrize(
    "condition",
    [
        "github.repository == 'amd/gaia'",
        "startsWith(github.ref, 'refs/tags/v')",
        "github.event_name != 'pull_request' || github.event.pull_request.draft == false",
    ],
)
def test_accepts_custom_if_on_a_job_without_needs(workflow_dir, condition):
    # No `needs:` means no ancestor can skip, so the implicit success() AND
    # cannot silently drop this job.
    assert _job_if(workflow_dir, f'"{condition}"', needs_line="") == 0


def test_needs_given_as_a_list_is_examined(workflow_dir):
    flagged = "\"github.event_name == 'push'\""
    assert _job_if(workflow_dir, flagged, needs_line="    needs: [a]\n") == 1
    assert (
        _job_if(
            workflow_dir,
            "\"always() && github.ref_name == 'main'\"",
            needs_line="    needs: [a]\n",
        )
        == 0
    )


def test_non_string_and_missing_if_are_ignored(workflow_dir):
    (workflow_dir / "w.yml").write_text(
        "on: push\njobs:\n  a: {runs-on: x, if: true}\n  b: {runs-on: x}\n",
        encoding="utf-8",
    )
    assert cwas.run_check() == 0


def test_unparseable_workflow_fails(workflow_dir):
    (workflow_dir / "bad.yml").write_text("jobs: [\n", encoding="utf-8")
    assert cwas.run_check() == 1


def test_every_offending_file_is_reported(workflow_dir, capsys):
    _job_if(workflow_dir, "needs.a.result == 'success'", "one.yml")
    assert _job_if(workflow_dir, "needs.a.result == 'success'", "two.yml") == 1
    err = capsys.readouterr().err
    assert "one.yml" in err and "two.yml" in err


def test_real_workflows_are_clean():
    assert cwas.run_check() == 0


def test_lint_blocks_on_a_finding(workflow_dir):
    _job_if(workflow_dir, "needs.a.result == 'success'")
    result = lint.check_workflow_ancestor_skip()
    assert result.passed is False
    assert result.is_warning is False


def test_lint_blocks_on_a_needs_job_with_no_needs_reference(workflow_dir):
    _job_if(workflow_dir, "github.event_name == 'workflow_dispatch' && inputs.deploy")
    result = lint.check_workflow_ancestor_skip()
    assert result.passed is False
    assert result.is_warning is False


def test_lint_passes_clean_workflows(workflow_dir):
    _job_if(workflow_dir, "\"!cancelled() && needs.a.result == 'success'\"")
    result = lint.check_workflow_ancestor_skip()
    assert (result.passed, result.is_warning) == (True, False)
