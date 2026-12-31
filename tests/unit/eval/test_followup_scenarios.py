# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Keep multi-turn evaluation requests and grading aligned with their fixtures."""

import csv
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from gaia.eval.scenario_backend import ALLOW, DENY, approved_tools, decide

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests/fixtures/gaia"
FILES = FIXTURES / "tiers_files_shell"


def _scenario(category, name):
    scenario = ROOT / "eval/scenarios" / category / f"{name}.yaml"
    return yaml.safe_load(scenario.read_text(encoding="utf-8"))


def test_returns_followup_explicitly_resets_the_quarter_filter():
    turns = _scenario("gaia_data", "data_large_csv_2400_rows")["turns"]
    with (FIXTURES / "tiers_documents/csv/transactions_large.csv").open(
        newline="", encoding="utf-8"
    ) as stream:
        rows = list(csv.DictReader(stream))

    # Both counting methods advertised to the judge must select the same rows.
    returns = [row for row in rows if row["category"] == "Returns"]
    assert returns == [row for row in rows if Decimal(row["amount"]) < 0]
    assert {row["date"][:4] for row in rows} == {"2025"}
    q2 = [row for row in rows if "2025-04-01" <= row["date"] < "2025-07-01"]
    net = sum(Decimal(row["amount"]) for row in q2)
    assert turns[2]["ground_truth"]["expected_answer"] == f"${net:,.2f}"
    assert sum(row["category"] == "Returns" for row in q2) != len(returns)

    followup = turns[3]
    for field in ("objective", "user_message"):
        assert "full year" in followup[field].lower()
    assert followup["ground_truth"]["expected_answer"] == str(len(returns))
    assert str(len(returns)) in followup["success_criteria"]


@pytest.mark.parametrize(
    "name,label",
    [
        ("files_bookmark_basic", "eval-projects"),
        ("files_bookmark_navigate_read", "atlas-work"),
    ],
)
def test_bookmark_scenarios_approve_only_bookmark_prompts(name, label):
    scenario = _scenario("gaia_files", name)
    tools = approved_tools(scenario)
    assert tools == ["bookmark"]
    assert decide("bookmark", tools)[0] == ALLOW
    assert decide("bash_execute", tools)[0] == DENY
    add, use, _ = scenario["turns"]
    assert (FILES / "projects").is_dir()
    assert label in add["user_message"]
    assert label in use["user_message"] or label in use["success_criteria"]


def test_atlas_download_approves_only_the_download_and_verifies_saved_content():
    scenario = _scenario("gaia_web", "web_download_file")
    tools = approved_tools(scenario)
    assert tools == ["download_file"]
    assert decide("download_file", tools)[0] == ALLOW
    assert decide("bash_execute", tools)[0] == DENY

    download, verify = scenario["turns"]
    page = FIXTURES / "web/atlas.html"
    assert f"http://127.0.0.1:8765/{page.name}" in download["user_message"]
    assert "1.9 kg" in page.read_text(encoding="utf-8")
    assert "1.9 kg" in verify["ground_truth"]["expected_answer"]
