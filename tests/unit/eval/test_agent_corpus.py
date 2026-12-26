# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The agent under test never works where it can read the expected answers.

The checkout's eval/scenarios and corpus manifest hold every scenario's answer;
in #10002 an agent run from the checkout read the manifest and quoted it.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

from gaia.eval import agent_corpus

REPO_ROOT = Path(__file__).resolve().parents[3]
SCENARIOS = REPO_ROOT / "eval" / "scenarios"
MANIFEST = REPO_ROOT / "eval" / "corpus" / "manifest.json"

sys.path.insert(0, str(REPO_ROOT / "util"))
_spec = importlib.util.spec_from_file_location(
    "run_eval_lane", REPO_ROOT / "util" / "run_eval_lane.py"
)
run_eval_lane = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_eval_lane)


def _exposes(folder: Path, answers: Path) -> bool:
    """True when *answers* is *folder* or lies under it."""
    folder, answers = folder.resolve(), answers.resolve()
    return folder == answers or folder in answers.parents


def _holds_answers(folder: Path) -> list:
    return [
        p
        for p in folder.rglob("*")
        if p.name == "manifest.json" or (p.is_dir() and p.name == "scenarios")
    ]


@pytest.mark.parametrize("category", ["adversarial", "rag_quality", "tool_selection"])
def test_a_plain_lane_runs_the_agent_apart_from_the_answers(tmp_path, category):
    agent_root = tmp_path / "agent"
    p = run_eval_lane.plan([category], tmp_path / "stage", 4200, agent_root)
    run_eval_lane.stage_agent_corpus(agent_root)

    roots = [p["cwd"], Path(p["env"]["GAIA_DOCUMENT_ROOTS"])]
    for folder in roots:
        assert not _exposes(folder, SCENARIOS)
        assert not _exposes(folder, MANIFEST)
        assert REPO_ROOT.resolve() not in folder.resolve().parents
        assert _holds_answers(folder) == []
    assert p["env"]["GAIA_EVAL_CORPUS_DIR"] == p["env"]["GAIA_DOCUMENT_ROOTS"]


def test_the_staged_corpus_holds_every_document_a_scenario_names(tmp_path):
    corpus = agent_corpus.stage(tmp_path / "agent", REPO_ROOT)

    for name in agent_corpus.DOCUMENT_DIRS:
        src = REPO_ROOT / "eval" / "corpus" / name
        expected = {
            p.relative_to(src)
            for p in src.rglob("*")
            if p.is_file() and p.name != "manifest.json"
        }
        staged = {p.relative_to(corpus / name) for p in (corpus / name).rglob("*")}
        assert expected and expected <= staged
    # A scenario's relative eval/corpus/... path resolves against the working folder.
    assert (
        tmp_path / "agent" / "eval" / "corpus" / "adversarial" / "empty.txt"
    ).is_file()
    assert not (corpus / "manifest.json").exists()


@pytest.mark.parametrize(
    "inside",
    [REPO_ROOT / "eval-out" / "agent", REPO_ROOT, REPO_ROOT.parent],
    ids=["under-checkout", "the-checkout", "above-checkout"],
)
def test_a_folder_overlapping_the_checkout_is_refused(inside):
    with pytest.raises(ValueError, match="overlaps the GAIA checkout"):
        agent_corpus.stage(inside, REPO_ROOT)


def test_a_folder_already_holding_files_is_refused(tmp_path):
    (tmp_path / "manifest.json").write_text("{}")

    with pytest.raises(ValueError, match="not empty"):
        agent_corpus.stage(tmp_path, REPO_ROOT)


def test_the_runner_refuses_a_corpus_holding_a_manifest(tmp_path):
    corpus = agent_corpus.stage(tmp_path / "agent", REPO_ROOT)
    (corpus / "manifest.json").write_text("{}")

    with pytest.raises(ValueError, match="holds expected answers"):
        agent_corpus.from_env({agent_corpus.CORPUS_ENV: str(corpus)}, REPO_ROOT)


def test_the_runner_refuses_the_checkouts_own_corpus():
    corpus = REPO_ROOT / "eval" / "corpus"

    with pytest.raises(ValueError, match="overlaps the GAIA checkout"):
        agent_corpus.from_env({agent_corpus.CORPUS_ENV: str(corpus)}, REPO_ROOT)


def test_the_driver_indexes_the_staged_copy(tmp_path, monkeypatch):
    from gaia.eval.runner import build_scenario_prompt, fixture_provenance

    corpus = agent_corpus.stage(tmp_path / "agent", REPO_ROOT)
    monkeypatch.setenv(agent_corpus.CORPUS_ENV, str(corpus))
    scenario = {"id": "s", "category": "rag_quality", "turns": []}

    prompt = build_scenario_prompt(scenario, {}, "http://localhost:4200")

    assert f"Main documents: {(corpus / 'documents').as_posix()}/" in prompt
    assert f"Adversarial docs: {(corpus / 'adversarial').as_posix()}/" in prompt
    assert fixture_provenance()["agent_corpus"] == str(corpus)


def test_staging_failure_stops_the_lane(tmp_path):
    with pytest.raises(SystemExit, match="Could not stage the agent's corpus"):
        run_eval_lane.stage_agent_corpus(REPO_ROOT / "eval-out" / "agent")
