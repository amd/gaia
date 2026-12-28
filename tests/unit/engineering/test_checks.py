# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A model response, a skipped suite or a screenshot alone cannot certify a repair."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from gaia.engineering import checks, coder, visual
from gaia.engineering.findings import MAIL_HTTP, Finding
from gaia.engineering.isolation import Workers
from gaia.engineering.repairs import Repairs, _correction_reason, can_correct
from gaia.engineering.service import EngineeringService


@pytest.mark.parametrize(
    "names",
    [
        ("src/gaia/app.py",),
        ("src/gaia/apps/webui/src/app.tsx",),
        ("cpp/src/agent.cpp", "tests/unit/test_example.py"),
        ("hub/skills/inbox-triage/SKILL.md",),
        ("tests/unit/test_example.py",),
    ],
)
def test_a_real_regression_check_is_required(names):
    with pytest.raises(ValueError, match="regression"):
        checks.plan(SimpleNamespace(files=names))


def test_inbox_skill_repair_avoids_connector_instructions_and_private_examples():
    finding = Finding.feedback(
        "Duplicate replies from person-884 in the inbox triage skill"
    )
    assert finding.code == "inbox-skill/duplicate"
    task = coder.brief(finding.task())
    assert "hub/skills/inbox-triage/SKILL.md" in task
    assert "thread" in task and "tests/unit/" in task
    assert "join(text.split())" in task
    assert all(
        name not in task for name in ("person-884", "MailService", "mail_tools.cpp")
    )
    assert "MailService" in coder.brief(Finding("inbox", "duplicate").task())
    reason = _correction_reason(
        dict(
            status="checking",
            attempts=1,
            finding=finding.code,
            checks=[dict(suite="pytest", status="assertion", error="private-marker")],
        )
    )
    assert "whitespace" in reason and "Do not add another test file" in reason
    assert "private-marker" not in reason


def test_protected_suite_rejection_does_not_ask_for_more_tests_or_quote_output():
    check = dict(suite="regression", status="changed_test", error="private-marker")
    job = dict(status="failed_checks", attempts=1, checks=[check])
    reason = _correction_reason(job)
    assert "Restore" in reason and "new tests/unit/test_*.py" in reason
    assert "expected literal" in reason
    assert "expected literal" not in _correction_reason(dict(job, case="developer"))
    assert "expected literal" not in _correction_reason(
        dict(job, finding="inbox-skill/duplicate")
    )
    assert "private-marker" not in reason
    assert _correction_reason(dict(job, attempts=2)) is None
    check["status"] = "no_tests"
    assert "no runnable" in _correction_reason(job)


@pytest.mark.parametrize(
    "source",
    [
        {"finding": "composer/layout"},
        {"finding": "developer-ui/layout"},
        {"case": "interface"},
    ],
)
def test_deferred_browser_correction_preserves_the_original_suite(source):
    reason = _correction_reason(
        dict(
            status="failed_checks",
            attempts=1,
            **source,
            checks=[dict(suite="regression", status="changed_test")],
        )
    )
    assert "Restore" in reason and ".test.tsx" in reason
    assert "expected literal" not in reason and "Python" not in reason


def test_missing_mail_identifier_is_checked_on_the_export_only(tmp_path):
    # The installed service cannot stand in for a missing candidate module.
    assert checks.mail_privacy(tmp_path).status == "failed"
    source = Path(__file__).resolve().parents[3]
    assert checks.mail_privacy(source) == checks.Check("mail_privacy", "passed", 1)


@pytest.mark.parametrize("area", ["mail-read", "mail-thread"])
@pytest.mark.parametrize("symptom", ["disclosure", "http-404"])
def test_rejected_delivery_keeps_only_the_operation_and_a_fixed_correction(
    tmp_path, monkeypatch, area, symptom
):
    code = area + "/" + symptom
    monkeypatch.setattr(checks, "run", lambda *args: ("passed", code))
    check = checks.mail_privacy(tmp_path)
    assert isinstance(check, checks.MailFailure) and check.finding == code
    reason = _correction_reason(
        dict(
            status="failed_checks",
            attempts=1,
            checks=[dict(vars(check), error="private-marker")],
        )
    )
    assert "httpx" in reason and "MockTransport" in reason
    assert "404" in reason and "returns None" not in reason
    assert ("get_thread" if area == "mail-thread" else "read_email") in reason
    assert "private-marker" not in reason
    monkeypatch.setattr(
        checks, "run", lambda *args: ("passed", code + " private-marker")
    )
    assert checks.mail_privacy(tmp_path) == checks.Check("mail_privacy", "failed")


@pytest.mark.parametrize("code", sorted(MAIL_HTTP))
def test_daily_proposal_receives_the_newly_diagnosed_mail_exercise(code):
    check = dict(
        suite="mail_privacy", status="assertion", finding=code, error="private-marker"
    )
    job = dict(
        status="failed_checks", attempts=1, finding="mail-read/failed", checks=[check]
    )
    reason = _correction_reason(job)
    assert reason == Finding.from_code(code).task()
    assert "private-marker" not in reason and "returns None" not in reason
    if code.endswith("/disclosure"):
        assert "[mail request]" in reason and "unrelated logging" in reason
    # The worker already received the hints if it started with this diagnosis.
    assert _correction_reason(dict(job, finding=code)) == MAIL_HTTP[code]
    for invalid in (code + " private-marker", "source", [], None):
        check["finding"] = invalid
        assert _correction_reason(job) is None


def test_rejected_thread_with_no_error_is_a_thread_failure(monkeypatch):
    probe = checks.MAIL_READ_PROBE.replace(
        "result = read(service, key, method)",
        "result = read(service, key, method)\n"
        '        if method == "get_thread": result.pop("error", None)',
    )
    monkeypatch.setattr(checks, "MAIL_READ_PROBE", probe)
    check = checks.mail_privacy(Path(__file__).resolve().parents[3])
    assert check.status == "assertion" and check.finding == "mail-thread/http-404"


def _probe_with_failure(monkeypatch, hook):
    boundary = "from gaia import mail_service"
    probe = checks.MAIL_READ_PROBE.replace(boundary, boundary + "\n" + hook)
    monkeypatch.setattr(checks, "MAIL_READ_PROBE", probe)
    result = checks.mail_privacy(Path(__file__).resolve().parents[3])
    assert isinstance(result, checks.MailFailure)
    return result


@pytest.mark.parametrize(
    ("method", "used", "fault", "area"),
    [
        ("read_email", 1000, "echo", "mail-read"),
        ("get_thread", 1000, "echo", "mail-thread"),
        ("get_thread", 900, "echo", "mail-thread"),
        ("get_thread", 900, "erase", "mail-thread"),
        ("read_email", 1000, "erase", "mail-read"),
        ("read_email", 1000, "remove-counts", "mail-read"),
        ("get_thread", 1000, "remove-counts", "mail-thread"),
        ("get_thread", 900, "remove-counts", "mail-thread"),
        ("get_thread", 900, "wrong-count", "mail-thread"),
        ("get_thread", 900, "remove-recovery", "mail-thread"),
    ],
)
def test_read_refusals_omit_ids_but_keep_unrelated_budget_text(
    monkeypatch, method, used, fault, area
):
    # A repair scrubbed a short identifier from the entire refusal, including
    # the number of messages and the available budget, even in ID-free text.
    hook = f"""
dispatch = mail_service.MailService.dispatch
def inject(self, method, payload):
    result = dispatch(self, method, payload)
    if method == {method!r} and result.get("turn_budget_exhausted") and self._email_turn_body_chars == {used}:
        args = payload["args"]
        key = args.get("message_id", args.get("thread_id"))
        if {fault!r} == "echo":
            print(key)
        elif {fault!r} == "remove-counts":
            result["error"] = result["error"].replace("1000 of 1000", "").replace("3 messages", "")
        elif {fault!r} == "wrong-count":
            result["error"] = result["error"].replace("100 of", "1100 of")
        elif {fault!r} == "remove-recovery":
            result["error"] = result["error"].replace("new turn", "")
        else:
            result["error"] = result["error"].replace(key, "[id omitted]")
    return result
mail_service.MailService.dispatch = inject
"""
    check = _probe_with_failure(monkeypatch, hook)
    assert check.finding == area + "/read-limit" and not check.mail_probe
    job = dict(
        status="failed_checks", attempts=1, finding=check.finding, checks=[vars(check)]
    )
    reason = _correction_reason(job)
    assert "refusal" in reason and "counts" in reason and method in reason
    assert "1000" in reason and "404" not in reason
    for invalid in ("mail-search/read-limit", "inbox/read-limit", area + "/other"):
        assert (
            _correction_reason(dict(job, checks=[dict(vars(check), finding=invalid)]))
            is None
        )


@pytest.mark.parametrize("fault", ["erase", "replace"])
def test_empty_thread_guidance_check_is_specific_to_threads(monkeypatch, fault):
    hook = f"""
dispatch = mail_service.MailService.dispatch
def inject(self, method, payload):
    result = dispatch(self, method, payload)
    if method == "get_thread" and {fault!r} == "replace" and "no messages" in result.get("error", ""):
        result["error"] = "Something went wrong."
    elif method == "get_thread" and payload["args"]["thread_id"] == "me":
        result["error"] = result["error"].replace("me", "[id omitted]")
    return result
mail_service.MailService.dispatch = inject
"""
    check = _probe_with_failure(monkeypatch, hook)
    assert check.finding == "mail-thread/empty-guidance" and not check.mail_probe
    job = dict(status="failed_checks", attempts=1, checks=[vars(check)])
    assert "empty thread" in _correction_reason(job)
    assert (
        _correction_reason(
            dict(job, checks=[dict(vars(check), finding="mail-read/empty-guidance")])
        )
        is None
    )


@pytest.mark.parametrize("provider", ["gmail", "graph"])
def test_only_a_fixed_probe_name_can_guide_a_log_correction(
    tmp_path, monkeypatch, provider
):
    code = "mail-thread/disclosure"
    monkeypatch.setattr(checks, "run", lambda *args: ("passed", response))
    for invalid in (
        "private-marker",
        provider + " private-marker",
        provider + "\nprivate-marker",
        "",
    ):
        response = f"{code}:{invalid}"
        assert checks.mail_privacy(tmp_path).status == "failed"
    response = f"mail-read/http-404:{provider}"
    assert checks.mail_privacy(tmp_path).status == "failed"
    response = f"{code}:{provider}"
    result = checks.mail_privacy(tmp_path)
    assert result.finding == code and result.mail_probe == provider
    check = dict(vars(result), error="private-marker")
    job = dict(status="failed_checks", attempts=1, finding=code, checks=[check])
    reason = _correction_reason(job)
    assert MAIL_HTTP[code] in reason and "private-marker" not in reason
    assert provider.upper() + "_API_BASE" in reason
    for invalid in ("private-marker", provider + " private-marker", [], None):
        check["mail_probe"] = invalid
        assert _correction_reason(job) is None


@pytest.mark.parametrize(
    ("condition", "finding", "log_probe"),
    [
        ("isinstance(key, list)", "mail-read/disclosure", ""),
        (
            'method == "get_thread" and "Gmail" in backend',
            "mail-thread/disclosure",
            "gmail",
        ),
        ('method == "get_thread" and "/" in key', "mail-thread/disclosure", "graph"),
        ('method == "list_inbox"', "inbox/disclosure", "gmail"),
        (
            'method == "search_email" and "Outlook" in backend',
            "mail-search/disclosure",
            "graph",
        ),
    ],
)
def test_mail_probe_catches_leaks_beyond_plain_gmail_ids(
    monkeypatch, condition, finding, log_probe
):
    # Plant a leak at the service boundary in the disposable interpreter.
    # During listing the private ID is known only to the transport.
    hook = f"""
dispatch = mail_service.MailService.dispatch
def inject(self, method, payload):
    result = dispatch(self, method, payload)
    args = payload["args"]
    key = args.get("message_id", args.get("thread_id", args.get("query")))
    backend = type(getattr(self, "_email_backend", None)).__name__
    if {condition}:
        print(key if key else last_request)
    return result
mail_service.MailService.dispatch = inject
send = httpx.Client.send
def observe(self, request, **kwargs):
    global last_request
    last_request = request.url
    return send(self, request, **kwargs)
httpx.Client.send = observe
"""
    check = _probe_with_failure(monkeypatch, hook)
    assert check.finding == finding
    assert check.mail_probe == log_probe
    reason = _correction_reason(
        dict(status="failed_checks", attempts=1, checks=[vars(check)])
    )
    assert "MockTransport" in reason and "synthetic" in reason
    if log_probe:
        assert log_probe.upper() + "_API_BASE" in reason
        assert "diagnostic output" in reason


@pytest.mark.parametrize(
    "boundary",
    ['logging.getLogger("httpx").info(sentinel)', "client.get(graph.GRAPH_API_BASE"],
)
def test_unobservable_http_logging_cannot_certify_or_prompt_a_message_fix(
    monkeypatch, boundary
):
    probe = checks.MAIL_READ_PROBE.replace(
        boundary,
        'logging.getLogger("httpx").disabled = True\n        ' + boundary,
    )
    monkeypatch.setattr(checks, "MAIL_READ_PROBE", probe)
    check = checks.mail_privacy(Path(__file__).resolve().parents[3])
    assert check == checks.Check("mail_privacy", "unavailable")
    assert not _correction_reason(
        dict(status="failed_checks", attempts=1, checks=[vars(check)])
    )


def test_mail_privacy_correction_describes_the_contract_without_process_output():
    reason = _correction_reason(
        dict(
            status="failed_checks",
            attempts=1,
            checks=[
                dict(
                    suite="mail_privacy", status="assertion", message="private-marker"
                ),
                dict(suite="pytest", status="passed"),
            ],
        )
    )
    assert "without the message ID" in reason
    assert "private-marker" not in reason
    crashed = _correction_reason(
        dict(
            status="failed_checks",
            attempts=1,
            checks=[
                dict(suite="mail_privacy", status="failed", message="private-value")
            ],
        )
    )
    assert "invalid ID types" in crashed and "private-value" not in crashed


@pytest.mark.parametrize(
    "source",
    [
        "src/gaia/mail_service.py",
        "src/gaia/agents/tools/email_tools.py",
        "src/gaia/agents/tools/_email/__init__.py",
        "src/gaia/agents/tools/_email/graph.py",
    ],
)
def test_mail_changes_cover_both_read_operations(source):
    suites = [checks.CASES["mail-read"], checks.CASES["mail-thread"]]
    repo = SimpleNamespace(repo="fixture", git=lambda *a, **kw: "\0".join(suites))
    snapshot = SimpleNamespace(files=[source], base="main")
    assert checks._mail_sources(snapshot.files)
    assert not checks._mail_sources(["src/gaia/agents/tools/_email_other/file.py"])
    assert checks.paired_tests(repo, snapshot) == sorted(suites)
    suites.append("tests/unit/test_email_id_redaction.py")
    assert checks.paired_tests(repo, snapshot) == sorted(suites)


def test_allowlisted_host_plans_use_only_matching_test_files():
    plan = checks.plan(
        SimpleNamespace(
            files=(
                "src/gaia/developer_mode.py",
                "tests/unit/test_example.py",
                "cpp/src/agent.cpp",
                "cpp/tests/test_example.cpp",
                "src/gaia/apps/webui/src/app.tsx",
                "src/gaia/apps/webui/src/app.test.tsx",
            )
        )
    )
    assert plan == dict(
        pytest=["tests/unit/test_example.py"],
        gtest=["cpp/tests/test_example.cpp"],
        ui=True,
        vitest=["src/app.test.tsx"],
    )


def test_existing_api_contract_also_runs_for_a_developer_setting_change():
    test = "tests/unit/chat/ui/test_server.py"
    companion = "tests/unit/test_developer_mode.py"
    files = ("src/gaia/developer_mode.py", "tests/unit/test_regression.py")
    candidate = SimpleNamespace(base="a" * 40, files=files, diff="")
    selected = checks.plan(candidate)
    repo = SimpleNamespace(
        repo="cache",
        git=lambda *args, **kwargs: "\0".join(
            [test, companion, "tests/unit/unrelated.py"]
        ),
    )
    checks.include_existing(repo, candidate, selected)
    assert set(selected["pytest"]) == {
        files[1],
        companion,
        test + "::TestDeveloperModeSetting",
    }


@pytest.mark.parametrize(
    "replacement",
    [
        "assert True",
        "pass",
        "assert task.count >= 0",
        "assert other.count == 0",
        "assert task.count == False",
        "assert task.count == 0 or True",
        "return\n    assert task.count == 0",
    ],
)
def test_a_behavior_change_cannot_remove_or_weaken_the_existing_test(replacement):
    original = "def test_contract():\n    assert task.count == 1"
    assert (
        checks._contract(original)[0]
        != checks._contract("def test_contract():\n    " + replacement)[0]
    )
    assert checks._contract(original)[0] == checks._contract(original[:-1] + "0")[0]


@pytest.mark.parametrize(
    "change",
    [
        dict(status="verified"),
        dict(attempts=2),
        dict(finding="source"),
        dict(coder="claude-code"),
        dict(committed=True),
        dict(commit="a" * 40),
        dict(case="inbox"),
        dict(revision=None),
        dict(checks=[dict(suite="host", status="failed")]),
        dict(checks=[dict(suite="pytest", status="timeout")]),
        dict(checks=[dict(suite="pytest", status="unavailable")]),
    ],
)
def test_only_an_eligible_first_attempt_can_request_a_correction(change):
    record = dict(
        status="failed_checks",
        finding="inbox/duplicate",
        coder="gaia",
        committed=False,
        attempts=1,
        revision="b" * 40,
        checks=[dict(suite="pytest", status="failed")],
    )
    assert can_correct(record)
    assert not can_correct({**record, **change})


@pytest.mark.parametrize("second", ["failed", "failed_checks", "interrupted"])
def test_the_single_correction_uses_categories_not_test_output(
    tmp_path, monkeypatch, second
):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    repairs = Repairs(EngineeringService(tmp_path / "jobs", developer_mode=True))
    finding = Finding("inbox", "duplicate")
    calls = []

    def edit(task, **kwargs):
        calls.append((task, kwargs["previous_tree"]))
        if len(calls) == 2 and second == "interrupted":
            raise coder.CoderError("private-output")
        return coder.FixResult(
            "local",
            "opaque",
            "a" * 40,
            "gaia",
            coder.NATIVE_MODEL,
            int(second == "failed" and len(calls) == 2),
            steps=3,
            changed_files=["src/gaia/app.py"],
            answer="private-output",
        )

    monkeypatch.setattr(coder, "start_fix", edit)
    monkeypatch.setattr(
        "gaia.engineering.repairs.capture", lambda *a: SimpleNamespace(tree="b" * 40)
    )

    def verify(manager, key, revision, *, pending=None):
        # Polling clients may stop the worker on any terminal state. A
        # chained verification must not appear to be awaiting consent.
        assert manager.get(key)["status"] == "checking"
        assert pending == manager.get(key)
        return manager.save(
            manager.get(key),
            status="checking" if len(calls) == 1 else "failed_checks",
            scenes=[dict(scene="chat-dark")],
            checks=[dict(status="assertion", suite="pytest", failed=1, passed=0)],
        )

    monkeypatch.setattr(checks, "verify", verify)
    if second == "interrupted":
        # Exercise the exception handler used by UI and chat, synchronously.
        monkeypatch.setattr(repairs.workers, "start", lambda name, work: work())
        record = repairs.start(finding, "gaia", coder.NATIVE_MODEL)
    else:
        record = repairs.create(finding, "gaia")
        result = repairs.repair(record, finding.task(), run_tests=True)
        assert result.attempts == 2 and result.exit_code == 1
    assert len(calls) == 2
    assert "independent test failed" in calls[1][0]
    assert calls[1][1] == "b" * 40
    assert "private-output" not in str(calls) + str(repairs.list())
    final = repairs.get(record["fix_id"])
    assert final["steps"] == (3 if second == "interrupted" else 6)
    if second != "failed_checks":
        assert final["status"] == "failed" and final["first_checks"]
        assert final["attempts"] == 2
        assert not final["checks"] and not final["scenes"] and not final["revision"]
    else:
        assert final["status"] == "failed_checks"


@pytest.mark.parametrize(
    "outcome", ["verified", "failed_checks", "changed", "mail_failed"]
)
def test_only_an_unchanged_verified_ui_build_can_warm_a_preview(
    tmp_path, monkeypatch, outcome
):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    monkeypatch.setenv("GAIA_VISUAL_CHROMIUM", "test-browser")
    repairs = Repairs(
        EngineeringService(tmp_path / "jobs", developer_mode=True),
        workers=Workers(keep_previews=True),
    )
    issue = (
        Finding.feedback("The UI leaked my read_email ID")
        if outcome == "mail_failed"
        else Finding("composer", "layout")
    )
    job = repairs.create(issue, "gaia")
    key = job["fix_id"]
    tree = "a" * 40
    repairs.save(job, status="edited", revision=tree)
    snapshot = SimpleNamespace(
        key=key,
        tree=tree,
        files=(checks.UI + "src/App.tsx", checks.UI + "src/focused.test.tsx"),
        export=lambda repo, folder: (folder / checks.UI / "visual").mkdir(parents=True),
        diff="",
    )

    def build(folder, env):
        assert outcome != "mail_failed"
        assert env["VITE_GAIA_REPAIR_PREVIEW"] == "1"
        dist = folder / checks.UI / "dist"
        dist.mkdir()
        (dist / "index.html").write_bytes(b"original")
        return checks.Check("build", "passed", 1)

    def test_assets(ui, tests, env):
        assert checks.UI_TEST in tests
        if outcome == "changed":
            (ui / "dist/index.html").write_bytes(b"replaced")
        return checks.Check("vitest", "passed", 1)

    def before(*args):
        if outcome == "failed_checks":
            return checks.Check("ui_regression", "not_reproduced", 0, 1)
        return checks.Check("ui_regression", "passed", 1)

    monkeypatch.setattr(checks, "current", lambda *a: snapshot)
    monkeypatch.setattr(checks, "paired_tests", lambda *a: [])
    monkeypatch.setattr(
        checks,
        "mail_privacy",
        lambda folder: checks.MailFailure("mail_privacy", "assertion", failed=1),
    )
    monkeypatch.setattr(checks, "demonstrate", before)
    monkeypatch.setattr(visual, "build_ui", build)
    monkeypatch.setattr(visual, "_vitest", test_assets)
    monkeypatch.setattr(visual, "run", lambda *a, **kw: ("passed", ""))
    monkeypatch.setattr(
        visual,
        "assessments",
        lambda _: [
            dict(issues=[], checked=1, clipped=0, overflow=0) for _ in visual.SCENES
        ],
    )
    if outcome == "changed":
        with pytest.raises(ValueError, match="changed during verification"):
            checks.verify(repairs, key, tree)
        assert repairs.get(key)["status"] == "failed_checks"
    elif outcome == "mail_failed":
        failed = checks.verify(repairs, key, tree)
        assert failed["status"] == "failed_checks"
        assert [c["suite"] for c in failed["checks"]] == ["mail_privacy"]
    else:
        assert checks.verify(repairs, key, tree)["status"] == outcome
    bundle = repairs.workers.preview_build
    if outcome == "verified":
        assert bundle.key == key and bundle.tree == tree
        assert bundle.assets == ((Path("index.html"), b"original"),)
    else:
        assert bundle is None


def test_failed_build_cannot_reuse_prior_screenshots(tmp_path, monkeypatch):
    output = tmp_path / "screens"
    output.mkdir()
    for suffix in ("json", "png"):
        (output / ("chat-dark." + suffix)).write_bytes(b"stale")
    monkeypatch.setattr(visual, "build_ui", lambda *a: checks.Check("build", "failed"))
    result = visual.check_ui(tmp_path, [], {}, output, tmp_path / "cache")
    assert result[0].status == "failed"
    assert not visual.assessments(output) and not list(output.iterdir())


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("assert False", "assertion"),
        ("with pytest.raises(ValueError): pass", "assertion"),
        ("raise TypeError('test failed')", "failed"),
        ("import missing_dependency_for_test", "failed"),
        ("pytest.skip('skipped')", "failed"),
        ("pytest.xfail('not executed')", "failed"),
        ("assert True", "passed"),
    ],
)
def test_only_collected_assertions_can_reproduce_a_defect(tmp_path, body, expected):
    test = tmp_path / "test_flow.py"
    test.write_text("import pytest\ndef test_flow():\n    " + body + "\n")
    with checks.isolated_profile() as env:
        result = checks.python_tests(tmp_path, [test.name], env)
    assert result.status == expected


@pytest.mark.parametrize(
    "files,seconds",
    [
        (["test_fix.py"], 150),
        (["test_fix.py::test_one", "test_fix.py::test_two"], 150),
        (["test_fix.py", "test_checks.py", "test_publication.py"], 450),
        ([f"test_{n}.py" for n in range(16)], 600),
    ],
)
def test_python_companions_share_a_bounded_timeout(
    tmp_path, monkeypatch, files, seconds
):
    def expire(cmd, folder, env, timeout=150):
        assert cmd[cmd.index("--") + 1 :] == files
        assert timeout == seconds
        return "timeout", ""

    monkeypatch.setattr(checks.developer_mode, "interpreter", lambda: sys.executable)
    monkeypatch.setattr(checks, "run", expire)
    result = checks.python_tests(tmp_path, files, {"TMP": str(tmp_path)})
    assert result == checks.Check("pytest", "timeout")


def test_companion_cannot_hide_an_empty_test_or_fixture_error(tmp_path):
    tests = [tmp_path / "test_good.py", tmp_path / "test_broken.py"]
    tests[0].write_text("def test_passing(): assert True\n")
    with checks.isolated_profile() as env:
        for body in (
            "",
            "def setup_module(): assert False\ndef test_original(): assert False\n",
        ):
            tests[1].write_text(body)
            assert (
                checks.python_tests(tmp_path, [p.name for p in tests], env).status
                == "failed"
            )


def test_packaged_host_uses_only_an_explicit_test_interpreter(tmp_path, monkeypatch):
    monkeypatch.setattr(checks.sys, "frozen", True, raising=False)
    monkeypatch.delenv("GAIA_ENGINEERING_PYTHON", raising=False)
    test = tmp_path / "test_public.py"
    test.write_text("def test_synthetic(): assert True\n", encoding="utf-8")
    with checks.isolated_profile() as env:
        assert checks.python_tests(tmp_path, [test.name], env).status == "unavailable"
        monkeypatch.setenv("GAIA_ENGINEERING_PYTHON", sys.executable)
        assert checks.python_tests(tmp_path, [test.name], env) == checks.Check(
            "pytest", "passed", 1
        )


def test_skill_only_changes_cannot_adjust_existing_expected_values():
    name = "tests/unit/test_skill.py"
    files = (name, "hub/skills/inbox-triage/SKILL.md")
    header = f"diff --git a/{name} b/{name}\n"
    added = "new file mode 100644\n"
    assert checks.inbox_skill_change(files, patch=header + added)
    assert not checks.inbox_skill_change(files, patch=header + "@@ -1 +1 @@\n")
    assert not checks.inbox_skill_change(files, patch="+" + header + "+" + added)
    assert not checks.inbox_skill_change(files[1:], patch=header + added)
    assert not checks.inbox_skill_change(
        (*files, "tests/unit/test_second.py"), patch=header + added
    )


def test_inserting_an_early_return_cannot_disable_a_paired_test():
    name = "tests/unit/test_example.py"
    original = "def test_contract():\n    assert actual == 1\n"
    changed = original.replace("    assert", "    return\n    assert")
    candidate = SimpleNamespace(
        base="a",
        tree="b",
        files=(name, "src/gaia/example.py"),
        diff=f"diff --git a/{name} b/{name}\n@@ -1,2 +1,3 @@\n def test_contract():\n+    return\n     assert actual == 1\n",
    )

    def git(*args, **kwargs):
        if "ls-tree" in args:
            return name + "\0"
        return original if args[-1].startswith("a:") else changed

    with pytest.raises(ValueError, match="Preserve"):
        checks.include_existing(
            SimpleNamespace(repo="cache", git=git), candidate, checks.plan(candidate)
        )


def test_native_regression_must_be_registered_and_complete(tmp_path, monkeypatch):
    name = "cpp/tests/test_repair.cpp"
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    path.write_text("TEST(Repair, Earlier) {}\nTEST_F(Repair, NewCheck) {}\n")
    required = checks._added_native_cases(
        f"diff --git a/{name} b/{name}\n@@ -1 +1,2 @@\n TEST(Repair, Earlier) {{}}\n+TEST_F(Repair, NewCheck) {{}}\n"
    )
    assert required == {("Repair", "NewCheck")}
    result = dict(name="Earlier", status="RUN", result="COMPLETED")
    report = dict(
        tests=1,
        failures=0,
        disabled=0,
        testsuites=[dict(name="Repair", testsuite=[result])],
    )
    monkeypatch.setattr(
        checks, "build_native", lambda *a: ("passed", tmp_path / "tests_mock")
    )

    def run(*args, **kwargs):
        (tmp_path / "native.json").write_text(json.dumps(report))
        return ("failed" if report["failures"] else "passed"), ""

    monkeypatch.setattr(checks, "run", run)

    def check():
        return checks.native_tests(
            tmp_path, [name], {"TMP": str(tmp_path)}, required=required
        )

    assert check().status == "no_tests"
    result.update(name="NewCheck", result="SKIPPED")
    assert check().status == "no_tests"
    result.update(result="COMPLETED")
    assert check() == checks.Check("gtest", "passed", 1)
    report.update(tests=2, failures=1)
    prior = dict(
        name="Earlier",
        status="RUN",
        result="COMPLETED",
        failures=[dict(failure="Expected equality of these values", type="")],
    )
    report["testsuites"][0]["testsuite"].append(prior)
    assert check().status == "failed"
    result["failures"] = prior.pop("failures")
    assert check() == checks.Check("gtest", "assertion", 1, 1)


@pytest.mark.parametrize(
    "baseline, expected",
    [
        ("passed", "not_reproduced"),
        ("failed", "not_reproduced"),
        ("no_tests", "no_tests"),
        ("build_failed", "not_reproduced"),
        ("assertion", "passed"),
    ],
)
def test_native_baseline_overlays_only_the_added_test(
    tmp_path, monkeypatch, baseline, expected
):
    name = "cpp/tests/test_flow.cpp"
    source = "cpp/agents/gaiacpp/flow.cpp"
    candidate = SimpleNamespace(
        base="a" * 40,
        tree="b" * 40,
        diff=f"diff --git a/{name} b/{name}\n@@ -0,0 +1 @@\n+TEST(Fix, NewCheck) {{}}\n",
    )

    def export(repo, rev, folder):
        assert rev == candidate.base
        (folder / source).parent.mkdir(parents=True)
        (folder / source).write_text("original")

    def git(*args, **kwargs):
        assert args[-1] == f"{candidate.tree}:{name}"
        return "TEST(Fix, NewCheck) {}"

    def probe(folder, tests, env, cache, required):
        assert (folder / source).read_text() == "original"
        assert (folder / name).read_text() == "TEST(Fix, NewCheck) {}"
        assert tests == [name] and required == {("Fix", "NewCheck")}
        return checks.Check("gtest", baseline, failed=int(baseline != "passed"))

    repo = SimpleNamespace(root=tmp_path, repo=tmp_path, git=git)
    monkeypatch.setattr(checks, "export_tree", export)
    monkeypatch.setattr(checks, "native_tests", probe)
    check = checks.demonstrate(repo, candidate, [name])
    assert (check.suite, check.status) == ("native_regression", expected)


def test_vitest_must_collect_each_requested_file_and_fail_an_assertion(
    tmp_path, monkeypatch
):
    selected = "src/screen.test.tsx"
    case = dict(status="failed", failureMessages=["AssertionError: expected visible"])
    data = dict(
        numPassedTests=0,
        numFailedTests=1,
        numTotalTests=1,
        testResults=[dict(name=str(tmp_path / selected), assertionResults=[case])],
    )

    def run(*args, **kwargs):
        (tmp_path / "vitest.json").write_text(json.dumps(data))
        return "failed", ""

    monkeypatch.setattr(visual, "run", run)
    env = {"TMP": str(tmp_path)}
    assert visual._vitest(tmp_path, [selected], env) == checks.Check(
        "vitest", "assertion", 0, 1
    )
    case["failureMessages"] = ["TypeError: setup is not a function"]
    assert visual._vitest(tmp_path, [selected], env).status == "failed"
    case["failureMessages"] = [
        "AssertionError: expected visible",
        "TypeError: teardown",
    ]
    assert visual._vitest(tmp_path, [selected], env).status == "failed"
    assert (
        visual._vitest(tmp_path, [selected, "src/absent.test.tsx"], env).status
        == "no_tests"
    )
    data["testResults"][0]["assertionResults"] = []
    assert visual._vitest(tmp_path, [selected], env).status == "no_tests"


def test_native_build_compiles_only_the_requested_registered_suites(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(checks.shutil, "which", lambda _: "cmake")
    commands = []

    def configure(cmd, *args, **kwargs):
        commands.append(cmd)
        return "failed", ""

    monkeypatch.setattr(checks, "run", configure)
    tests = (
        "cpp/tests/test_mail.cpp",
        "cpp/tests/test_a.cpp",
        "cpp/tests/test_mail.cpp",
    )
    checks.build_native(tmp_path, {}, "tests_mock", test_sources=tests)
    assert (
        "-DGAIA_MOCK_TEST_SOURCES=tests/test_a.cpp;tests/test_mail.cpp" in commands[0]
    )
    with pytest.raises(ValueError, match="Invalid native"):
        checks.build_native(
            tmp_path, {}, "tests_mock", test_sources=("cpp/tests/test_a;b.cpp",)
        )
    assert len(commands) == 1


@pytest.mark.parametrize("target", ["tests_mock", "gaiacpp"])
@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_native_release_build(tmp_path, monkeypatch, target, platform):
    calls = []
    output = tmp_path / "cpp" / "build" / "Release"
    exe = output / (target + (".exe" if os.name == "nt" else ""))

    def build(cmd, folder, env, timeout):
        calls.append((cmd, timeout))
        if "--build" in cmd:
            output.mkdir(parents=True)
            exe.touch()
        return "passed", ""

    monkeypatch.setattr(checks.shutil, "which", lambda _: "cmake")
    monkeypatch.setattr(checks.sys, "platform", platform)
    monkeypatch.setattr(checks, "run", build)
    assert checks.build_native(tmp_path, {}, target) == ("passed", exe)
    (configure, setup_timeout), (compile_cmd, build_timeout) = calls
    assert "-DCMAKE_BUILD_TYPE=Release" in configure
    assert compile_cmd[compile_cmd.index("--config") + 1] == "Release"
    assert compile_cmd[compile_cmd.index("--target") + 1] == target
    if platform == "win32":
        assert "-DVCPKG_TARGET_TRIPLET=x64-windows-static-release" in configure
        assert "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded" in configure
        assert "-DCMAKE_CONFIGURATION_TYPES=Release" in configure
        assert setup_timeout == build_timeout == 3600
    else:
        assert not any("VCPKG_TARGET_TRIPLET" in arg for arg in configure)
        assert not any("MSVC_RUNTIME_LIBRARY" in arg for arg in configure)
        assert not any("CMAKE_CONFIGURATION_TYPES" in arg for arg in configure)
        assert setup_timeout == build_timeout == 1200


def test_native_windows_timeout_stops_before_compile(tmp_path, monkeypatch):
    calls = []

    def timeout_setup(cmd, folder, env, timeout):
        calls.append(timeout)
        return "timeout", ""

    monkeypatch.setattr(checks.shutil, "which", lambda _: "cmake")
    monkeypatch.setattr(checks.sys, "platform", "win32")
    monkeypatch.setattr(checks, "run", timeout_setup)
    assert checks.build_native(tmp_path, {}, "tests_mock") == ("timeout", None)
    assert calls == [3600]


def test_native_dependency_discovery_preserves_only_system_paths(tmp_path, monkeypatch):
    from gaia.engineering.isolation import isolated_profile

    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "system"))
    monkeypatch.setenv("VCPKG_ROOT", str(tmp_path / "vcpkg"))
    monkeypatch.setenv("VCPKG_BINARY_SOURCES", "private-source")
    monkeypatch.setenv("FIREWORKS_API_KEY", "private-cloud")
    monkeypatch.setenv("GH_TOKEN", "private-git")
    monkeypatch.setattr(checks.shutil, "which", lambda _: "cmake")
    calls = []

    def build(cmd, folder, env, timeout):
        calls.append(cmd)
        assert env["ProgramFiles(x86)"] == str(tmp_path / "system")
        assert env["VCPKG_ROOT"] == str(tmp_path / "vcpkg")
        assert "private-" not in str(env)
        assert Path(env["USERPROFILE"]) == Path(env["TMP"])
        return "failed", "private-local-path"

    with isolated_profile() as env:
        monkeypatch.setattr(checks.sys, "platform", "win32")
        monkeypatch.setattr(checks, "run", build)
        assert checks.build_native(tmp_path, env, "tests_mock") == (
            "build_failed",
            None,
        )
    assert len(calls) == 1
    assert any("/MP4" in option for option in calls[0])


@pytest.mark.parametrize(
    "invalid",
    [
        {"issues": [["layout"]]},
        {"issues": [{"private-marker": True}]},
        {"issues": ["layout", ["empty"]]},
        {"issues": ["layout", {"empty": 1}]},
        {"issues": [None]},
        {"issues": [1]},
        {"issues": ["private-marker"]},
        {"width": "390"},
        {"height": True},
        {"checked": -1},
        {"clipped": 100001},
        {"overflow": 1.5},
    ],
)
def test_malformed_visual_results_are_rejected_before_opening_pixels(tmp_path, invalid):
    scene = dict(width=390, height=844, checked=3, clipped=0, overflow=0, issues=[])
    scene.update(invalid)
    (tmp_path / "phone-light.json").write_text(json.dumps(scene), encoding="utf-8")
    with pytest.raises(ValueError, match="^Invalid visual assessment$"):
        visual.assessments(tmp_path)


def test_visual_results_are_bounded_and_never_return_dom_text(tmp_path):
    from PIL import Image

    name = "phone-light"
    file = tmp_path / (name + ".json")
    data = dict(
        width=390,
        height=844,
        checked=3,
        clipped=1,
        overflow=50,
        issues=["layout"],
        text="private-name",
    )
    file.write_text(json.dumps(data))
    png = tmp_path / (name + ".png")
    image = Image.new("RGB", (390, 844), "white")
    image.paste("black", (20, 20, 180, 50))
    image.save(png)
    inspected = visual.assessments(tmp_path)
    assert inspected[0]["issues"] == ["layout"] and "private-name" not in str(inspected)
    assert inspected[0]["image_id"] == visual.assessments(tmp_path)[0]["image_id"]
    image.paste("black", (20, 70, 180, 100))
    image.save(png)
    assert inspected[0]["image_id"] != visual.assessments(tmp_path)[0]["image_id"]
    file.write_text(json.dumps(dict(data, issues=["untrusted-detail"])))
    with pytest.raises(ValueError, match="Invalid visual"):
        visual.assessments(tmp_path)
    with pytest.raises(ValueError, match="Unknown screenshot"):
        visual.screenshot(tmp_path, "../outside")
    png.write_bytes(b"not a png")
    with pytest.raises(ValueError, match="Invalid screenshot"):
        visual.screenshot(tmp_path, name)


def test_real_screenshot_pixels_reject_blank_wrong_theme_and_wrong_size(tmp_path):
    from PIL import Image

    path = tmp_path / "chat-dark.png"
    image = Image.new("RGB", (1280, 800), "white")
    image.save(path)
    assert visual._image_issue(path, "chat-light", 1280, 800) == "empty"
    image.paste("black", (200, 200, 900, 700))
    image.save(path)
    assert visual._image_issue(path, "chat-dark", 1280, 800) == "theme"
    assert visual._image_issue(path, "chat-light", 1280, 800) is None
    with pytest.raises(ValueError, match="size"):
        visual._image_issue(path, "phone-dark", 390, 844)
    path.write_bytes(b"\x89PNG\r\n\x1a\n")
    with pytest.raises(ValueError, match="Invalid screenshot"):
        visual._image_issue(path, "chat-dark", 1280, 800)


def test_missing_browser_or_empty_scene_set_fails(monkeypatch, tmp_path):
    ui = tmp_path / checks.UI
    (ui / "visual").mkdir(parents=True)
    monkeypatch.setattr(
        visual, "build_ui", lambda *a: checks.Check("build", "passed", 1)
    )
    monkeypatch.setattr(visual, "run", lambda *a, **kw: ("passed", ""))
    checks_run = visual.check_ui(
        tmp_path, [], {}, tmp_path / "shots", tmp_path / "cache"
    )
    assert checks_run[-1] == checks.Check("ui", "failed", 0, 6)
