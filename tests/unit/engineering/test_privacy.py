# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Private examples stay out of source briefs even if the CLI is called directly."""

import argparse
import json
import logging

import pytest

from gaia.engineering import cli, coder, isolation
from gaia.engineering.findings import Finding
from gaia.engineering.privacy import check_patch, public_task
from gaia.engineering.repairs import Repairs
from gaia.engineering.self_test import SelfTests
from gaia.engineering.service import EngineeringService


@pytest.mark.parametrize(
    "fragment",
    [
        "someone@example.invalid",
        "person＠example.invalid",
        "From: Example Person",
        "Subject: synthetic project",
        "    # Subject: Private event",
        "    Received: private message",
        "mailto:private-alias",
        "person @ example.invalid",
        "private%40example.invalid",
        "Personal\u2028detail",
        "Personal\u2029detail",
        "Contact number +1 (202) 555-0182",
        "IP address 2001:db8::10",
        r"C:\Users\Example\notes",
        "/home/test/work",
        "~/private",
        "https://example.invalid/path?value=synthetic",
        "192.0.2.1",
        "123-456-7890",
        "+44 7799 555 888",
        "Bearer abcxyz123",
        "sk-abcdefghijklmnopqrst",
        "ghp_01234567890123456789",
        "api_key = 'not-for-sharing'",
        "-----BEGIN PRIVATE KEY-----",
        "Hidden\u200bsection",
        "hidden\x1bsequence",
        "a" * 80,
    ],
)
def test_private_indicators_are_blocked_without_echoing(fragment):
    with pytest.raises(ValueError, match="private data") as caught:
        public_task("Check this\n" + fragment)
    assert fragment not in str(caught.value)


def test_explicit_source_task_is_verbatim_and_separate_from_feedback():
    task = "Fix the boolean parser in src/gaia/developer_mode.py and test both truth values."
    assert public_task(task) == task
    assert Finding.feedback(task).task() != task


def test_native_namespaces_are_not_network_addresses():
    task = "Check std::array and std::bad_alloc handling in cpp/src/agent.cpp."
    assert public_task(task) == task


@pytest.mark.parametrize(
    "edit",
    [
        "other.environ()",
        'psutil.process_iter(attrs=["pid", "environ"])',
        "readable_processes(\n    ['environ']\n)",
        "other.info.get('environ')",
        'other.info["environ"]',
        'Path(f"/proc/{pid}/environ").read_bytes()',
    ],
)
def test_process_environments_are_private_even_in_generated_tests(edit):
    with pytest.raises(ValueError, match="process environment") as caught:
        check_patch(edit)
    assert edit not in str(caught.value)


def test_normal_env_configuration_and_child_tracking_are_allowed():
    check_patch(
        'mode = os.environ.get("GAIA_DEVELOPER_MODE")\n'
        "env = os.environ.copy()\n"
        'children = process_tree.readable_processes(["pid", "name"])'
    )
    prompt = coder.brief("Fix preview shutdown")
    assert "process environments" in prompt
    assert "end_with_me.py" in prompt and "process_tree.py" in prompt
    assert "end_with_me.py" not in coder.brief("Fix a missing keyboard shortcut")


def test_native_brief_prevents_long_test_names_without_exempting_source():
    prompt = coder.brief("Fix the inbox skill routing and add C++ tests.")
    assert "under 40 characters" in prompt
    assert "MailService._email_call" not in prompt
    retry = coder.brief("Fix an inbox issue.\n\nFor C++ use an existing suite.")
    assert "MailService._email_call" in retry
    assert "MailService._email_call" in coder.brief("Fix C++ and Python inbox tests.")
    check_patch("TEST(EngineeringTools, PreservesScope) {")
    name = "Synthetic" * 6
    with pytest.raises(ValueError, match="private data") as caught:
        check_patch(f"TEST(EngineeringTools, {name}) {{")
    assert name not in str(caught.value)


@pytest.mark.parametrize("area", ["inbox", "mail-read", "mail-thread", "mail-search"])
def test_mail_repairs_use_a_fixture_without_contact_or_provider_details(area):
    task = Finding(area, "failed").task()
    prompt = coder.brief(task)
    assert "MailService._email_call" in prompt
    assert "from gaia.mail_service import MailService" in prompt
    assert "service = MailService()" in prompt and "subclass" in prompt
    assert "service.dispatch(" in prompt and "global tool registry" in prompt
    assert "provider routes" in prompt and "even invented" in prompt
    assert "message and thread IDs as private" in prompt
    assert "MailService._email_call" not in coder.brief("Fix a keyboard shortcut")
    assert public_task(task) == task
    if area == "mail-read":
        assert "src/gaia/agents/tools/email_tools.py" in task
        assert "empty body" in task
    # A generated fixture must still pass the same scan as production code.
    for value in ("sender@example.invalid", "/gmail/v1/users/me/labels"):
        with pytest.raises(ValueError, match="private data"):
            public_task(f'fixture = "{value}"')


@pytest.mark.parametrize("area", ["mail-read", "mail-thread", "inbox", "mail-search"])
def test_http_diagnostic_uses_the_backend_without_literal_mail_routes(area):
    prompt = coder.brief(Finding(area, "disclosure").task())
    assert "service._email_backend = GmailReadBackend" in prompt
    assert "from gaia.mail_service import MailService" in prompt
    assert "Gmail threads" in prompt and "Graph only" in prompt
    assert "stub MailService._email_call" not in prompt
    assert "GMAIL_API_BASE" in prompt and "GRAPH_API_BASE" in prompt
    assert "Keep _get callers and route literals untouched" in prompt
    assert "shared error handling" in prompt
    assert "literal URLs" in prompt and "comments" in prompt
    assert "a1b2c3" in prompt and "long numbers" in prompt
    assert "MockTransport" in prompt and "Do not call _get" in prompt
    assert "/users/" not in prompt and "://" not in prompt
    assert "MockTransport" not in coder.brief(Finding("inbox", "duplicate").task())


def test_mail_redaction_example_keeps_multiline_credentials_blocked():
    # A live correction called an ID "secret". The next line looked like
    # its value. Keep the same protection for real multiline credentials.
    for snippet in ("if secret:\n    hide(secret)", "secret:\n    synthetic-value"):
        with pytest.raises(ValueError, match="private data"):
            check_patch(snippet)
    example = "if identifier:"
    check_patch(example + "\n    hide(identifier)")
    for symptom in ("failed", "disclosure"):
        prompt = coder.brief(Finding("mail-read", symptom).task())
        assert example in prompt
        check_patch(prompt)
    assert example not in coder.brief("Fix preview shutdown")


def test_background_failures_report_the_operation_without_exception_text(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    caplog.set_level(logging.INFO, logger="gaia.engineering")

    def fail(*args, **kwargs):
        raise RuntimeError("private-worker-marker")

    revoked = isolation.Revocation(fail)
    assert revoked.is_set() and revoked.is_set()
    assert caplog.text.count("permission could not be confirmed") == 1

    repairs = Repairs(EngineeringService(tmp_path, developer_mode=True))
    tests = SelfTests(repairs)
    monkeypatch.setattr(tests, "_check", fail)
    outcome = tests.run()
    assert outcome["status"] == "error" and outcome["error"] in caplog.text

    monkeypatch.setattr(repairs, "repair", fail)
    job = repairs.start(Finding("inbox", "duplicate"), coder.GAIA, coder.NATIVE_MODEL)
    repairs.workers.close()
    result = Repairs(repairs.service).get(job["fix_id"])
    assert result["status"] == "failed" and result["error"] in caplog.text
    assert "private-worker-marker" not in json.dumps([outcome, result])
    assert "private-worker-marker" not in caplog.text
    assert all(not entry.exc_info for entry in caplog.records)


def test_private_feedback_cannot_supply_the_coders_input_or_record(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    parser = argparse.ArgumentParser()
    cli.add_parser(parser.add_subparsers())
    calls = []

    def run(problem, **kwargs):
        calls.append(problem)
        return coder.FixResult(
            "local",
            "branch",
            "a" * 40,
            "gaia",
            coder.NATIVE_MODEL,
            0,
            fix_id=kwargs["fix_id"],
            answer="private-result",
            changed_files=["private-filename.py"],
        )

    monkeypatch.setattr(coder, "start_fix", run)
    from types import SimpleNamespace

    monkeypatch.setattr(
        "gaia.engineering.repairs.capture", lambda *a: SimpleNamespace(tree="b" * 40)
    )
    root = tmp_path / "private"
    task = "My inbox repeats PrivateCustomer@example.invalid"

    def invoke(*args):
        cli.run(parser.parse_args(["engineering", "--root", str(root), *args]))
        return json.loads(capsys.readouterr().out)

    assert invoke("report", task)[0]["code"] == "inbox/duplicate"
    assert invoke("findings")[0]["count"] == 1
    result = invoke("fix", task, "--coder", "gaia", "--json")
    assert calls == [Finding("inbox", "duplicate").task()]
    assert result["fix_id"] == invoke("repairs")[0]["fix_id"]
    assert invoke("dismiss", "inbox/duplicate") == []
    stored = "".join(file.read_text() for file in root.rglob("*.json"))
    for marker in ("PrivateCustomer", "private-result", "private-filename"):
        assert marker not in stored
    with pytest.raises(ValueError, match="private data"):
        invoke("fix", task, "--public-task")
    assert len(calls) == 1
