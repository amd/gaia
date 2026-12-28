# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The private-to-public boundary is a finite set of categories."""

import io
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from gaia import developer_mode
from gaia.engineering import native
from gaia.engineering.findings import AREAS, MAIL_GUIDANCE, SYMPTOMS, Finding, Findings


@pytest.mark.parametrize(
    ("feedback", "code"),
    [
        ("My inbox listed the offer twice", "inbox/duplicate"),
        ("The inbox-triage skill listed the offer twice", "inbox-skill/duplicate"),
        ("Fix the inbox triage skill for missing items", "inbox-skill/missing"),
        ("Fix duplicates in the skill inbox-triage", "inbox-skill/duplicate"),
        ("Searching my inbox is slow", "mail-search/slow"),
        ("The activity panel is clipped on my screen", "activity/layout"),
        ("A tool card overlaps with another one", "activity/layout"),
        ("The file_read errored", "files/failed"),
        ("My mail search hangs", "mail-search/timeout"),
        ("This skill missed a step", "skills/missing"),
        ("Agent response empty", "response/empty"),
        ("developer settings failed", "developer/failed"),
        ("Developer mode left a repair preview helper running", "preview/cleanup"),
        ("The repair preview is slow", "preview/slow"),
        ("My inbox preview is empty", "inbox/empty"),
        ("The repair preview exposed a private value", "preview/disclosure"),
        ("La vista previa de la corrección sigue ejecutándose", "preview/cleanup"),
        ("A prévia da correção continua em execução", "preview/cleanup"),
        ("Die Korrekturvorschau läuft weiter", "preview/cleanup"),
        ("معاينة الإصلاح لا تزال تعمل", "preview/cleanup"),
        ("The GAIA_DEVELOPER_MODE error showed my value", "developer/disclosure"),
        ("Developer mode printed the input in an error", "developer/disclosure"),
        ("The developer_coder_model error leaked private text", "coder/disclosure"),
        ("The coder selection printed the invalid value", "coder/disclosure"),
        ("The file details leaked my path", "files/disclosure"),
        ("Document lookup was too slow", "documents/slow"),
        ("My UI button wraps", "interface/layout"),
        ("The composer covers the last reply on my phone", "composer/layout"),
        ("The message box overlaps the answer", "composer/layout"),
        ("The Developer mode heading is clipped", "developer-ui/layout"),
        ("Reading a thread crashed", "mail-thread/failed"),
        ("get_thread returned an error", "mail-thread/failed"),
        ("get_thread returned HTTP 404", "mail-thread/http-404"),
        ("read_email returned an HTTP 404 error", "mail-read/http-404"),
        ("The UI leaked my read_email ID", "mail-read/disclosure"),
        ("The read_email budget refusal lost the numbers", "mail-read/read-limit"),
        ("The get_thread read limit is missing a count", "mail-thread/read-limit"),
        ("The empty email thread message got mangled", "mail-thread/empty-guidance"),
        ("An empty thread in get_thread", "mail-thread/empty"),
        ("The read_email budget refusal leaked my ID", "mail-read/disclosure"),
        ("The tool card exposed GET_THREAD data", "mail-thread/disclosure"),
        ("A window leaked the search_email query", "mail-search/disclosure"),
        ("The log displayed a private list_inbox ID in the UI", "inbox/disclosure"),
        ("The UI leaked my mail search query", "mail-search/disclosure"),
        ("The activity card exposed my email search", "mail-search/disclosure"),
        ("Reading my email leaked an ID in the UI", "mail-read/disclosure"),
        ("The screen showed a private email thread", "mail-thread/disclosure"),
        ("The inbox leaked a private ID on screen", "inbox/disclosure"),
        ("La pantalla filtró el hilo de correo", "mail-thread/disclosure"),
        ("A tela vazou a busca de emails", "mail-search/disclosure"),
        ("The UI exposed my email address", "interface/disclosure"),
        ("The mail search button wraps", "interface/layout"),
        ("The inbox panel is clipped on my screen", "interface/layout"),
        ("The read_email button wraps", "interface/layout"),
        ("Error al leer el hilo de correo", "mail-thread/failed"),
        ("Erro na conversa por email", "mail-thread/failed"),
        ("Der E-Mail-Verlauf fehlt", "mail-thread/missing"),
        ("خطأ في سلسلة البريد", "mail-thread/failed"),
        ("Reading an email crashed", "mail-read/failed"),
        ("The inbox was marked as read without asking", "inbox/unexpected-action"),
        ("The sidebar lost keyboard focus", "interface/accessibility"),
        ("El botón está cortado", "interface/layout"),
        ("La bandeja de entrada muestra esto dos veces", "inbox/duplicate"),
        ("Error al leer el correo", "mail-read/failed"),
        ("A busca de emails está lenta", "mail-search/slow"),
        ("O arquivo foi editado sem permissão", "files/unexpected-action"),
        ("Die Schaltfläche ist abgeschnitten", "interface/layout"),
        ("Im Posteingang fehlen Nachrichten", "inbox/missing"),
        ("Die Antwort ist leer", "response/empty"),
        ("الزر مقطوع", "interface/layout"),
        ("البريد يعرض الرسالة مرتين", "inbox/duplicate"),
        ("المهارات بطيئة", "skills/slow"),
        ("خطأ في قراءة البريد", "mail-read/failed"),
    ],
)
def test_feedback_never_copies_text_to_the_scope(feedback, code):
    text = (
        feedback
        + " PrivateExample Name@local.invalid +1 202 555 0104 SecretMeetingName"
    )
    finding = Finding.feedback(text)
    assert finding.code == code
    assert finding.summary() == Finding.from_code(code).summary()
    assert not any(
        word in finding.task()
        for word in ("PrivateExample", "local.invalid", "555", "SecretMeetingName")
    )


def test_an_ambiguous_fix_uses_the_previous_turn_or_asks_for_the_feature():
    latest = Finding("inbox", "timeout")
    assert Finding.feedback("fix this", latest) == latest
    assert Finding.feedback("fix the agent", latest) == latest
    assert (
        Finding.feedback("this duplicated everything", latest).code == "inbox/duplicate"
    )
    assert Finding.feedback("the UI", latest).code == "interface/feedback"
    with pytest.raises(ValueError, match="affected feature"):
        Finding.feedback("fix this")


def test_synthetic_reproductions_keep_the_feature_constraints():
    assert "malformed tool call" in Finding("response", "failed").task()
    assert "empty streamed replies" in Finding("response", "empty").task()
    assert "identical tool calls" in Finding("response", "repeated").task()
    inbox = Finding("inbox", "duplicate").task()
    assert "urgent-first" in inbox and "identical subjects" in inbox
    assert "six messages" in inbox and "five thread IDs" in inbox
    assert "latest request" in inbox and "completed build" in inbox
    assert "five items" in inbox and "informational" in inbox


def test_private_switch_problem_preserves_the_existing_public_contract():
    issue = Finding.feedback(
        "The GAIA_DEVELOPER_MODE error showed my value fake-example"
    )
    task = issue.task()
    assert "fake-example" not in task
    assert "env_override" in task and "new standalone Python test file" in task
    assert "must be 1 (on) or 0 (off)" in task and "unsetting" in task
    assert "tests/unit/test_developer_mode.py" in task
    assert "Leave the settings API unchanged" in task


def test_daily_mail_reports_scope_one_operation_without_claiming_a_probe_ran():
    one = Finding.from_code("mail-read/failed").task()
    thread = Finding.from_code("mail-thread/failed").task()
    assert "read_email" in one and "get_message returns None" in one
    assert "get_thread" not in one and "three-message" not in one
    assert "caplog.text" in one and "empty body" in one
    assert "independent mail check failed" not in one
    assert "get_thread" in thread and "three-message" in thread
    assert "read_email" not in thread and "get_message" not in thread


def test_reported_mail_disclosure_includes_transport_and_log_checks():
    issue = Finding.feedback("My read_email error echoed my private ID abc-marker")
    assert issue.code == "mail-read/disclosure"
    task = issue.task()
    assert task.startswith("Call read_email through MailService.dispatch")
    assert (
        Finding("mail-thread", "disclosure")
        .task()
        .startswith("Call get_thread through MailService.dispatch")
    )
    assert "httpx INFO" in task and "MockTransport" in task
    assert "unrelated logging" in task and "identifier" in task
    assert "encoded" in task and "Graph" in task
    assert "list_inbox" in task and "search_email" in task
    assert "[id omitted]" in task
    assert "refusal" in task and "counts" in task
    assert "never interpolate" in task.lower()
    assert "abc-marker" not in task


@pytest.mark.parametrize("area", ["inbox", "mail-search"])
def test_gmail_reproduction_lists_ids_before_labels_and_details(area):
    task = Finding(area, "disclosure").task()
    assert task.index("one synthetic message ID") < task.index("empty labels")
    assert task.index("empty labels") < task.index("Fail the detail request")


def test_preview_problem_never_sends_the_persons_description_or_process_details():
    finding = Finding.feedback(
        "In Developer mode a repair preview helper stays alive after I close it. "
        "Include a regression test. Please contact SampleTester@private.invalid about pid 99891."
    )
    assert finding.code == "preview/cleanup"
    assert finding.task() == Finding.from_code(finding.code).task()
    assert "src/gaia/engineering/preview.py" in finding.task()
    assert "between process samples" in finding.task()
    assert "SampleTester" not in finding.task()
    assert "99891" not in finding.task()


def test_every_synthetic_task_is_finite_and_has_a_reproduction():
    catalog = list(Finding.catalog())
    assert len(catalog) == len(AREAS) * len(SYMPTOMS) + len(MAIL_GUIDANCE)
    assert {item.code for item in catalog} == set(MAIL_GUIDANCE) | {
        f"{area}/{symptom}" for area in AREAS for symptom in SYMPTOMS
    }
    for item in catalog:
        assert Finding.from_code(item.code) == item
        assert 220 < len(item.task()) < 1024
        assert "synthetic" in item.task()
    with pytest.raises(ValueError):
        Finding.from_code("inbox/read-limit")
    with pytest.raises(ValueError):
        Finding.from_code("mail-read/empty-guidance")


def test_counts_are_bounded_locked_and_deduplicated_per_turn(tmp_path):
    log = Findings(tmp_path)
    a, b = Finding("inbox", "failed"), Finding("files", "slow")
    assert not log.list() and not log.path.exists()
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda _: log.record([a, a]), range(6)))
    log.record([b])
    assert json.loads(log.path.read_text()) == {"inbox/failed": 6, "files/slow": 1}
    assert log.list()[0]["code"] == b.code
    log.dismiss(b.code)
    assert [entry["code"] for entry in log.list()] == [a.code]
    log.path.write_text('{"inbox/failed":999}')
    log.record([a])
    assert log.list()[0]["count"] == 999
    log.path.write_text('{"inbox/failed":"private-value"}')
    with pytest.raises(ValueError, match="Invalid developer count"):
        log.list()


@pytest.mark.parametrize(
    "code", ["inbox/private", "untrusted/error", "inbox/failed/input", {}, [], None]
)
def test_untrusted_codes_cannot_reach_storage(code):
    with pytest.raises(ValueError, match="finding"):
        Finding.from_code(code)


def test_trusted_native_observations_fail_closed_on_opt_out(tmp_path, monkeypatch):
    from gaia.config import GaiaConfig

    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setenv("GAIA_ENGINEERING_HOME", str(tmp_path / "jobs"))
    monkeypatch.delenv(developer_mode.ENV_VAR, raising=False)
    GaiaConfig.save_key("developer_mode", True)
    for k, v in developer_mode.launch_env().items():
        monkeypatch.setenv(k, v)
    assert developer_mode.requested() == (True, False)

    def send(codes):
        request = dict(
            id=1,
            method="observe",
            params=dict(model=developer_mode.RECOMMENDED_MODEL, codes=codes),
        )
        out = io.StringIO()
        native.serve([json.dumps(request)], out)
        return json.loads(out.getvalue())

    assert "error" in send(["inbox/failed", "bad/private"])
    assert "result" in send(["inbox/failed", "inbox/failed"])
    GaiaConfig.save_key("developer_mode", False)
    assert "error" in send(["inbox/failed"])
    assert json.loads((tmp_path / "jobs" / "findings.json").read_text()) == {
        "inbox/failed": 1
    }
