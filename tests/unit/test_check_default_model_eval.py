# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The default-model eval gate (util/check_default_model_eval.py)."""

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import check_default_model_eval as gate  # noqa: E402

REPO = "amd/gaia"
CLIENT = """
DEFAULT_MODEL_NAME = "Gemma-4-E4B-it-GGUF"
LARGE_DEFAULT_MODEL_NAME = "{large}"
SMALL_DEFAULT_MODEL_NAME = "Qwen3.5-4B-GGUF"
TINY_DEFAULT_MODEL_NAME = "{tiny}"
NPU_DEFAULT_MODEL_NAME = "gemma4-it-e4b-FLM"
SOME_TIMEOUT = {timeout}
DEFAULT_MODEL_LADDER = (
    LARGE_DEFAULT_MODEL_NAME,
    DEFAULT_MODEL_NAME,
    SMALL_DEFAULT_MODEL_NAME,
    TINY_DEFAULT_MODEL_NAME,
)
NPU_MODEL_LADDER = (NPU_DEFAULT_MODEL_NAME,)
"""


def files(
    large="Qwen3.6-35B-A3B-GGUF",
    tiny="Qwen3.5-2B-GGUF",
    timeout=30,
    recommended=None,
    halo=None,
):
    recommended = recommended or [large, "Gemma-4-E4B-it-GGUF", tiny]
    return {
        gate.LEMONADE_CLIENT: CLIENT.format(large=large, tiny=tiny, timeout=timeout),
        gate.RECOMMENDED: json.dumps(
            {
                "models": [
                    *({"id": m, "provider": "local"} for m in recommended),
                    {"id": "gemma4-it-e4b-FLM", "provider": "local", "option": True},
                    {"id": "fireworks.x", "provider": "fireworks"},
                ]
            }
        ),
        gate.TIERS: json.dumps(
            {
                "halo_model": halo or large,
                "baselines": {
                    large: "tests/fixtures/eval_baselines/q",
                    "Gemma-4-E4B-it-GGUF": "tests/fixtures/eval_baselines/g",
                },
            }
        ),
    }


class Repo:
    """Commits by sha, each a dict of path -> text."""

    def __init__(self, **commits):
        self.commits = commits

    def read(self, sha, path):
        return self.commits[sha].get(path)


class Actions:
    """Eval runs by head sha; markers by run id."""

    def __init__(self, runs=None, markers=None):
        self.runs = runs or {}
        self.markers = markers or {}
        self.calls = []

    def __call__(self, path):
        self.calls.append(path)
        if "/runs?head_sha=" in path:
            sha = path.split("head_sha=")[1].split("&")[0]
            return {"workflow_runs": self.runs.get(sha, [])}
        if "/artifacts?name=" in path:
            run_id = int(path.split("/runs/")[1].split("/")[0])
            name = path.split("name=")[1]
            return {
                "artifacts": [
                    {"name": name} for m in self.markers.get(run_id, []) if m == name
                ]
            }
        raise AssertionError(f"unexpected api call {path}")


def run(id_, status="completed", conclusion="success"):
    return {
        "id": id_,
        "status": status,
        "conclusion": conclusion,
        "html_url": f"https://github.com/{REPO}/actions/runs/{id_}",
    }


QWEN4 = "Qwen4-35B-A3B-GGUF"
MARK = gate.MARKER_PREFIX + QWEN4


def check(repo, actions, commits=("head",)):
    return gate.evaluate(REPO, 1, "base", "head", repo.read, actions, list(commits))


def test_no_change_passes_without_asking_for_runs():
    actions = Actions()
    verdict = check(Repo(base=files(), head=files()), actions)
    assert verdict.ok and actions.calls == []


def test_an_unrelated_edit_to_the_same_files_passes():
    verdict = check(Repo(base=files(), head=files(timeout=60)), Actions())
    assert verdict.ok


def test_a_new_large_default_without_an_eval_fails_and_names_the_dispatch():
    verdict = check(Repo(base=files(), head=files(large=QWEN4)), Actions())
    assert not verdict.ok
    text = "\n".join(verdict.lines)
    assert "LARGE_DEFAULT_MODEL_NAME" in text and "DEFAULT_MODEL_LADDER" in text
    assert f"gh workflow run eval_flagship.yml --repo {REPO}" in text
    assert f"-f model={QWEN4}" in text


def test_a_measured_run_on_the_head_passes():
    actions = Actions(runs={"head": [run(7)]}, markers={7: [MARK]})
    verdict = check(Repo(base=files(), head=files(large=QWEN4)), actions)
    assert verdict.ok
    assert any("actions/runs/7" in line for line in verdict.lines)


def test_an_earlier_commit_with_the_same_defaults_counts():
    """A docs push after the eval must not demand another eval."""
    repo = Repo(base=files(), old=files(large=QWEN4), head=files(large=QWEN4))
    actions = Actions(runs={"old": [run(7)]}, markers={7: [MARK]})
    assert check(repo, actions, commits=("old", "head")).ok


def test_an_earlier_commit_with_other_defaults_does_not_count():
    repo = Repo(
        base=files(),
        old=files(large=QWEN4, tiny="Qwen3.5-0.8B-GGUF"),
        head=files(large=QWEN4),
    )
    actions = Actions(runs={"old": [run(7)]}, markers={7: [MARK]})
    assert not check(repo, actions, commits=("old", "head")).ok


@pytest.mark.parametrize(
    "status, conclusion",
    [("completed", "cancelled"), ("in_progress", None), ("queued", None)],
)
def test_a_run_that_did_not_finish_measuring_does_not_count(status, conclusion):
    actions = Actions(runs={"head": [run(7, status, conclusion)]}, markers={7: [MARK]})
    assert not check(Repo(base=files(), head=files(large=QWEN4)), actions).ok


def test_a_failed_run_that_measured_counts():
    """Report mode fails on a regression; the model was still measured."""
    actions = Actions(
        runs={"head": [run(7, conclusion="failure")]}, markers={7: [MARK]}
    )
    assert check(Repo(base=files(), head=files(large=QWEN4)), actions).ok


def test_a_run_without_the_marker_does_not_count():
    """No marker: the lanes were skipped, so nothing was measured."""
    actions = Actions(runs={"head": [run(7)]}, markers={7: []})
    assert not check(Repo(base=files(), head=files(large=QWEN4)), actions).ok


def test_a_run_of_another_model_does_not_count():
    other = gate.MARKER_PREFIX + "Gemma-4-E4B-it-GGUF"
    actions = Actions(runs={"head": [run(7)]}, markers={7: [other]})
    assert not check(Repo(base=files(), head=files(large=QWEN4)), actions).ok


def test_a_change_the_pool_cannot_score_asks_for_its_default_model():
    """A new floor model is not a pool model; the pool's own model must run."""
    repo = Repo(base=files(), head=files(tiny="Qwen3.5-0.8B-GGUF"))
    verdict = check(repo, Actions())
    assert not verdict.ok
    assert any("-f model=Qwen3.6-35B-A3B-GGUF" in line for line in verdict.lines)


def test_a_recommendation_change_counts():
    head = files(recommended=["Qwen3.6-35B-A3B-GGUF", "Muse-Glimmer-30B-GGUF"])
    assert not check(Repo(base=files(), head=head), Actions()).ok


def test_option_entries_are_not_recommendations():
    base = files()
    head = files()
    doc = json.loads(head[gate.RECOMMENDED])
    doc["models"].append({"id": "Extra-FLM", "provider": "local", "option": True})
    head[gate.RECOMMENDED] = json.dumps(doc)
    assert check(Repo(base=base, head=head), Actions()).ok


def test_the_halo_model_counts():
    head = files(halo="Gemma-4-E4B-it-GGUF")
    assert not check(Repo(base=files(), head=head), Actions()).ok


def test_a_ladder_it_cannot_resolve_fails_loudly():
    bad = files()
    bad[gate.LEMONADE_CLIENT] = bad[gate.LEMONADE_CLIENT].replace(
        "TINY_DEFAULT_MODEL_NAME,\n)", "pick_tiny(),\n)"
    )
    with pytest.raises(gate.GateError, match="cannot resolve"):
        check(Repo(base=files(), head=bad), Actions())


def test_a_missing_client_file_fails_loudly():
    head = files()
    del head[gate.LEMONADE_CLIENT]
    with pytest.raises(gate.GateError, match="missing"):
        check(Repo(base=files(), head=head), Actions())


def test_reads_this_repository():
    """The real files parse, and name the model the pool scores."""

    def read(_sha, path):
        p = REPO_ROOT / path
        return p.read_text(encoding="utf-8") if p.exists() else None

    s = gate.surface(read, "HEAD")
    assert s["LOOM_DEFAULT_MODEL_NAME"] == s["DEFAULT_MODEL_LADDER"][0]
    assert s["recommended_local"][0] == s["DEFAULT_MODEL_LADDER"][0]
    assert s["halo_model"] in s["DEFAULT_MODEL_LADDER"]
    # A run the gate asks for has a baseline to compare against.
    assert set(s["DEFAULT_MODEL_LADDER"][:2]) <= set(s["scored_models"])
    assert s["halo_model"] in s["scored_models"]


def test_the_workflow_uploads_the_marker_the_gate_reads():
    text = (REPO_ROOT / ".github" / "workflows" / "eval_flagship.yml").read_text(
        encoding="utf-8"
    )
    assert (
        f"name: {gate.MARKER_PREFIX}${{{{ needs.lanes.outputs.agent_model }}}}" in text
    )


def test_the_gate_workflow_watches_every_surface_file():
    text = (
        REPO_ROOT / ".github" / "workflows" / "default_model_eval_gate.yml"
    ).read_text(encoding="utf-8")
    for path in (gate.LEMONADE_CLIENT, gate.RECOMMENDED, gate.TIERS):
        assert f"'{path}'" in text, path


def test_main_reports_a_gate_error_as_an_annotation(monkeypatch, capsys):
    monkeypatch.setattr(gate, "merge_base", lambda b, h: b)
    monkeypatch.setattr(gate, "pr_commits", lambda repo, pr: ["h"])

    def boom(sha, path):
        raise gate.GateError("no history")

    monkeypatch.setattr(gate, "git_read", boom)
    code = gate.main(["--repo", REPO, "--pr", "1", "--base", "b", "--head", "h"])
    assert code == 1
    assert (
        "::error title=Default model eval gate::no history" in capsys.readouterr().out
    )


def test_a_hung_call_fails_with_an_actionable_error(monkeypatch):
    import subprocess

    def hang(*args, **kwargs):
        assert kwargs["timeout"] == gate.CALL_TIMEOUT_S
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(gate.subprocess, "run", hang)
    with pytest.raises(gate.GateError, match="did not finish"):
        gate.gh_api("repos/amd/gaia/pulls/1/commits")
