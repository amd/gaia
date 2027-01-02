# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""eval_pc_evals.yml and util/pc_evals_ci.py: the AI PC evals run for each release.

The benchmark's answers are secret and this repository is public, so most of
these check what may start the run, what sees the passphrase and what uploads.
"""

import json
import re
import sys
import types
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "util"))

import pc_evals_ci as ci  # noqa: E402

TEXT = (REPO / ".github" / "workflows" / "eval_pc_evals.yml").read_text("utf-8")
WORKFLOW = yaml.safe_load(TEXT)
JOBS = WORKFLOW["jobs"]
MODEL = "Qwen4-35B-A3B-GGUF"
SECRET_TEXT = "The rent rose to 1,850 a month."


@pytest.fixture(autouse=True)
def _no_ci_environment(monkeypatch):
    for name in (*ci.SECRET_ENVS, "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PC_EVALS_MODEL", MODEL)
    # Nothing listens on port 9, so every setup value is null with a reason.
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://127.0.0.1:9/api/v1")
    monkeypatch.setenv("LEMONADE_API_KEY", "k")
    monkeypatch.setattr(ci.setup, "_get", lambda *_a, **_k: None)


@pytest.fixture
def bench(tmp_path):
    folder = tmp_path / "bench"
    (folder / "knowledgework").mkdir(parents=True)
    tasks = [
        {"id": "ev-01-a"},
        {"id": "ev-02-b", "needs": []},
        {"id": "ev-03-c", "needs": ["web"]},
        {"id": "verify-setup"},
    ]
    suites = {"everyday": [t["id"] for t in tasks]}
    for suite in ("developer", "portable", "knowledgework"):
        tasks.append({"id": f"{suite}-1"})
        suites[suite] = [f"{suite}-1"]
    data = {"suites": suites, "tasks": tasks}
    (folder / "knowledgework" / "tasks.public.json").write_text(json.dumps(data))
    return folder


@pytest.fixture
def work(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    times = {
        "started_at": "2026-12-31T01:00:00Z",
        "finished_at": "2026-12-31T02:00:00Z",
    }
    (folder / "times.json").write_text(json.dumps(times))
    (folder / "setup.json").write_text(json.dumps(ci.setup.nothing("not-reported")))
    return folder


def board(work, isolation="same-user", model=MODEL, suite="everyday", **tasks):
    good = {"pass": True, "quality": 5, "wall_s": 60.0, "note": SECRET_TEXT}
    listed = {f"{suite}-1": good}
    if suite == "everyday":
        listed = {"ev-01-a": good, "ev-02-b": good, "verify-setup": good}
    listed |= {k.replace("_", "-"): v for k, v in tasks.items()}
    arm = {"model": model, "isolation": isolation, "source": SECRET_TEXT}
    arm["tasks"] = {k: v for k, v in listed.items() if v is not None}
    data = {"eval": {"version": "v0.9.0", "tasks": "abc123"}, "arms": {"x": arm}}
    (work / "boards").mkdir(exist_ok=True)
    (work / "boards" / f"{suite}.json").write_text(json.dumps(data))


def report(bench, work, which="small"):
    binary = work / "gaiacpp.exe"
    binary.write_bytes(b"x")
    return ci.report(
        bench=bench,
        work=work,
        which=which,
        model=MODEL,
        judge_model="claude-opus-5-5",
        bench_url="https://github.com/amd/ai-pc-evals/tree/" + "f" * 40,
        bench_sha="f" * 40,
        release={
            "tag": "v1.0.0",
            "version": "1.0.0",
            "kind": "final",
            "commit": "a" * 40,
        },
        binary=binary,
        run_url="https://github.com/amd/gaia/actions/runs/1",
    )


# --- the results --------------------------------------------------------------


def test_the_report_copies_no_text_from_the_scoreboard(bench, work):
    board(
        work,
        ev_02_b={"pass": False, "note": SECRET_TEXT, "wall_s": 9, "timed_out": True},
    )
    data = report(bench, work)
    assert SECRET_TEXT not in json.dumps(data)
    got = {t["id"]: t["attempts"][0]["status"] for t in data["tasks"]}
    assert got == {"ev-01-a": "pass", "ev-02-b": "timeout", "ev-03-c": "not_supported"}
    assert data["totals"]["score"] == 50.0 and data["totals"]["input_tokens"] is None
    assert data["caveats"] == ["same-user-isolation"]


def test_a_separate_user_run_is_publishable_and_hides_the_account(bench, work):
    board(work, isolation="separate-user:kwagent")
    data = report(bench, work)
    assert data["run"]["isolation"] == "separate-user" and data["caveats"] == []
    assert "kwagent" not in json.dumps(data)


@pytest.mark.parametrize(
    "task, status",
    [
        ({"pass": True, "note": "contaminated"}, "contaminated"),
        ({"pass": None, "note": "not recorded"}, "fail"),
        ({"pass": None}, "error"),
        (None, "not_run"),
    ],
)
def test_statuses(bench, work, task, status):
    board(work, ev_02_b=task)
    data = report(bench, work)
    assert data["tasks"][1]["attempts"][0]["status"] == status
    assert (data["status"] == "partial") is (status in ("error", "not_run"))


def test_a_full_run_joins_the_suites_and_a_missing_one_makes_it_partial(bench, work):
    for suite in ("everyday", "developer", "portable"):
        board(work, suite=suite)
    data = report(bench, work, "full")
    assert data["partial_reasons"] == ["not_run"] and data["run"]["set"] == "full"
    board(work, suite="knowledgework")
    data = report(bench, work, "full")
    assert data["status"] == "complete" and data["totals"]["measured"] == 5
    assert {t["group"] for t in data["tasks"]} == set(ci.SETS["full"])


def test_each_task_says_what_it_used(bench, work):
    board(work)
    folder = work / "runs" / "everyday" / ".records" / "ev-01-a"
    folder.mkdir(parents=True)
    telemetry = {
        "gpu": {"vram_peak_gb": 30.5, "shared_peak_gb": 1.0},
        "context": {"window": 65536},
    }
    record = {"telemetry": telemetry, "server": {"servers": [{}, {}]}}
    (folder / "result.json").write_text(json.dumps(record))
    calls = [
        {"name": "read_file", "args": '{"path": "C:/Users/me/rent.csv"}', "ok": True}
    ]
    calls += [{"name": "bash_execute", "args": '{"command": "echo 1850"}', "ok": False}]
    final = {"type": "result", "num_steps": 3, "num_llm_calls": 4, "num_tool_calls": 2}
    final |= {"error_count": 1, "input_tokens": 1000, "cached_tokens": 800}
    final |= {"output_tokens": 50, "peak_context_tokens": 900, "peak_rss_mb": 80.5}
    line = json.dumps({**final, "tool_calls": calls}, separators=(",", ":"))
    (folder / "gaiacpp.log").write_text(line + "\n--- stderr ---\nnoise")
    data = report(bench, work)
    got = next(t for t in data["tasks"] if t["id"] == "ev-01-a")["attempts"][0]
    assert (got["model_calls"], got["tool_errors"], got["cached_share"]) == (4, 1, 0.8)
    assert (got["context_window"], got["gpu_peak_gb"]) == (65536, 31.5)
    assert got["other_models_loaded"] == 1 and "other-models-loaded" in data["caveats"]
    assert got["trace"] == [
        {"tool": "read_file", "target": "rent.csv", "ok": True},
        {"tool": "bash_execute", "target": "echo", "ok": False},
    ]
    assert got["missing"] == {"cost_usd": "local-model"}
    lost = next(t for t in data["tasks"] if t["id"] == "ev-02-b")["attempts"][0]
    assert lost["steps"] is None and lost["missing"]["steps"] == "no-final-record"
    text = json.dumps(data)
    assert "Users" not in text and "1850" not in text


def test_the_models_a_build_is_measured_on():
    assert ci.models("rc", "") == ["Qwen4-35B-A3B-GGUF"]
    assert "Gemma-4-E4B-it-GGUF" in ci.models("final", "")
    assert ci.models("final", "A-GGUF, B-GGUF,A-GGUF") == ["A-GGUF", "B-GGUF"]
    with pytest.raises(ci.CIError, match="not a Lemonade model id"):
        ci.models("rc", "x; rm -rf /")


def test_another_model_or_a_held_out_task_is_refused(bench, work):
    board(work, model="other")
    with pytest.raises(ci.CIError, match="was on 'other'"):
        report(bench, work)
    board(work, ev_01_a={"pass": True, "set": "heldout"})
    with pytest.raises(ci.CIError, match="outside the public suite"):
        report(bench, work)
    board(work, ho_99={"pass": True})
    with pytest.raises(ci.CIError) as error:
        report(bench, work)
    assert "ho-99" not in str(error.value)


def test_check_accepts_only_the_results_file(bench, work, tmp_path):
    out = tmp_path / "out"
    board(work)
    ci.results.save(report(bench, work), out / ci.results_file())
    ci.check_folder(out)
    (out / "grading.log").write_text(SECRET_TEXT)
    with pytest.raises(ci.CIError, match="nothing else"):
        ci.check_folder(out)


# --- the steps ----------------------------------------------------------------


def run(bench, work, call, which="small", clock=lambda: 0.0):
    return ci.run_suites(
        bench=bench,
        python="py",
        work=work,
        model=MODEL,
        which=which,
        minutes=1,
        call=call,
        clock=clock,
    )


def test_the_agent_never_runs_beside_a_secret(bench, work, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    with pytest.raises(ci.CIError, match="ANTHROPIC_API_KEY is set"):
        run(bench, work, None)


@pytest.mark.parametrize(
    "code, says", [(0, ""), (3, "exited 3"), (-1, "1 minute limit")]
)
def test_the_run_command(bench, work, code, says):
    seen = []

    def call(cmd, folder, timeout, log=None):
        seen.append((cmd, timeout))
        return code

    problems = run(bench, work, call)
    assert (says in problems[0]) if says else not problems
    cmd, timeout = seen[0]
    assert cmd[:6] == [
        "py",
        "tools/run_eval.py",
        "--agent",
        "gaiacpp",
        "--model",
        MODEL,
    ]
    assert "--no-grade" in cmd and timeout == 60


def test_a_full_run_goes_on_after_a_bad_suite_and_stops_at_the_limit(bench, work):
    now, ran = [0.0], []

    def call(cmd, folder, timeout, log=None):
        ran.append(cmd[cmd.index("--suite") + 1])
        now[0] += 25
        return 1 if ran == ["everyday"] else 0

    problems = run(bench, work, call, "full", lambda: now[0])
    assert ran == ["everyday", "developer", "portable"]
    assert "everyday exited 1" in problems[0] and "knowledgework did not" in problems[1]


def grade(bench, work, call=None):
    return ci.grade_runs(
        bench=bench, python="p", work=work, judge_model="j", minutes=1, call=call
    )


def test_grading_logs_to_a_file_and_repeats_nothing_from_it(
    bench, work, tmp_path, monkeypatch
):
    graded = tmp_path / "graded"
    monkeypatch.setenv("KW_GRADED_HOME", str(graded))
    with pytest.raises(ci.CIError, match="No recorded run"):
        grade(bench, work)
    (work / "runs" / "everyday").mkdir(parents=True)
    (work / "runs" / "everyday" / "kw-run.json").write_text("{}")

    def call(cmd, folder, timeout, log=None):
        assert log == graded / "grading.log"
        log.write_text(f"{SECRET_TEXT}\nERROR: the judge is out of quota\n")
        return 1

    problems = grade(bench, work, call)
    assert "exited 1" in problems[0] and "quota" not in str(problems)


def test_a_graded_suite_becomes_a_scoreboard(bench, work, tmp_path, monkeypatch):
    monkeypatch.setenv("KW_GRADED_HOME", str(tmp_path / "graded"))
    (work / "runs" / "everyday").mkdir(parents=True)
    (work / "runs" / "everyday" / "kw-run.json").write_text("{}")
    card = tmp_path / "graded" / "runs" / "everyday"
    card.mkdir(parents=True)
    (card / "scorecard.json").write_text("{}")
    cmds = []

    def call(cmd, folder, timeout, log=None):
        cmds.append(cmd)
        return 0

    assert grade(bench, work, call) == []
    assert f"{card}=gaiacpp" in cmds[1]
    assert cmds[1][-1] == str(work / "boards" / "everyday.json")


def test_a_wrong_passphrase_fails_without_quoting_anything(tmp_path, monkeypatch):
    class KeysError(Exception):
        pass

    def unseal(blob, passphrase):
        if passphrase != "right":
            raise KeysError(SECRET_TEXT)

    monkeypatch.setitem(
        sys.modules, "keys", types.SimpleNamespace(KeysError=KeysError, unseal=unseal)
    )
    monkeypatch.setattr(sys, "path", list(sys.path))
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "answers.enc").write_bytes(b"sealed")
    ci.unlock(tmp_path, "right")
    for wrong in ("", "wrong"):
        with pytest.raises(ci.CIError) as error:
            ci.unlock(tmp_path, wrong)
        assert "AI_PC_EVALS_ANSWERS_PASSPHRASE" in str(error.value)
        assert SECRET_TEXT not in str(error.value) and error.value.__cause__ is None


def test_the_agent_cannot_write_to_later_steps(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_ENV", "x")
    out = tmp_path / "log"
    code = "import os; print('GITHUB_ENV' in os.environ)"
    assert ci._call([sys.executable, "-c", code], tmp_path, 60, out) == 0
    assert out.read_text().strip() == "False"


# --- the workflow -------------------------------------------------------------


def steps(job):
    return {s["name"]: s for s in JOBS[job]["steps"]}


@pytest.mark.parametrize("name", ["eval_pc_evals", "eval_terminal_bench"])
def test_a_developer_can_pick_the_set_and_the_version(name):
    path = REPO / ".github" / "workflows" / f"{name}.yml"
    workflow = yaml.safe_load(path.read_text("utf-8"))
    inputs = workflow.get("on", workflow.get(True))["workflow_dispatch"]["inputs"]
    assert inputs["set"]["options"] == ["small", "full"] and "version" in inputs
    names = [s["name"] for s in workflow["jobs"]["plan"]["steps"]]
    assert "Get its gaiacpp" in names


def test_only_a_release_or_a_dispatch_starts_it():
    triggers = WORKFLOW.get("on", WORKFLOW.get(True))
    assert set(triggers) == {"workflow_run", "workflow_dispatch"}
    publish = yaml.safe_load(
        (REPO / ".github" / "workflows" / "publish.yml").read_text("utf-8")
    )
    assert triggers["workflow_run"]["workflows"] == [publish["name"]]
    assert "github.repository == 'amd/gaia'" in JOBS["plan"]["if"]


def test_the_benchmark_is_one_pinned_commit_without_its_history():
    assert re.fullmatch(r"[0-9a-f]{40}", WORKFLOW["env"]["BENCH_SHA"])
    for job in ("plan", "bench"):
        checkout = steps(job)["Checkout the pinned benchmark"]["with"]
        assert checkout["ref"] == "${{ env.BENCH_SHA }}"
        assert checkout["fetch-depth"] == 1
    for job in JOBS.values():
        for step in job["steps"]:
            if str(step.get("uses", "")).startswith("actions/checkout"):
                assert step["with"]["persist-credentials"] is False


def test_the_passphrase_reaches_only_the_steps_that_need_it():
    holders = {
        step["name"]
        for job in JOBS.values()
        for step in job["steps"]
        if "AI_PC_EVALS_ANSWERS_PASSPHRASE" in json.dumps(step.get("env") or {})
    }
    assert holders == {
        "Require the secrets",
        "Check that the passphrase opens the answers",
        "Grade",
    }
    for scope in (WORKFLOW, *JOBS.values()):
        assert "secrets." not in json.dumps(scope.get("env") or {})


def test_the_agent_step_holds_no_secret_and_ends_before_grading():
    names = [s["name"] for s in JOBS["bench"]["steps"]]
    agent = names.index("Run gaiacpp on the tasks")
    for step in JOBS["bench"]["steps"][: agent + 1]:
        assert "secrets." not in json.dumps(step), step["name"]
    assert "github.token" not in json.dumps(JOBS["bench"]["steps"][agent])
    stopped = names.index("Stop everything the run started")
    wiped = names.index("Delete the copies the agent could change")
    fresh = names.index("Install the benchmark's packages again")
    assert agent < stopped < wiped < fresh < names.index("Grade")
    assert "steps.stopped.outcome == 'success'" in steps("bench")[names[wiped]]["if"]
    assert "steps.wiped.outcome == 'success'" in steps("bench")[names[fresh]]["if"]
    account = steps("bench")["Pick the Claude account"]["if"]
    assert "steps.fresh.outcome == 'success'" in account


def test_answers_are_deleted_and_the_folder_checked_before_the_upload():
    names = [s["name"] for s in JOBS["bench"]["steps"]]
    cleanup = "Delete the graded results and anything decrypted"
    check = "Check that only the results file uploads"
    assert names.index("Grade") < names.index(cleanup) < names.index(check)
    assert "steps.cleanup.outcome == 'success'" in steps("bench")[check]["if"]
    assert (
        "steps.check.outcome == 'success'" in steps("bench")["Upload the results"]["if"]
    )
    uploads = [
        s["with"]["path"]
        for name, j in JOBS.items()
        for s in j["steps"]
        # plan uploads GAIA's own program, before any answer is unlocked.
        if name != "plan" and "upload-artifact" in str(s.get("uses"))
    ]
    assert {p.rsplit("/", 1)[-1] for p in uploads} == {"benchmark-ai-pc-evals-*.json"}


def test_only_a_separate_user_run_reaches_the_release():
    assert "publishable == 'true'" in JOBS["attach"]["if"]
    assert "vars.BENCHMARK_RESULTS_PUBLIC == 'true'" in JOBS["attach"]["if"]
    assert WORKFLOW["permissions"] == {"contents": "read"}
    writers = [
        n for n, j in JOBS.items() if "write" in j.get("permissions", {}).values()
    ]
    assert writers == ["attach"]


def test_the_job_outlasts_its_steps_and_powershell_stays_ascii():
    limits = [s.get("timeout-minutes", 0) for s in JOBS["bench"]["steps"]]
    assert JOBS["bench"]["timeout-minutes"] > sum(limits)
    for step in JOBS["bench"]["steps"]:
        assert step.get("run", "").isascii() and "${{" not in step.get("run", "")


def test_a_release_starts_it_only_once_a_maintainer_turned_that_on():
    gate = " ".join(JOBS["plan"]["if"].split())
    assert (
        "github.event_name != 'workflow_run' || "
        "(vars.BENCHMARKS_ON_RELEASE == 'true' &&" in gate
    )
