# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Outcome tasks must run on the same resolved model as the eval lanes (#10616).

A dispatched run used to score its scenario lanes on the requested model but
its outcome tasks on a pinned Qwen4, mixing two models in one run. The outcomes
job now takes TASK_MODEL from the lanes job's resolved agent_model output, so
the pair cannot drift: dispatch input wins, else halo_model in ci_tiers.json.
"""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "eval_flagship.yml"


def _jobs():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def test_outcomes_use_the_lanes_resolved_model():
    jobs = _jobs()
    assert "agent_model" in jobs["lanes"]["outputs"]
    task_model = jobs["flagship-tasks"]["env"]["TASK_MODEL"]
    assert task_model == "${{ needs.lanes.outputs.agent_model }}"


def test_outcomes_model_is_not_pinned_to_one_model():
    task_model = _jobs()["flagship-tasks"]["env"]["TASK_MODEL"]
    assert "Qwen4-35B-A3B-GGUF" not in task_model
