# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The scenario authoring guide's YAML must be accepted by the eval runner."""

import re
from pathlib import Path

import pytest
import yaml

from gaia.eval.runner import SCENARIOS_DIR, validate_scenario

GUIDE = Path(__file__).resolve().parents[3] / "docs" / "guides" / "eval-scenarios.mdx"
GUIDE_TEXT = GUIDE.read_text(encoding="utf-8")


def _guide_scenarios() -> dict:
    blocks = re.findall(r"^```yaml\n(.*?)^```", GUIDE_TEXT, re.DOTALL | re.MULTILINE)
    parsed = [yaml.safe_load(block) for block in blocks]
    return {data["id"]: data for data in parsed}


GUIDE_SCENARIOS = _guide_scenarios()


def _shipped_scenarios() -> dict:
    scenarios = {}
    for path in SCENARIOS_DIR.rglob("*.yaml"):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        scenarios[data["id"]] = data
    return scenarios


def test_guide_has_every_example():
    assert set(GUIDE_SCENARIOS) == {
        "my_custom_scenario",
        "budget_threshold_check",
        "simple_factual_rag",
        "cross_turn_file_recall",
        "honest_limitation",
        "empty_file",
        "smart_discovery",
    }


@pytest.mark.parametrize("scenario_id", sorted(GUIDE_SCENARIOS))
def test_guide_example_validates(scenario_id):
    validate_scenario(GUIDE, GUIDE_SCENARIOS[scenario_id])


def test_real_examples_use_the_shipped_persona():
    shipped = _shipped_scenarios()
    real = set(GUIDE_SCENARIOS) & set(shipped)
    assert len(real) == 5
    for scenario_id in real:
        assert (
            GUIDE_SCENARIOS[scenario_id]["persona"] == shipped[scenario_id]["persona"]
        ), scenario_id


def test_field_table_covers_required_and_setup_fields():
    documented = set(re.findall(r"^\| `([\w.]+)` \|", GUIDE_TEXT, re.MULTILINE))
    used = {
        f"setup.{key}"
        for data in _shipped_scenarios().values()
        for key in data["setup"]
    }
    required = {"id", "category", "persona", "turns", "objective", "tags"}
    assert not (used | required) - documented
