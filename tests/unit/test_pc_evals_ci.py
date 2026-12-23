# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""eval_pc_evals.yml and util/pc_evals_ci.py: the AI PC evals run.

The benchmark's answers are secret and this repository is public, so most of
these check what may start the run, what sees the passphrase and what uploads.
"""

import json
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "util"))

import pc_evals_ci as ci  # noqa: E402
import pc_evals_summary as contract  # noqa: E402

FIXTURES = REPO / "workers" / "admin" / "test" / "fixtures" / "pc-evals"
TEXT = (REPO / ".github" / "workflows" / ci.WORKFLOW_FILE).read_text(encoding="utf-8")
WORKFLOW = yaml.safe_load(TEXT)
JOBS = WORKFLOW["jobs"]
MODEL = "Qwen4-35B-A3B-GGUF"
TASKS = {
    "suites": {
        "smoke": ["sm-01"],
        "everyday": ["ev-01-a", "ev-02-b"],
        "developer": ["dev-01"],
        "portable": ["po-01-web"],
        "knowledgework": ["kw-01"],
    },
    "tasks": [
        {"id": "sm-01"},
        {"id": "ev-01-a", "needs": []},
        {"id": "ev-02-b", "needs": ["web"]},
        {"id": "dev-01"},
        {"id": "po-01-web", "needs": ["web"]},
        {"id": "kw-01"},
    ],
}


@pytest.fixture(autouse=True)
def _no_ci_environment(monkeypatch):
    for name in (*ci.SECRET_ENVS, "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)


def steps(job):
    return {s["name"]: s for s in JOBS[job]["steps"]}


def order(job):
    return [s["name"] for s in JOBS[job]["steps"]]


# --- the workflow -------------------------------------------------------------


def test_only_a_schedule_or_a_dispatch_starts_it():
    triggers = WORKFLOW.get("on", WORKFLOW.get(True))
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert set(triggers["workflow_dispatch"]["inputs"]) == {
        "model",
        "tasks",
        "repetitions",
    }
    assert JOBS["plan"]["if"] == "github.repository == 'amd/gaia'"


def test_it_can_only_read():
    assert WORKFLOW["permissions"] == {"contents": "read"}
    for job in JOBS.values():
        assert set((job.get("permissions") or {}).values()) <= {"read"}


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


def test_the_missing_secret_is_named_before_anything_else():
    first = JOBS["plan"]["steps"][0]
    assert "AI_PC_EVALS_ANSWERS_PASSPHRASE is not set" in first["run"]
    assert JOBS["bench"]["needs"] == "plan"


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
        "Check that only the contract files upload",
    }
    for scope in (WORKFLOW, *JOBS.values()):
        assert "secrets." not in json.dumps(scope.get("env") or {})


def test_the_agent_step_holds_no_secret_and_ends_before_grading():
    names = order("bench")
    agent = names.index("Run gaiacpp on the tasks")
    assert "secrets." not in json.dumps(JOBS["bench"]["steps"][agent])
    for step in JOBS["bench"]["steps"][:agent]:
        assert "secrets." not in json.dumps(step), step["name"]
    assert (
        agent
        < names.index("Stop gaiacpp and the embedded Lemonade")
        < names.index("Grade")
    )
    assert (
        "steps.stopped.outcome == 'success'"
        in steps("bench")["Pick the Claude account"]["if"]
    )


def test_answers_are_deleted_and_the_folder_checked_before_the_upload():
    names = order("bench")
    cleanup = "Delete the graded results and anything decrypted"
    check = "Check that only the contract files upload"
    assert names.index("Grade") < names.index(cleanup) < names.index(check)
    assert names.index(check) < names.index("Upload the summary")
    by = steps("bench")
    assert by[cleanup]["if"] == "always()"
    assert "steps.cleanup.outcome == 'success'" in by[check]["if"]
    assert "steps.check.outcome == 'success'" in by["Upload the summary"]["if"]
    assert "kw-grade-*" in by[cleanup]["run"]


def test_every_artifact_is_one_the_dashboard_reads():
    source = (REPO / "workers/admin/src/evals.ts").read_text(encoding="utf-8")
    pattern = re.search(r"EVAL_ARTIFACT = /(.+?)/;", source).group(1)
    uploads = [
        s["with"]
        for job in JOBS.values()
        for s in job["steps"]
        if "upload-artifact" in str(s.get("uses", ""))
    ]
    assert {u["name"] for u in uploads} == {ci.SUMMARY_ARTIFACT, "pc-evals-record"}
    for upload in uploads:
        assert re.match(pattern, upload["name"])
        assert upload["if-no-files-found"] == "error"


def test_the_contract_files_are_the_ones_the_dashboard_reads():
    source = (REPO / "workers/admin/src/pcevals.ts").read_text(encoding="utf-8")
    source += (REPO / "workers/admin/src/evals.ts").read_text(encoding="utf-8")
    for name, (schema, _) in ci.CONTRACT_FILES.items():
        assert name in source
        assert schema in source


def test_the_job_outlasts_its_steps():
    bench = JOBS["bench"]
    limits = sum(s.get("timeout-minutes", 0) for s in bench["steps"])
    assert bench["timeout-minutes"] >= limits + 30
    assert all("timeout-minutes" in job for job in JOBS.values())


def test_it_runs_one_at_a_time_on_the_strix_halo_pool():
    assert WORKFLOW["concurrency"] == {
        "group": "eval-pc-evals",
        "cancel-in-progress": False,
    }
    assert JOBS["bench"]["runs-on"] == [
        "self-hosted",
        "Windows",
        "devlab-dispatch",
        "strix-halo",
    ]


def test_powershell_bodies_are_ascii():
    for step in JOBS["bench"]["steps"]:
        assert step.get("run", "").isascii(), step["name"]


@pytest.mark.skipif(not shutil.which("powershell"), reason="needs Windows PowerShell")
def test_powershell_bodies_parse(tmp_path):
    for i, step in enumerate(JOBS["bench"]["steps"]):
        if "run" in step:
            (tmp_path / f"{i}.ps1").write_text(step["run"], encoding="ascii")
    probe = (
        f"$bad = 0; Get-ChildItem '{tmp_path}' -Filter *.ps1 | ForEach-Object {{ $e = $null; "
        "[void][System.Management.Automation.Language.Parser]::ParseFile($_.FullName, [ref]$null, [ref]$e); "
        'if ($e) { $bad = 1; Write-Output "$($_.Name): $($e[0].Message)" } }; exit $bad'
    )
    done = subprocess.run(
        ["powershell", "-NoProfile", "-Command", probe],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr


# --- inputs -------------------------------------------------------------------


def test_blank_tasks_run_every_suite_longest_last():
    got = ci.choose_suites(TASKS, "")
    assert [s["suite"] for s in got] == list(ci.SUITES)
    assert got[-1] == {"suite": "knowledgework", "tasks": None}


def test_a_filter_picks_suites_ids_and_globs():
    assert ci.choose_suites(TASKS, "developer, ev-*") == [
        {"suite": "everyday", "tasks": ["ev-01-a", "ev-02-b"]},
        {"suite": "developer", "tasks": None},
    ]


@pytest.mark.parametrize(
    "wanted, says",
    [
        ("nope-*", "matches nothing"),
        ("coding", "matches nothing"),
        ("po-01-web", "can't run"),
    ],
)
def test_a_filter_that_would_run_nothing_is_an_error(wanted, says):
    with pytest.raises(ci.CIError, match=says):
        ci.choose_suites(TASKS, wanted)


@pytest.mark.parametrize(
    "model, tasks, repetitions, says",
    [
        ("a model; rm", "", "1", "model"),
        (MODEL, "", "two", "whole number"),
        (MODEL, "everyday", "0", "between"),
        (MODEL, "everyday", "6", "between"),
        (MODEL, " ", "2", "need `tasks`"),
    ],
)
def test_bad_inputs_are_named(model, tasks, repetitions, says):
    with pytest.raises(ci.CIError, match=says):
        ci.check_inputs(model, tasks, repetitions)


def test_good_inputs_pass():
    assert ci.check_inputs(MODEL, "", "1") == 1
    assert ci.check_inputs(MODEL, "everyday", "5") == 5


def test_a_wrong_passphrase_names_the_secret_and_quotes_nothing(tmp_path, monkeypatch):
    class KeysError(RuntimeError):
        pass

    def unseal(blob, passphrase):
        if passphrase != "right":
            raise KeysError("detail that must not be shown")

    monkeypatch.setitem(
        sys.modules, "keys", types.SimpleNamespace(KeysError=KeysError, unseal=unseal)
    )
    monkeypatch.setattr(sys, "path", list(sys.path))
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "answers.enc").write_bytes(b"x")
    ci.unlock(tmp_path, "right")
    with pytest.raises(ci.CIError, match="AI_PC_EVALS_ANSWERS_PASSPHRASE") as e:
        ci.unlock(tmp_path, "wrong")
    assert "detail" not in str(e.value) and e.value.__suppress_context__
    with pytest.raises(ci.CIError, match="AI_PC_EVALS_ANSWERS_PASSPHRASE"):
        ci.unlock(tmp_path, "")


# --- run and grade ------------------------------------------------------------


class Bench:
    """Stands in for ai-pc-evals: records the commands and writes what each would."""

    def __init__(self, codes=None, log_text=""):
        self.commands, self.codes, self.log_text = [], codes or {}, log_text

    def __call__(self, cmd, bench, timeout, log=None):
        self.commands.append(cmd)
        if "--no-grade" in cmd:
            out = Path(cmd[cmd.index("--out") + 1])
            out.mkdir(parents=True)
            (out / "kw-run.json").write_text("{}")
            return self.codes.get(out.name, 0)
        if "--grade-only" in cmd:
            run = Path(cmd[cmd.index("--grade-only") + 1])
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(self.log_text if run.name == "everyday" else "graded\n")
            graded = log.parent / run.parent.name / run.name
            graded.mkdir(parents=True)
            (graded / "scorecard.json").write_text("{}")
            return self.codes.get(f"grade {run.name}", 0)
        board = Path(cmd[cmd.index("--scoreboard-out") + 1])
        board.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(FIXTURES / "scoreboards" / board.name, board)
        return 0


SUITES = [
    {"suite": "everyday", "tasks": None},
    {"suite": "developer", "tasks": ["dev-01-fix-test"]},
]


def run(tmp_path, bench, repetitions=1, **over):
    args = dict(
        bench=tmp_path,
        python="py",
        work=tmp_path / "work",
        model=MODEL,
        suites=SUITES,
        repetitions=repetitions,
        budget_minutes=10,
        call=bench,
    )
    return ci.run_suites(**{**args, **over})


def grade(tmp_path, bench, monkeypatch):
    monkeypatch.setenv("KW_GRADED_HOME", str(tmp_path / "graded"))
    return ci.grade_runs(
        bench=tmp_path,
        python="py",
        work=tmp_path / "work",
        judge_model="claude-opus-5-5",
        budget_minutes=10,
        call=bench,
    )


def test_a_crashed_suite_does_not_stop_the_next(tmp_path):
    bench = Bench({"everyday": 1})
    assert run(tmp_path, bench) == ["everyday (repetition 1) exited 1"]
    assert len(bench.commands) == 2
    assert all("--no-grade" in c and "gaiacpp" in c for c in bench.commands)
    assert bench.commands[1][bench.commands[1].index("--tasks") + 1] == (
        "dev-01-fix-test"
    )


def test_suites_past_the_time_limit_are_reported_not_dropped(tmp_path):
    ticks = iter([0, 0, 601, 601])
    problems = run(tmp_path, Bench(), clock=lambda: next(ticks))
    assert len(problems) == 1 and problems[0].startswith("developer")


def test_the_agent_never_starts_beside_a_credential(tmp_path, monkeypatch):
    monkeypatch.setenv("KW_ANSWERS_PASSPHRASE", "x")
    with pytest.raises(ci.CIError, match="KW_ANSWERS_PASSPHRASE"):
        run(tmp_path, Bench())


def test_the_agent_cannot_reach_the_later_steps(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_ENV", "somewhere")
    code = ci._call(
        [sys.executable, "-c", "import os, sys; sys.exit('GITHUB_ENV' in os.environ)"],
        tmp_path,
        60,
    )
    assert code == 0


def test_a_command_past_its_time_is_stopped(tmp_path):
    assert (
        ci._call([sys.executable, "-c", "import time; time.sleep(60)"], tmp_path, 1)
        == -1
    )


def test_grading_prints_only_the_runners_own_error_line(tmp_path, monkeypatch, capsys):
    bench = Bench({"grade everyday": 1}, "the answer is 42\nERROR: the judge is down\n")
    run(tmp_path, bench)
    problems = grade(tmp_path, bench, monkeypatch)
    assert problems == [
        "grading everyday (repetition 1) exited 1: the judge is down",
    ]
    assert "42" not in capsys.readouterr().out + str(problems)


def test_grading_with_nothing_recorded_is_an_error(tmp_path, monkeypatch):
    with pytest.raises(ci.CIError, match="No recorded run"):
        grade(tmp_path, Bench(), monkeypatch)


# --- report -------------------------------------------------------------------


def make_report(tmp_path, **over):
    args = dict(
        work=tmp_path / "work",
        out=tmp_path / "out",
        model=MODEL,
        judge_model="claude-opus-5-5",
        tier="full",
        suites=SUITES,
    )
    return ci.report(**{**args, **over})


def test_a_run_becomes_the_summary_file_and_a_table(tmp_path, monkeypatch):
    bench = Bench()
    ci._save_minutes(tmp_path / "work", setup=6)
    run(tmp_path, bench, repetitions=2)
    assert grade(tmp_path, bench, monkeypatch) == []
    text = make_report(tmp_path)
    assert ci.check_files(tmp_path / "out") == ["pc-evals-summary.json"]
    data = json.loads((tmp_path / "out" / "pc-evals-summary.json").read_text())
    assert (data["tier"], data["harness"], data["agent_model"]) == (
        "full",
        "gaiacpp",
        MODEL,
    )
    assert data["audit"] is None and data["minutes"]["setup"] == 6
    assert "| developer | 1/2 |" in text and "| **All** |" in text
    assert "| dev-01-fix-test | 2/2 |" in text


def test_a_run_missing_a_suite_is_not_a_full_run(tmp_path, monkeypatch):
    bench = Bench()
    run(tmp_path, bench)
    grade(tmp_path, bench, monkeypatch)
    make_report(tmp_path, suites=[*SUITES, {"suite": "smoke", "tasks": None}])
    data = json.loads((tmp_path / "out" / "pc-evals-summary.json").read_text())
    assert data["tier"] == "partial"


def test_a_result_from_another_model_is_not_published(tmp_path, monkeypatch):
    bench = Bench()
    run(tmp_path, bench)
    grade(tmp_path, bench, monkeypatch)
    with pytest.raises(ci.CIError, match="Nothing is published"):
        make_report(tmp_path, model="Other-GGUF")
    assert not (tmp_path / "out").exists()


# --- history ------------------------------------------------------------------


def test_history_keeps_only_comparable_full_runs(tmp_path):
    current = tmp_path / "current"
    current.mkdir()
    now = json.loads((FIXTURES / "files" / "pc-evals-summary.json").read_text())
    (current / "pc-evals-summary.json").write_text(json.dumps(now))
    earlier = {
        1: now,
        2: {**now, "tier": "partial"},
        3: {**now, "agent_model": "Other-GGUF"},
        4: {**now, "skipped": "POOL_BUSY", "tasks": [], "agent_model": None},
        5: now,
    }

    def gh(*args):
        if args[0] == "run":
            folder = Path(args[args.index("-D") + 1])
            folder.mkdir(parents=True)
            text = json.dumps(earlier[int(args[2])])
            (folder / "pc-evals-summary.json").write_text(text)
            return ""
        if args[1].endswith("/artifacts?per_page=100"):
            run_id = int(args[1].split("/")[-2])
            return json.dumps(
                {"artifacts": [{"name": ci.SUMMARY_ARTIFACT, "expired": run_id == 5}]}
            )
        assert "branch=main" in args[1]
        runs = [
            {"id": i, "created_at": f"2026-12-0{i}T18:23:00Z"} for i in (9, *earlier)
        ]
        return json.dumps({"workflow_runs": runs})

    kept = ci.fetch_history(
        repo="amd/gaia", run_id="9", current=current, dest=tmp_path / "h", gh=gh
    )
    assert kept == 1
    assert [p.name for p in (tmp_path / "h").iterdir()] == ["20261201T182300Z"]
    argv = ["stability", "--history", str(tmp_path / "h"), "--current", str(current)]
    assert contract.main([*argv, "--out", str(tmp_path / "s.json")]) == 0


# --- check --------------------------------------------------------------------


@pytest.fixture
def upload(tmp_path):
    folder = tmp_path / "upload"
    shutil.copytree(FIXTURES / "files", folder)
    return folder


def edit(folder, change):
    path = folder / "pc-evals-summary.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_the_three_contract_files_may_upload(upload):
    assert ci.check_files(upload) == sorted(ci.CONTRACT_FILES)


@pytest.mark.parametrize(
    "name", ["scorecard.json", "judge-input.txt", "sub/pc-evals-summary.json"]
)
def test_any_other_file_stops_the_upload(upload, name):
    (upload / name).parent.mkdir(exist_ok=True)
    (upload / name).write_text("{}")
    with pytest.raises(ci.CIError, match="Nothing is uploaded"):
        ci.check_files(upload)


def test_an_empty_folder_is_an_error(tmp_path):
    with pytest.raises(ci.CIError, match="empty"):
        ci.check_files(tmp_path)


def test_free_text_and_unknown_keys_stop_the_upload_unquoted(upload):
    edit(upload, lambda d: d["tasks"][0].update(status="The answer is 42"))
    with pytest.raises(ci.CIError, match="not an identifier") as e:
        ci.check_files(upload)
    assert "42" not in str(e.value)
    edit(upload, lambda d: d["tasks"][0].update(status="PASS", note="x"))
    with pytest.raises(ci.CIError, match="outside the contract"):
        ci.check_files(upload)


def test_a_credential_stops_the_upload(upload, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "halo-1")
    with pytest.raises(ci.CIError, match="credential"):
        ci.check_files(upload)


def _hang(cmd, **kwargs):
    # Without a timeout the real command would block forever.
    raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])


def test_a_gh_command_that_hangs_is_a_named_error(monkeypatch):
    monkeypatch.setattr(ci.subprocess, "run", _hang)
    with pytest.raises(ci.CIError, match="`gh api x` did not finish within 300 s"):
        ci._gh("api", "x")


def test_a_run_that_cannot_be_stopped_is_a_named_error(monkeypatch):
    monkeypatch.setattr(ci, "os", types.SimpleNamespace(name="nt"))
    monkeypatch.setattr(ci.subprocess, "run", _hang)
    with pytest.raises(ci.CIError, match="process 7 within 60 s"):
        ci._kill_tree(types.SimpleNamespace(pid=7))
