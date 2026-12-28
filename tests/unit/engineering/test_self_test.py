# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Real local Git export, recorded outcomes and synthetic follow-up checks."""

import json
import subprocess
from pathlib import Path

import pytest

from gaia.engineering import checks, coder, publication, self_test
from gaia.engineering.findings import MAIL_HTTP, Finding, Findings
from gaia.engineering.repairs import Repairs
from gaia.engineering.repository import Repository
from gaia.engineering.service import EngineeringService


@pytest.fixture
def tests(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    service = EngineeringService(tmp_path / "user", developer_mode=True)
    remote = tmp_path / "fixture"
    remote.mkdir()
    (remote / "fixture").write_text("fake source")
    for op in (["init", "-q"], ["add", "fixture"], ["commit", "-qm", "example"]):
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid", *op],
            cwd=remote,
            check=True,
            capture_output=True,
        )
    (remote / "ignored").write_text("private-8934")
    service.repository = Repository(tmp_path / "cache", remote=str(remote))
    monkeypatch.setattr(
        checks, "mail_privacy", lambda folder: checks.Check("mail_privacy", "passed", 1)
    )
    return self_test.SelfTests(Repairs(service))


def test_clean_source_and_each_scenario_in_a_disposable_profile(tests, monkeypatch):
    homes = set()

    def exercise(folder, names, env):
        assert (folder / "fixture").read_text() == "fake source"
        assert not (folder / "ignored").exists() and not (folder / ".git").exists()
        assert names[0] in self_test.CASES.values()
        assert "FIREWORKS_API_KEY" not in env and "GH_TOKEN" not in env
        homes.add(env["HOME"])
        return checks.Check("pytest", "passed", 4)

    monkeypatch.setattr(checks, "python_tests", exercise)
    result = tests.run()
    assert result["status"] == "passed" and not result["findings"]
    assert tests.list() == [result]
    assert len(homes) == len(self_test.CASES)
    assert not any(Path(p).exists() for p in homes)
    assert [item["suite"] for item in result["checks"]] == [
        "mail_privacy",
        *self_test.CASES,
    ]


def test_quick_repair_prioritizes_the_host_probe_and_merges_duplicate_findings(
    tests, monkeypatch
):
    jobs = []

    def repair(record, task, **kwargs):
        jobs.append(record["case"])
        assert "without the message ID" in task and "private-8934" not in task
        assert "read_email" in task and "caplog.text" in task
        assert "get_thread" not in task and "three-message" not in task
        assert "assertion in tests/" not in task
        assert kwargs["run_tests"] is True

    monkeypatch.setattr(tests.repairs, "repair", repair)
    monkeypatch.setattr(
        checks,
        "mail_privacy",
        lambda folder: checks.Check("mail_privacy", "assertion", 0, 1),
    )
    monkeypatch.setattr(
        checks, "python_tests", lambda *args: checks.Check("pytest", "assertion", 0, 1)
    )
    result = tests.run("quick", repair=True)
    assert result["status"] == "failed" and jobs == ["mail-read"]
    assert result["findings"] == [
        "mail-read/failed",
        "developer/failed",
        "inbox/failed",
        "mail-thread/failed",
        "skills/failed",
    ]
    assert not self_test.reproduce(checks.Check("mail_privacy", "unavailable"), [])


def test_failed_thread_suite_targets_threads_when_the_message_probe_passes(
    tests, monkeypatch
):
    tasks = []

    def exercise(folder, names, env):
        if names == ["tests/unit/agents/tools/test_email_thread_tools.py"]:
            return checks.Check("pytest", "assertion", failed=1)
        return checks.Check("pytest", "passed", passed=1)

    def repair(record, task, **kwargs):
        tasks.append((record["case"], task))

    monkeypatch.setattr(checks, "python_tests", exercise)
    monkeypatch.setattr(tests.repairs, "repair", repair)
    result = tests.run("quick", repair=True)
    assert result["findings"] == ["mail-thread/failed"]
    assert len(tasks) == 1 and tasks[0][0] == "mail-thread"
    task = tasks[0][1]
    assert "get_thread" in task and "test_email_thread_tools.py" in task
    assert "get_message" not in task


@pytest.mark.parametrize(
    ("code", "operation", "case"),
    [
        ("mail-thread/disclosure", "get_thread", "mail-thread"),
        ("mail-thread/http-404", "get_thread", "mail-thread"),
        ("inbox/disclosure", "list_inbox", "inbox"),
        ("mail-search/disclosure", "search_email", "mail-read"),
    ],
)
def test_http_diagnosis_reaches_the_worker_without_request_details(
    tests, monkeypatch, code, operation, case
):
    calls = []
    probe = "gmail" if code == "mail-thread/disclosure" else ""
    monkeypatch.setattr(
        checks,
        "mail_privacy",
        lambda folder: checks.MailFailure(
            "mail_privacy", "assertion", failed=1, finding=code, mail_probe=probe
        ),
    )
    monkeypatch.setattr(
        checks, "python_tests", lambda *args: checks.Check("pytest", "passed", 1)
    )
    monkeypatch.setattr(
        tests.repairs,
        "repair",
        lambda record, task, **kw: calls.append((record["case"], task)),
    )
    result = tests.run("quick", repair=True)
    assert result["findings"] == [code]
    assert len(calls) == 1 and calls[0][0] == case and case in checks.CASES
    assert "httpx" in calls[0][1] and "private-8934" not in calls[0][1]
    assert MAIL_HTTP[code] in calls[0][1] and operation in calls[0][1]
    assert "returns None" not in calls[0][1]
    if probe:
        assert "GMAIL_API_BASE" in calls[0][1]
        assert "diagnostic output" in calls[0][1]
    assert json.loads((tests.repairs.service.root / "findings.json").read_text()) == {
        code: 1
    }


@pytest.mark.parametrize(
    ("code", "method"),
    [
        ("mail-read/disclosure", "read_email"),
        ("mail-thread/disclosure", "get_thread"),
        ("mail-read/http-404", "read_email"),
        ("mail-thread/http-404", "get_thread"),
        ("inbox/disclosure", "list_inbox"),
        ("mail-search/disclosure", "search_email"),
        ("mail-thread/empty-guidance", "get_thread"),
        ("mail-thread/read-limit", "get_thread"),
        ("mail-read/read-limit", "read_email"),
    ],
)
def test_deferred_repair_and_draft_keep_the_mail_reproduction(
    tests, monkeypatch, code, method
):
    monkeypatch.setattr(
        checks,
        "mail_privacy",
        lambda folder: checks.MailFailure(
            "mail_privacy", "assertion", failed=1, finding=code
        ),
    )
    monkeypatch.setattr(
        checks, "python_tests", lambda *args: checks.Check("pytest", "passed", 1)
    )
    result = tests.run("quick", repair=False)
    assert result["findings"] == [code] and not tests.repairs.list()
    (item,) = Findings(tests.repairs.service.root).list()
    assert item["code"] == code
    calls = []
    monkeypatch.setattr(tests.repairs.workers, "start", lambda name, job: job())
    monkeypatch.setattr(
        tests.repairs, "repair", lambda record, task, **kw: calls.append((record, task))
    )
    tests.repairs.start(
        Finding.from_code(item["code"]), "gaia", "test", run_tests=False
    )
    ((record, task),) = calls
    assert task == item["task"]
    record.update(checks=[dict(suite="pytest", status="passed", passed=3, failed=0)])
    title, body = publication._description(record)
    prompt = coder.brief(task)
    if code.endswith(("/read-limit", "/empty-guidance")):
        for text in (body, task, prompt):
            assert method in text and "synthetic" in text and "private-8934" not in text
            assert "404" not in text and "MockTransport" not in text
            if code.endswith("/empty-guidance"):
                assert "empty thread" in text and "'me'" in text
                assert "listing" in text and "long" in text
            else:
                assert "1000" in text and "new turn" in text
                if method == "get_thread":
                    assert "'3'" in text and "900" in text
        return
    for text in (body, task, prompt):
        assert MAIL_HTTP[code] in text and method in text and "MockTransport" in text
        if method == "search_email":
            assert "ConnectError" in text and "404" not in text
        else:
            assert "HTTP 404" in text
        assert "returns None" not in text and "three-message" not in text
        assert "private-8934" not in text
    assert "GmailReadBackend" in prompt
    if method != "list_inbox":
        assert "OutlookReadBackend" in prompt
    if method in ("list_inbox", "search_email"):
        assert "Dispatch read_email" not in prompt
        assert "message_id='m1'" not in prompt
    assert "private-8934" not in title


def test_only_reproduced_faults_become_repairs(tests, monkeypatch):
    started = []

    def repair(record, task, **kwargs):
        assert kwargs["run_tests"] is True and record["coder"] == "gaia"
        assert record["case"] == "inbox"
        assert "test_mail_service.py" in task and "private-8934" not in task
        started.append(record)

    monkeypatch.setattr(tests.repairs, "repair", repair)

    def exercise(folder, names, env):
        if names[0] == self_test.CASES["developer"]:
            return checks.Check("pytest", "unavailable")
        return checks.Check("pytest", "assertion", 0, 1)

    monkeypatch.setattr(checks, "python_tests", exercise)
    result = tests.run(repair=True)
    assert result["status"] == "failed"
    assert result["findings"] == [
        "inbox/failed",
        "mail-read/failed",
        "mail-thread/failed",
        "skills/failed",
    ]
    assert len(started) == 1 and result["base"] == started[0]["expected_base"]
    assert result["fix_id"] == started[0]["fix_id"]
    assert len(Findings(tests.repairs.service.root).list()) == 4


def test_layout_diagnosis_is_finite_and_requires_evidence(tests, monkeypatch):
    monkeypatch.setattr(
        self_test.visual, "check_ui", lambda *a: [checks.Check("ui", "failed", 5, 1)]
    )
    result = tests.run("ui")
    assert not result["findings"]
    monkeypatch.setattr(
        self_test.visual,
        "assessments",
        lambda p: [dict(scene="phone-dark", issues=["layout"])],
    )
    result = tests.run("ui")
    assert result["status"] == "failed" and "fix_id" not in result
    assert result["findings"] == ["interface/layout"]


def test_browser_and_vitest_regressions_use_closed_source_hints_only():
    failed = checks.Check("ui", "failed", 4, 2)
    fake = dict(scene="private-title", issues=["heading"], url="private-1")
    match = dict(scene="developer-dark", issues=["heading", "layout"], text="private-2")
    finding = self_test.reproduce(failed, [match])
    prompt = self_test.regression(finding, [fake, match])
    assert "DeveloperSettings.tsx" in prompt and "#developer-mode-title" in prompt
    assert "dark" in prompt and "private" not in prompt
    assert (
        self_test.reproduce(failed, [dict(issues=["keyboard"])]).code
        == "interface/accessibility"
    )
    assert (
        self_test.reproduce(failed, [dict(issues=["theme"])]).code == "interface/failed"
    )
    assert not self_test.reproduce(checks.Check("vitest", "failed"), [])
    test = self_test.reproduce(checks.Check("vitest", "assertion", 10, 1), [])
    assert self_test.UI_TEST in self_test.regression(test)


@pytest.mark.parametrize(
    "name,size", [("phone-light", "390x844"), ("chat-dark", "1280x800")]
)
def test_composer_obstruction_guides_the_worker_to_the_rendered_control(
    tests, monkeypatch, name, size
):
    tasks = []
    scene = dict(scene=name, issues=["layout", "composer"])
    monkeypatch.setattr(
        self_test.visual, "check_ui", lambda *a: [checks.Check("ui", "failed", 5, 1)]
    )
    monkeypatch.setattr(self_test.visual, "assessments", lambda p: [scene])
    monkeypatch.setattr(
        tests.repairs, "repair", lambda record, task, **kw: tasks.append(task)
    )
    result = tests.run("ui", repair=True)
    assert result["findings"] == ["composer/layout"]
    job = tests.repairs.get(result["fix_id"])
    assert job["finding"] == "composer/layout" and job["case"] == "interface"
    (task,) = tasks
    assert size in task and "last reply" in task
    assert "components/Composer.tsx" in task and "Composer.test.tsx" in task
    assert "window.innerWidth" in task and "MessageBubble" not in task
    assert "long synthetic labels" not in task
    assert task == self_test.regression(
        Finding("composer", "layout"), [dict(scene, text="private", width=12345)]
    )
    assert "private" not in task and "12345" not in task


@pytest.mark.parametrize(
    "scene,signal,code,marker",
    [
        ("phone-dark", "composer", "composer/layout", "last reply"),
        ("developer-light", "heading", "developer-ui/layout", "#developer-mode-title"),
    ],
)
def test_deferred_browser_repair_and_submission_keep_the_same_exercise(
    tests, monkeypatch, scene, signal, code, marker
):
    observation = dict(scene=scene, issues=["layout", signal])
    monkeypatch.setattr(
        self_test.visual, "check_ui", lambda *a: [checks.Check("ui", "failed", 5, 1)]
    )
    monkeypatch.setattr(self_test.visual, "assessments", lambda p: [observation])
    result = tests.run("ui", repair=False)
    assert result["findings"] == [code] and not tests.repairs.list()
    root = tests.repairs.service.root
    assert json.loads((root / "findings.json").read_text()) == {code: 1}
    (item,) = Findings(root).list()
    calls = []
    monkeypatch.setattr(tests.repairs.workers, "start", lambda name, job: job())
    monkeypatch.setattr(
        tests.repairs, "repair", lambda record, task, **kw: calls.append((record, task))
    )
    finding = Finding.from_code(item["code"])
    tests.repairs.start(finding, "gaia", "test", run_tests=False)
    ((job, task),) = calls
    assert job["finding"] == code and task == item["task"]
    job.update(checks=[dict(suite="ui", status="passed", passed=6, failed=0)])
    _, body = publication._description(job)
    for text in (task, body, self_test.regression(finding, [observation])):
        assert marker in text and "long synthetic labels" not in text


def test_refuse_arbitrary_suite_and_stop_on_opt_out(tests, monkeypatch):
    with pytest.raises(ValueError):
        tests.run("private-command")
    with pytest.raises(ValueError):
        tests.get("../private")

    def opt_out(*args):
        monkeypatch.setenv("GAIA_DEVELOPER_MODE", "0")
        return checks.Check("pytest", "assertion", 0, 1)

    monkeypatch.setattr(checks, "python_tests", opt_out)
    result = tests.run(repair=True)
    assert result["status"] == "error"
    assert [item["suite"] for item in result["checks"]] == ["mail_privacy", "developer"]
    assert not result["findings"] and not list(tests.repairs.root.glob("*.json"))
    with pytest.raises(PermissionError):
        tests.run()


def test_private_exception_is_not_a_defect_report(tests, monkeypatch):
    def fail(*a):
        raise ValueError("private-8934")

    monkeypatch.setattr(checks, "python_tests", fail)
    result = tests.run(repair=True)
    assert "private-8934" not in json.dumps(tests.list())
    assert result["status"] == "error" and "fix_id" not in result
