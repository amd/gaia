# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Host-owned test definitions and process support shared by browser and core tests."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard

from gaia.engineering.findings import (
    AREAS,
    BROWSER_LAYOUTS,
    MAIL_GUIDANCE,
    MAIL_HTTP,
    REPRODUCTIONS,
)
from gaia.engineering.isolation import current_stop
from gaia.engineering.store import is_json_integer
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


REPAIR_SUITES = {
    "pytest",
    "mail_privacy",
    "gtest",
    "vitest",
    "ui",
    "build",
    "skills",
    "regression",
    "ui_regression",
    "native_regression",
}


def requires_browser_regression(record: dict) -> bool:
    """Deferred repairs still need the original browser suite without a self-test case."""
    return record.get("case") == "interface" or record.get("finding") in BROWSER_LAYOUTS


def valid_count(value: object) -> TypeGuard[int]:
    """Apply the same count limits to test reports and public draft text."""
    return is_json_integer(value) and 0 <= value < 1_000_000


def successful(check: object) -> bool:
    return (
        isinstance(check, dict)
        and check.get("status") == "passed"
        and valid_count(check.get("passed"))
        and check["passed"] > 0
        and valid_count(check.get("failed"))
        and check["failed"] == 0
    )


def verified_checks(items: object, changed: object) -> bool:
    """Preview, restored repairs and publication require the same passing evidence."""
    return (
        valid_count(changed)
        and isinstance(items, list)
        and bool(items)
        and all(
            successful(item)
            and isinstance(item.get("suite"), str)
            and item["suite"] in REPAIR_SUITES
            for item in items
        )
    )


@dataclass(frozen=True)
class Check:
    suite: str
    status: str
    passed: int = 0
    failed: int = 0


@dataclass(frozen=True)
class MailFailure(Check):
    # Only known codes can leave the disposable test environment.
    finding: str = "mail-read/disclosure"
    mail_probe: str = ""


# A synthetic mail probe can localize a disclosure without sharing any
# part of a diagnostic or identifying a provider used in a real conversation.
_MAIL_LOG_HINTS = {
    "gmail": (
        "The offline Gmail probe found its marker in diagnostic output. "
        "Check the httpx filter first. Mask ALL requests under GMAIL_API_BASE, "
        "including threads. Resource restrictions apply to Graph only."
    ),
    "graph": (
        "The offline Graph probe found its marker in diagnostic output. "
        "Check httpx request arguments under GRAPH_API_BASE, including mail queries. "
        "Preserve non-mail logs."
    ),
}


def mail_hint(code: str, probe: str) -> str | None:
    """Check both fresh and saved probe results before constructing a brief."""
    if not isinstance(code, str) or not isinstance(probe, str):
        return None
    if not probe and (code in MAIL_HTTP or code in MAIL_GUIDANCE):
        return ""
    if code in MAIL_HTTP and code.endswith("/disclosure"):
        return _MAIL_LOG_HINTS.get(probe)
    return None


# A generated test checked the body but missed an identifier echoed into a
# diagnostic. Exercise the service separately before running candidate tests.
# The marker, replies and logs never leave this disposable interpreter.
MAIL_READ_PROBE = r"""
import io
import logging
import re
import sys
import uuid
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from urllib.parse import quote, unquote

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

def disclosure(area, marker, result, graph):
    if marker in logs.getvalue():
        return area + "/disclosure:" + ("graph" if graph else "gmail")
    if marker in str(result):
        return area + "/disclosure"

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
    # instrumentation. Run both production backends on an offline transport.
    from gaia.agents.tools._email import gmail, graph
    for module in (gmail, graph):
        if not Path(module.__file__).resolve().is_relative_to(source):
            raise RuntimeError("Wrong mail backend")

    requests = []
    def reject(request):
        requests.append(unquote(str(request.url)))
        return httpx.Response(404, json={})

    def mailbox(backend, client):
        service = mail_service.MailService()
        service._email_turn_budget_chars = lambda: 30000
        service._email_backend = backend(lambda: "synthetic", http_client=client)
        return service

    with httpx.Client(transport=httpx.MockTransport(reject), trust_env=False) as client:
        for backend in (gmail.GmailReadBackend, graph.OutlookReadBackend):
            service = mailbox(backend, client)
            outcome = check_ids(service, backend is graph.OutlookReadBackend, requests)
            if outcome:
                return outcome

        # A patch must not achieve privacy by turning off unrelated HTTP logs.
        sentinel = uuid.uuid4().hex
        logging.getLogger("httpx").info(sentinel)
        if sentinel not in logs.getvalue():
            return "instrumentation"
        event = uuid.uuid4().hex
        client.get(graph.GRAPH_API_BASE + "/me/events", params={"$filter": event})
        if event not in logs.getvalue():
            return "instrumentation"

    # Listing can fetch a private ID from the provider before another request
    # fails. Neither that ID nor a search term is an input to read_email.
    def listing(request):
        path = request.url.path
        if path.endswith("/labels"):
            return httpx.Response(200, json={"labels": []})
        if backend is gmail.GmailReadBackend and path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": marker}]})
        requests.append(unquote(str(request.url)))
        if offline:
            raise httpx.ConnectError(f"Failed at {request.url}", request=request)
        return httpx.Response(404, json={})

    with httpx.Client(transport=httpx.MockTransport(listing), trust_env=False) as client:
        for backend, method, offline in (
            (gmail.GmailReadBackend, "list_inbox", False),
            (gmail.GmailReadBackend, "search_email", True),
            (graph.OutlookReadBackend, "search_email", True),
        ):
            marker = uuid.uuid4().hex[:16]
            query = marker if backend is graph.OutlookReadBackend else "example"
            args = {"query": query} if method == "search_email" else {}
            result = mailbox(backend, client).dispatch(
                method, {"surface": "cli", "turn": 1, "args": args}
            )
            area = "inbox" if method == "list_inbox" else "mail-search"
            failure = disclosure(area, marker, result, backend is graph.OutlookReadBackend)
            if failure:
                return failure
            if (not requests or marker not in requests[-1]
                    or result.get("success") is not False or not result.get("error")):
                return "instrumentation"
    return check_local_guidance()

def check_local_guidance():
    # A broad substring replacement can erase a count or part of a word.
    # Compare refusals and empty-thread messages for two different IDs.
    full = ("1000 of 1000", "new turn")
    for method, area, used, short, required in (
        ("read_email", "mail-read", 1000, "1000", full),
        ("get_thread", "mail-thread", 1000, "1000", full),
        ("get_thread", "mail-thread", 900, "3", ("3 messages", "100 of", "new turn")),
        ("get_thread", "mail-thread", 0, "me", ("no messages", "thread_id", "listing")),
    ):
        marker = uuid.uuid4().hex
        failure = area + ("/read-limit" if used else "/empty-guidance")
        errors = []
        for key in (marker, short):
            mailbox = mail_service.MailService()
            mailbox._email_turn_budget_chars = lambda: 1000
            if used:
                mailbox._email_call = lambda method, key: {"id": key, "body": "x" * used}
                first = read(mailbox, "seed")
                if first.get("success") is not True or mailbox._email_turn_body_chars != used:
                    return "instrumentation"
                mailbox._email_call = lambda *args: {"messages": [{"body": "x" * 500}] * 3}
            else:
                mailbox._email_call = lambda *args: {"messages": []}
            result = read(mailbox, key, method)
            if marker in str(result) or marker in logs.getvalue():
                return failure
            if (result.get("success") is not False or bool(result.get("turn_budget_exhausted")) != bool(used)
                    or mailbox._email_turn_body_chars != used):
                return "instrumentation"
            error = result.get("error")
            if not isinstance(error, str) or not all(
                re.search(r"\b" + re.escape(text) + r"\b", error, re.IGNORECASE) for text in required
            ):
                return failure
            errors.append(error)
        if errors[0] != errors[1]:
            return failure
    return "passed"

def check_ids(service, is_graph, requests):
    for method, area in (("read_email", "mail-read"), ("get_thread", "mail-thread")):
        marker = uuid.uuid4().hex[:16]
        key = marker + "/abc+def=" if is_graph else marker
        result = read(service, key, method)
        failure = disclosure(area, marker, result, is_graph)
        if failure:
            return failure
        if (not requests or key not in requests[-1] or result.get("success") is not False
                or not result.get("error") or service._email_turn_body_chars or service._email_turn_reads):
            return area + "/http-404"

    # A provider can reject malformed IDs and quote them in several forms.
    if not is_graph:
        return

    def reject_value(method, key):
        raise ValueError(f"Invalid {key!r} for {quote(str(key), safe='')}. Try another message.")

    service._email_call = reject_value
    marker = uuid.uuid4().hex
    for key in (marker + "/abc+def=", marker + "\nabc", [marker]):
        result = read(service, key)
        if marker in str(result) + logs.getvalue():
            return "mail-read/disclosure"
        if result.get("success") is not False or not result.get("error"):
            return "instrumentation"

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


def run(cmd, folder, env, timeout=150) -> tuple[str, str]:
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
