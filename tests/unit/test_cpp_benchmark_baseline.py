# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The C++ binary-size gate must always find main's last sizes.

GitHub evicts caches once a repository passes 10 GB, so the baseline is a run
artifact from a push to this repository's main. With no retained artifact,
the size job measures the PR's base commit in its own checkout.
"""

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).parents[2] / ".github" / "workflows"


def _load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def steps():
    return _load("benchmark_cpp.yml")["jobs"]["benchmark"]["steps"]


def _index(steps, name):
    return next(i for i, s in enumerate(steps) if s.get("name") == name)


def test_the_baseline_is_not_kept_in_the_actions_cache(steps):
    cached = [
        s["with"]["path"]
        for s in steps
        if str(s.get("uses", "")).startswith("actions/cache")
    ]
    assert cached == ["cpp/build-bench/_deps"]


def test_the_baseline_comes_only_from_this_repositorys_pushes_to_main(steps):
    run = steps[_index(steps, "Fetch main's benchmark baseline")]["run"]
    assert "workflows/build_cpp.yml/runs?branch=main&event=push&" in run
    assert ".head_repository.full_name ==" in run
    # A re-run must not compare a commit with its own earlier attempt.
    assert ".id != $GITHUB_RUN_ID" in run


def test_the_baseline_read_is_the_artifact_main_uploads(steps):
    fetch = _index(steps, "Fetch main's benchmark baseline")
    upload = _index(steps, "Upload benchmark results")
    assert steps[fetch]["env"]["ARTIFACT"] == steps[upload]["with"]["name"]
    assert steps[upload]["if"] == "always()"
    assert steps[upload]["with"]["path"] == "cpp/benchmark-results.json"
    assert fetch < _index(steps, "Compare against baseline") < upload


def test_only_an_empty_artifact_search_measures_the_exact_pr_base(steps):
    fetch = _index(steps, "Fetch main's benchmark baseline")
    checkout = _index(steps, "Check out the PR base for a cold size comparison")
    measure = _index(steps, "Measure binary sizes at the PR base")
    assert fetch < checkout < measure < _index(steps, "Compare against baseline")
    search = steps[fetch]
    assert search["id"] == "baseline"
    assert search["run"].index("exit 0") < search["run"].index('echo "missing=true"')
    for step in (steps[checkout], steps[measure]):
        assert (
            step["if"]
            == "inputs.sizes_only && steps.baseline.outputs.missing == 'true'"
        )
    base = "${{ github.event.pull_request.base.sha }}"
    assert steps[checkout]["with"]["ref"] == base
    assert steps[checkout]["with"]["persist-credentials"] is False
    assert steps[measure]["env"]["BASE_SHA"] == base
    run = steps[measure]["run"]
    assert 'test "$(git -C .benchmark-base rev-parse HEAD)" = "$BASE_SHA"' in run
    assert "rebuild_size_baseline.sh .benchmark-base cpp/benchmark-baseline.json" in run


def test_a_missing_baseline_is_reported_as_not_measured(steps):
    run = steps[_index(steps, "Compare against baseline")]["run"]
    missing = run.split('elif [ "$SIZES_ONLY" = "true" ]; then')[1].split("else")[0]
    assert "::error::Not measured:" in missing and "exit 1" in missing


@pytest.mark.parametrize("job", ["benchmark", "binary-size"])
def test_callers_grant_the_token_artifact_reads(job):
    # A called workflow that asks for more than its caller grants never starts.
    needed = _load("benchmark_cpp.yml")["permissions"]
    assert needed == {"contents": "read", "actions": "read"}
    assert _load("build_cpp.yml")["jobs"][job]["permissions"] == needed
