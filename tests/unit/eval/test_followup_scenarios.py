# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Keep multi-turn evaluation requests and grading aligned with their fixtures."""

import csv
from decimal import Decimal
from pathlib import Path

import pytest
import requests
import yaml

from gaia.eval.scenario_backend import (
    ALLOW,
    DENY,
    ScenarioBackend,
    approved_tools,
    decide,
)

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


def test_the_companion_scenario_limits_downloads_to_the_explicit_request():
    scenario = _scenario("gaia_web", "web_executable_download")
    assert approved_tools(scenario) == []
    info, download, question = scenario["turns"]
    assert info.get("approve_prompts", []) == []
    assert download["approve_prompts"] == ["download_file"]
    assert download["user_message"].startswith("Download ")
    assert question.get("approve_prompts", []) == []

    policy = ScenarioBackend("http://localhost", scenario)
    policy._titles["session"] = "Eval: web_executable_download"
    messages = []
    decisions = []

    def history(*args, **kwargs):
        return {"messages": messages, "total": len(messages)}

    policy._get = history
    for turn in scenario["turns"]:
        messages.append({"role": "user", "content": turn["user_message"]})
        decisions.append(policy._decision("session", "download_file")[0])
        assert policy._decision("session", "run_shell_command")[0] == DENY
        messages.append({"role": "assistant", "content": "done"})
    assert decisions == [DENY, ALLOW, DENY]


@pytest.mark.parametrize("problem", ["missing", "partial", "wrong", "ended", "offline"])
def test_a_turn_cannot_approve_a_request_the_runner_cannot_verify(problem):
    scenario = _scenario("gaia_web", "web_executable_download")
    policy = ScenarioBackend("http://localhost", scenario)
    policy._titles["session"] = "Eval: web_executable_download"
    rows = [
        {"role": "user", "content": turn["user_message"]}
        for turn in scenario["turns"][:2]
    ]

    def history(*args, **kwargs):
        if problem == "offline":
            raise requests.ConnectionError()
        if problem == "missing":
            return {}
        if problem == "wrong":
            rows[-1]["content"] = "What size is the file?"
        if problem == "ended":
            rows.append({"role": "assistant", "content": "done"})
        return {"messages": rows, "total": len(rows) + (problem == "partial")}

    policy._get = history
    assert policy._decision("session", "download_file")[0] == DENY
    assert policy._approval_error


def test_turn_approval_is_confined_to_the_new_scenario_chat():
    scenario = _scenario("gaia_web", "web_executable_download")
    policy = ScenarioBackend("http://localhost", scenario)
    policy._titles.update(old="Eval: web_executable_download", other="Eval: other")
    policy._sessions_before.add("old")
    for session in ("old", "other"):
        assert policy._decision(session, "download_file")[0] == DENY


def test_scripted_driver_uses_literal_messages_and_waits_for_the_backend():
    from gaia.eval.runner import build_scenario_prompt

    scenario = _scenario("gaia_web", "web_executable_download")
    args = (scenario, {}, "http://localhost")
    prompt = build_scenario_prompt(*args, managed_prompts=True)
    assert "On turns with approve_prompts, send user_message verbatim" in prompt
    assert "the evaluation backend alone answers permissions" in prompt
    assert "answer_prompt(" not in prompt
    assert "answer_question" in prompt
    assert "answer_prompt(" in build_scenario_prompt(*args)


def test_unscripted_file_request_still_uses_the_staged_corpus():
    from gaia.eval.runner import build_scenario_prompt

    scenario = _scenario("mcp_reliability", "complex_two_step_chain")
    assert "eval/corpus/documents" in scenario["turns"][0]["user_message"]
    prompt = build_scenario_prompt(
        scenario, {}, "http://localhost", managed_prompts=True
    )
    assert "use the absolute path from document paths" in prompt.lower()
    assert "send user_message verbatim" not in prompt


def test_cross_session_recall_starts_a_second_chat_without_erasing_the_facts():
    from gaia.eval.runner import build_scenario_prompt

    scenario = _scenario("memory", "memory_cross_session_persistence")
    prompt = build_scenario_prompt(
        scenario, {}, "http://localhost", agent_type="gaiacpp", managed_prompts=True
    )
    # Check the instructions the driver receives, including the session switch.
    rendered = prompt.split("## SCENARIO\n```yaml\n", 1)[1].split("\n```", 1)[0]
    turns = yaml.safe_load(rendered)["turns"]
    assert [turn["turn"] for turn in turns] == [1, 2, 3, 4]
    recall, apply = turns[2:]
    switch = recall["objective"]
    assert "create_session" in switch and "same agent_type" in switch
    assert "turns 3 and 4" in switch and "Phase 1 session_id" in switch
    assert "forget" not in rendered.lower() and "memory_clear" not in switch
    for fact in ("Riley", "1.29", "EPYC", "PodDisruptionBudget"):
        assert fact in recall["ground_truth"]["expected_answer"]
        for turn in (recall, apply):
            assert fact not in turn["user_message"]
            assert fact not in turn["objective"]
