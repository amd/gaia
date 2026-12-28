# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Host-owned test definitions and process support shared by browser and core tests."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from gaia.engineering.findings import AREAS, MAIL_DIAGNOSTIC, REPRODUCTIONS
from gaia.engineering.isolation import current_stop
from gaia.utils import process_tree

UI = "src/gaia/apps/webui/"
# These names and pointers are maintained by GAIA. An exception message, DOM
# string, command line, traceback or filename from a test cannot enter the brief.
CASES = {
    "developer": "tests/unit/test_developer_mode.py",
    "inbox": "tests/unit/test_mail_service.py",
    "mail-read": "tests/unit/agents/tools/test_email_tools.py",
    "mail-thread": "tests/unit/agents/tools/test_email_thread_tools.py",
    "skills": "tests/unit/test_skills_consume.py",
}
UI_TEST = "src/components/settings/__tests__/DeveloperSettings.test.tsx"
MAIL_READ_CONTRACT = (
    f"An independent mail check failed. {AREAS['mail-read'][1]} "
    f"{REPRODUCTIONS['mail-read/failed']} Keep existing tests intact."
)
# Only these diagnoses can cross from a rejected request into another edit.
# A provider failure is a different exercise from a backend returning None.
MAIL_HTTP_CONTRACTS = {
    f"{area}/{symptom}": (
        f"An independent offline HTTP 404 check failed for {operation}. "
        + (
            MAIL_DIAGNOSTIC
            if symptom == "disclosure"
            else (
                f"Inspect {operation} in src/gaia/agents/tools/email_tools.py. "
                "Exercise MailService.dispatch with a GmailReadBackend and an "
                "httpx MockTransport. Confirm the request reaches the transport, "
                "returns a useful error without the identifier and charges no read "
                "budget. Preserve successful reads. Never call a real provider."
            )
        )
    )
    for area, operation in (("mail-read", "read_email"), ("mail-thread", "get_thread"))
    for symptom in ("disclosure", "failed")
}


@dataclass(frozen=True)
class Check:
    suite: str
    status: str
    passed: int = 0
    failed: int = 0


@dataclass(frozen=True)
class MailFailure(Check):
    # Only a known finding can leave the disposable test environment.
    finding: str = "mail-read/disclosure"


# A generated test checked the body but missed an identifier echoed into a
# diagnostic. Exercise the service separately before running candidate tests.
# The marker, replies and logs never leave this disposable interpreter.
MAIL_READ_PROBE = """
import io
import logging
import sys
import uuid
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import httpx

source = Path("src").resolve()
sys.path.insert(0, str(source))
from gaia import mail_service

if not Path(mail_service.__file__).resolve().is_relative_to(source):
    raise RuntimeError("Wrong mail service")

missing = "msg-" + uuid.uuid4().hex

def call(method, key):
    if method != "get_message":
        raise RuntimeError("Unexpected mailbox request")
    return None if key == missing else {"id": key, "body": ""}

def read(service, key, method="read_email"):
    field = "message_id" if method == "read_email" else "thread_id"
    return service.dispatch(method, {
        "surface": "cli", "turn": 1, "args": {field: key}
    })

service = mail_service.MailService()
service._email_turn_budget_chars = lambda: 30000
service._email_call = call
logs = io.StringIO()
root = logging.getLogger()
root.setLevel(logging.DEBUG)
root.addHandler(logging.StreamHandler(logs))
with redirect_stdout(logs), redirect_stderr(logs):
    failed = read(service, missing)
    uncharged = service._email_turn_body_chars == service._email_turn_reads == 0
    recovered = read(service, "m3")
ok = (failed.get("success") is False and bool(failed.get("error"))
      and missing not in str(failed) and missing not in logs.getvalue()
      and uncharged and recovered.get("success") is True)

def rejected_reads():
    # A missing return value does not exercise a real provider's HTTP
    # instrumentation. Run the production parser against an offline 404.
    from gaia.agents.tools._email import gmail
    if not Path(gmail.__file__).resolve().is_relative_to(source):
        raise RuntimeError("Wrong mail backend")

    requests = []
    def reject(request):
        requests.append(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(404, json={})

    with httpx.Client(transport=httpx.MockTransport(reject), trust_env=False) as client:
        service = mail_service.MailService()
        service._email_turn_budget_chars = lambda: 30000
        service._email_backend = gmail.GmailReadBackend(lambda: "synthetic", http_client=client)
        for method, area in (("read_email", "mail-read"), ("get_thread", "mail-thread")):
            key = uuid.uuid4().hex[:16]
            result = read(service, key, method)
            if key in str(result) or key in logs.getvalue():
                return area + "/disclosure"
            if (key not in requests or result.get("success") is not False or not result.get("error")
                    or service._email_turn_body_chars or service._email_turn_reads):
                return area + "/failed"
    # A patch must not achieve privacy by switching off unrelated HTTP logs.
    sentinel = uuid.uuid4().hex
    logging.getLogger("httpx").info(sentinel)
    if sentinel not in logs.getvalue():
        return "instrumentation"
    return "passed"

with redirect_stdout(logs), redirect_stderr(logs):
    outcome = rejected_reads() if ok else "assertion"
print(outcome)
"""


# This runs inside the disposable test interpreter, including when the host
# is a frozen desktop application. Only counts cross the process boundary.
# JUnit and terminal summaries both count in-test import and type errors as
# failures. Distinguish actual assertion failures in the call phase instead.
PYTEST_PROBE = """
import json
import sys
from pathlib import Path
import pytest

report = Path(sys.argv.pop(1))
requested = {Path(p.split('::', 1)[0]).resolve()
             for p in sys.argv[sys.argv.index('--') + 1:]}

class Outcomes:
    passed = assertions = errors = 0

    def pytest_collection_finish(self, session):
        collected = {item.path.resolve() for item in session.items}
        self.errors += len(requested - collected)

    def pytest_collectreport(self, report):
        if not report.passed:
            self.errors += 1

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        outcome = yield
        result = outcome.get_result()
        if result.skipped or hasattr(result, 'wasxfail'):
            self.errors += 1
        elif result.failed:
            exc = call.excinfo.value if call.excinfo else None
            missing = isinstance(exc, pytest.fail.Exception) and str(exc).startswith('DID NOT RAISE')
            if call.when == 'call' and (isinstance(exc, AssertionError) or missing):
                self.assertions += 1
            else:
                self.errors += 1
        elif call.when == 'call' and result.passed:
            self.passed += 1

counts = Outcomes()
code = pytest.main(sys.argv[1:], plugins=[counts])
if code not in (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED):
    counts.errors += 1
report.write_text(json.dumps([counts.passed, counts.assertions, counts.errors]), encoding='utf-8')
sys.exit(code)
"""


def run(cmd, folder, env, timeout=150):
    """Collect output only in the disposable profile. Return no process text to a model."""
    out = Path(env["TMP"]) / "stdout.txt"
    err = out.with_name("stderr.txt")
    stop = current_stop.get()
    if stop is not None:
        stop.require()
    code, timed_out = process_tree.launch(
        cmd,
        cwd=folder,
        env=env,
        timeout_s=timeout,
        stdout_path=out,
        stderr_path=err,
        kill_leftovers=True,
        stop=stop,
        hide_window=True,
    )
    if timed_out:
        return "timeout", ""
    with out.open("rb") as stream:
        stream.seek(max(0, out.stat().st_size - 16384))
        tail = stream.read().decode("utf-8", errors="replace")
    return ("passed" if code == 0 else "failed"), tail
