# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A closed vocabulary between private use and public-source development.

No string from a turn, log, tool payload or feedback form is interpolated
into a task. Only the following locally authored reproductions can cross
that boundary. A new category needs a synthetic example and a test.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from gaia.engineering.repository import repository_lock
from gaia.engineering.store import atomic_json, is_json_integer, read_json

INBOX_SKILL = "hub/skills/inbox-triage/SKILL.md"
INBOX_SKILL_SCOPE = f"Change only {INBOX_SKILL} and add a new tests/unit/test_*.py."
_INBOX_EXAMPLE = (
    "Use an artificial inbox of six messages across five thread IDs. Include two messages in a single thread with a "
    "changed request, a distinct thread with the same subject, an older urgent request, a new "
    "newsletter and a completed build. Ask for one bullet per conversation including informational "
    "items. Check for exactly five items, one per ID, with the latest request. Keep identical "
    "subjects separate across IDs and preserve urgent-first ordering. Never access real mail or send."
)

# Keep the pointers narrow. A guided read is much cheaper than a repository walk.
AREAS = {
    "inbox": (
        "Inbox triage",
        f"Inspect {INBOX_SKILL} and the read tools in cpp/agents/gaiacpp/mail_tools.cpp. {_INBOX_EXAMPLE}",
    ),
    "inbox-skill": (
        "Inbox triage skill",
        f"{INBOX_SKILL_SCOPE} Preserve read-only instructions. Test the written guidance. {_INBOX_EXAMPLE}",
    ),
    "mail-search": (
        "Mail search",
        "Check search_email in src/gaia/agents/tools/email_tools.py via src/gaia/mail_service.py. "
        "Use a fake mailbox with two pages, one duplicate result and an empty final page. "
        "Preserve access checks and distinguish empty results from a failed lookup.",
    ),
    "mail-read": (
        "Reading a message",
        "Inspect read_email in src/gaia/agents/tools/email_tools.py at the get_message call. "
        "Use one missing synthetic message ID followed by one valid message with an empty body "
        "in the same turn. Preserve successful reads and thread handling.",
    ),
    "mail-thread": (
        "Reading a thread",
        "Check get_thread in src/gaia/agents/tools/email_tools.py via src/gaia/mail_service.py. "
        "Use a synthetic three-message thread with one unavailable message and one valid empty body. "
        "Show partial coverage without guessing what a provider returned or asking for broader access.",
    ),
    "skills": (
        "Skill selection",
        "Check load_skill in cpp/agents/gaiacpp/gaia_agent.cpp and the bundled skills under hub/skills. "
        "Use a disposable skill with a missing optional tool followed by a valid one. "
        "Keep unrelated skills usable and give an actionable explanation.",
    ),
    "files": (
        "File operations",
        "Inspect cpp/src/file_tools.cpp and cpp/tests/test_file_tools.cpp. Use two synthetic files "
        "with the same basename in different directories, one missing. Keep directory confinement.",
    ),
    "documents": (
        "Document retrieval",
        "Inspect document tools in cpp/agents/gaiacpp and their tests. Use two artificial short documents, "
        "one containing a unique term, plus an empty result. Preserve source attribution.",
    ),
    "interface": (
        "Agent UI layout",
        "Inspect the Agent UI under src/gaia/apps/webui/src/components. Use long synthetic labels at "
        "390px and 1280px viewport widths. Check that content wraps and actions remain reachable.",
    ),
    "composer": (
        "Chat composer",
        "Inspect src/gaia/apps/webui/src/components/Composer.tsx at the boxRef element first. "
        "Use a synthetic conversation at 390x844 and 1280x800 in light and dark themes.",
    ),
    "developer-ui": (
        "Developer panel",
        "Inspect src/gaia/apps/webui/src/components/settings/DeveloperSettings.tsx and its CSS. "
        "Use synthetic settings at 1280x800 in light and dark themes.",
    ),
    "activity": (
        "Activity history",
        "Inspect src/gaia/apps/webui/src/components/AgentActivity.tsx and AgentActivityViews.tsx in "
        "the same directory. Simulate a long tool title, an error, then a retry at 390px and 1280px. "
        "Keep status, focus and actions visible.",
    ),
    "preview": (
        "Repair preview",
        "Inspect the preview server in src/gaia/engineering/preview.py. "
        "Use a disposable profile. Start and stop one preview while a separate "
        "GAIA session stays open. Keep its data and processes independent.",
    ),
    "developer": (
        "Developer settings",
        "Inspect src/gaia/developer_mode.py and tests/unit/test_developer_mode.py. "
        "Use synthetic saved settings, explicit overrides and a missing account. "
        "Keep Developer mode off by default. Never echo a setting value or credential.",
    ),
    "coder": (
        "Repair settings",
        "Inspect check_coder and check_coder_model in src/gaia/developer_mode.py. "
        "Use synthetic invalid selections for both the coder and the model. "
        "Preserve the allowed choices, configuration instructions and explicit errors.",
    ),
    "response": (
        "Agent responses",
        "Inspect the native turn loop in cpp/src/agent.cpp and related mocked tests. "
        "Use a stub provider, including a successful turn after the failure. "
        "Preserve cancellation, confirmation requirements and accurate final status.",
    ),
}

_MAIL_READS = (("mail-read", "read_email"), ("mail-thread", "get_thread"))
_MAIL_OPERATIONS = (
    *_MAIL_READS,
    ("mail-search", "search_email"),
    ("inbox", "list_inbox"),
)

# Append implementation hints to the same scenario the probe and draft use.
_MAIL_READ_HINT = (
    "In src/gaia/agents/tools/email_tools.py check _fail, read_email and get_thread. "
    "Scrub provider errors with '[id omitted]' using str even for lists. Never interpolate "
    "IDs into refusals or empty threads. Leave ID-free text intact. "
)
_MAIL_LIST_HINT = (
    "Inspect src/gaia/agents/tools/email_tools.py. Have Gmail list one synthetic message ID, "
    "then return empty labels. Fail the detail request. "
)
_MAIL_TRANSPORT_HINT = (
    "In src/gaia/agents/tools/_email/gmail.py and src/gaia/agents/tools/_email/graph.py "
    "omit paths and exception text in _get for list_inbox and search_email. Keep type and "
    "status. In src/gaia/agents/tools/_email/__init__.py mask httpx INFO URLs with '[mail "
    "request]' for ALL Gmail requests. For Graph only, match me/messages, me/mailFolders, "
    "me/sendMail. Keep events and unrelated logging."
)

# Each of these fixed exercises can be recovered later from just the code.
# A rejected HTTP request is a distinct symptom from an empty backend reply.
MAIL_HTTP = {
    f"{area}/{symptom}": (
        f"Call {operation} through MailService.dispatch with a synthetic mailbox. "
        "Use an httpx MockTransport returning HTTP 404. "
        + (
            "For Gmail and Graph omit the identifier (raw, repr and URL-encoded) from "
            "results and httpx INFO logs. Preserve unrelated logging. Check that "
            "budget refusals omit IDs without changing counts."
            if symptom == "disclosure"
            else "Confirm the request reaches the transport, returns a useful error "
            "without the identifier and charges no read budget."
        )
    )
    for area, operation in _MAIL_READS
    for symptom in ("disclosure", "http-404")
}
MAIL_HTTP["inbox/disclosure"] = (
    "Call list_inbox on a synthetic mailbox. Use httpx MockTransport to return "
    "a Gmail message ID, then HTTP 404 for its details. Keep the status without "
    "including the ID or request path in the tool result or logs."
)
MAIL_HTTP["mail-search/disclosure"] = (
    "Call search_email on a synthetic mailbox. Raise httpx.ConnectError with "
    "the request URL in a MockTransport. Omit Gmail message IDs and Graph "
    "search terms from errors and logs. Preserve the exception type."
)

# These failures happen without a transport error. Keep the exact exercise
# through a deferred repair and its draft using only the finding code.
MAIL_GUIDANCE = {
    f"{area}/read-limit": (
        "Use a synthetic mailbox with a 1000-character turn budget. Read a "
        f"1000-character body, then call {operation} in that turn. Compare a long ID "
        "with '1000'. The refusal should keep the counts (1000 of 1000) and advise "
        "a new turn. Keep the ID out of errors and logs."
        + (
            " Repeat after reading 900 characters with a three-message thread and "
            "ID '3'. Preserve the 3 messages and 100 remaining characters."
            if area == "mail-thread"
            else ""
        )
    )
    for area, operation in _MAIL_READS
}
MAIL_GUIDANCE["mail-thread/empty-guidance"] = (
    "Call get_thread with a synthetic empty thread. Compare a long ID with 'me'. "
    "Both errors must explain that there are no messages and suggest getting a "
    "thread_id from a listing or search. Omit the ID from errors and logs."
)

# Share the reproduction with publication, even when the user returns to
# Findings later and the original self-test screenshots are unavailable.
BROWSER_LAYOUTS = {
    "composer/layout": (
        "Scroll .messages-scroll to the bottom. The last reply must end above the visible .composer."
    ),
    "developer-ui/layout": (
        "Open Advanced settings. Scroll #developer-mode-title into view. "
        "Its center must be on screen and unobstructed."
    ),
}
UI_REGRESSION = (
    "Keep the original tests, visual fixtures and probes intact. "
    "Fix the component and add a separate focused Vitest .test.tsx regression under "
    "src/gaia/apps/webui/src. Follow existing tests and use a stable DOM assertion."
)

# The only evidence carried forward from a turn is an allowlisted pair.
# Vary the reproduction with the failure without attaching any source event.
REPRODUCTIONS = {
    **BROWSER_LAYOUTS,
    "preview/cleanup": (
        "On Windows a preview helper can lose its parent between process samples. "
        "When the preview interpreter exits, the helper must exit too, even if "
        "the host never saw it. Test this while the main app remains alive. "
        "Do not rely on the main app exiting to release the temporary profile."
    ),
    "mail-read/failed": (
        "When get_message returns None, read_email must report a useful error "
        "without the message ID in any diagnostic or log, charge no budget "
        "and accept the next read. Assert the ID is absent from the full returned "
        "error and caplog.text."
    ),
    "response/repeated": "Replay repeated identical tool calls. Verify a bounded stop, distinct calls still work and no side effect repeats.",
    "response/empty": "Replay empty streamed replies with no tool calls. Check recovery on the next valid reply and a truthful stop if all replies stay empty.",
    "response/failed": "Send a malformed tool call followed by a valid one. Check recovery without executing invalid arguments or claiming a failed tool ran.",
}

SYMPTOMS = {
    "http-404": "A request returned HTTP 404. Use a mock transport to test an unavailable resource followed by a valid one.",
    "cleanup": "Work continued after the user stopped it. Check that only resources owned by that operation are released.",
    "disclosure": "A diagnostic repeated private input. Use a synthetic marker and ensure errors omit the value while retaining recovery instructions.",
    "failed": "A tool reported failure. Exercise an unavailable item followed by a valid item and check recovery.",
    "timeout": "A request timed out. Use a stalled fake and check bounded cancellation and retry.",
    "slow": "A step was slow even after excluding approval time. Check redundant work with an invocation counter.",
    "repeated": "Repeated attempts failed in one turn. Check that the same failure cannot cause a retry loop.",
    "empty": "The outcome was empty. Distinguish no matches from unavailable or incomplete data.",
    "duplicate": "Results were repeated. Test stable ordering and deduplication without dropping distinct items.",
    "missing": "An expected item was absent. Check pagination, truncation and truthful partial results.",
    "layout": "A control or text was clipped. Reproduce overflow and verify narrow and desktop layouts.",
    "accessibility": "A control was unreachable. Check keyboard order, activation, visible focus, accessible name and focus restoration after dismissal.",
    "unexpected-action": "A read-only step changed state. Use a recording fake and verify no write-side operation runs without a distinct explicit request and required approval.",
    "feedback": "The reported behavior did not match expectations. Check the synthetic case against existing tests.",
}

# Keyword matches select constants. They never supply values to a template.
# Keep all five Agent UI locales on this side of the privacy boundary. We do
# not ask a provider to translate or summarize the person's feedback.
_MAIL_AREA_WORDS = (
    (
        "mail-search",
        r"search_email|search(?:ing)? (?:my )?(?:(?:e-?)?mail|inbox)|(?:e-?)?mail search|"
        r"(?:busca\w*|pesquisa\w*|búsqueda) (?:de |en |no )?(?:correos?|e-?mails?)|"
        r"(?:e-?)?mail-?suche|(?:ال)?بحث في البريد",
    ),
    (
        "mail-thread",
        r"get_thread|read(?:ing)? (?:(?:an?|my) )?(?:(?:e-?)?mail )?thread|(?:e-?)?mail thread|"
        r"hilo de correo|conversa (?:de|por) e-?mail|(?:e-?)?mail-?verlauf|سلسلة البريد",
    ),
    (
        "mail-read",
        r"read_email|read(?:ing)? (?:(?:an?|my) )?e-?mail|"
        r"(?:leer|ler) (?:el |o )?(?:correo|e-?mail)|قراءة البريد",
    ),
    (
        "inbox",
        r"inbox|triag\w*|mailbox|list_inbox|"
        r"bandeja de entrada|correos?|caixa de entrada|posteingang|postfach|(?:ال)?بريد|(?:ال)?وارد",
    ),
)
_AREA_WORDS = (
    (
        "preview",
        r"(?:repair|fix|developer|gaia) preview|preview (?:server|helper|process)|"
        r"vista previa de la corrección|prévia da correção|korrekturvorschau|معاينة الإصلاح",
    ),
    (
        "coder",
        r"developer_coder(?:_model)?|coder(?: model| setting| selection)?|repair model|"
        r"coding agent|modelo de reparaci[oó]n|modelo de correção|reparaturmodell|نموذج الإصلاح",
    ),
    (
        "activity",
        r"activity|tool card|tool (?:row|history)|step history|atividades?|actividad(?:es)?|aktivität\w*|(?:ال)?نشاط",
    ),
    (
        "developer-ui",
        r"(?:developer|dev)(?: mode)? (?:panel|heading|title)|developer-mode-title",
    ),
    (
        "composer",
        r"composer|message box|chat input|reply box|cuadro de mensaje|caixa de mensagem|"
        r"nachrichtenfeld|حقل الرسالة",
    ),
    (
        "developer",
        r"developer|dev mode|developer_mode|gaia_developer_mode|desarrollador|desenvolvedor|entwickler\w*|(?:ال)?مطور",
    ),
    (
        "interface",
        r"layout|screen|window|mobile|interface|ui|ux|button|sidebar|overflow|wrap|clipp\w*|"
        r"pantalla|ventana|botón|interfaz|tela|janela|botão|barra lateral|"
        r"bildschirm|fenster|schaltfläche|seitenleiste|oberfläche|(?:ال)?(?:شاشة|زر|واجهة|نافذة)",
    ),
    *_MAIL_AREA_WORDS,
    # An address may be the leaked value, without a mail operation.
    ("inbox", r"e-?mails?|mail|outlook|gmail"),
    (
        "skills",
        r"skills?|load_skill|run_skill_tool|habilidad(?:e|es)?|fähigkeit(?:en)?|(?:ال)?مهار(?:ة|ات)",
    ),
    ("documents", r"documento?s?|pdf|rag|indexing|dokument\w*|(?:ال)?مستند(?:ات)?"),
    (
        "files",
        r"files?|folders?|file_read|file_search|file_write|file_edit|archivos?|carpetas?|arquivos?|pastas?|datei(?:en)?|ordner|(?:ال)?ملف(?:ات)?",
    ),
    (
        "response",
        r"responses?|answers?|stream\w*|provider|assistant|respuestas?|respostas?|antwort\w*|(?:ال)?(?:رد|إجابة)",
    ),
)
_SYMPTOM_WORDS = (
    (
        "disclosure",
        r"leak\w*|disclos\w*|expos\w*|redact\w*|echo\w*|filtró|vazou|verriet|veröffentlicht|سرّب|كشف|"
        r"(?:print\w*|reveal\w*|show\w*|display\w*|includ\w*|log\w*)\b[^.!?\r\n]{0,60}"
        r"\b(?:input|value|secret|credential\w*|key|personal|private|address)",
    ),
    (
        "unexpected-action",
        r"without (?:asking|permission|approval)|marked as read|sin permiso|sem permissão|ohne erlaubnis|بدون إذن",
    ),
    ("http-404", r"http[ /-]+404"),
    (
        "cleanup",
        r"(?:still|keeps?) running|left\b[^.!?\r\n]{0,48}\brunning|stays? alive|"
        r"orphaned (?:process|helper)|won't stop|doesn't stop|"
        r"sigue ejecutándose|continua em execução|läuft weiter|لا تزال تعمل",
    ),
    (
        "duplicate",
        r"duplica\w*|twice|dedup\w*|repeat(?:s|ed)?|dos veces|duas vezes|doppelt\w*|zweimal|مكرر\w*|مرتين",
    ),
    (
        "accessibility",
        r"keyboard|screen reader|focus|tab key|teclado|lector de pantalla|leitor de tela|tastatur|screenreader|fokus|لوحة المفاتيح",
    ),
    (
        "layout",
        r"(?:cover\w*|hides?|obscur\w*) (?:the )?(?:last )?(?:answer|reply|message)|"
        r"clipp\w*|overflow\w*|overlap\w*|cut off|wrap\w*|offscreen|cropp\w*|"
        r"(?:re)?cortad\w*|superpo\w*|abgeschnitten|überlapp\w*|مقطوع\w*|متداخل\w*",
    ),
    (
        "empty",
        r"empty|no results?|nothing|vací[oa]s?|vazi[oa]s?|ist leer|leer(?:e|es|er)|فارغ\w*",
    ),
    (
        "missing",
        r"miss\w*|skipp\w*|absent|lost|truncat\w*|falta\w*|fehlt|fehlen|مفقود\w*",
    ),
    (
        "timeout",
        r"tim(?:e|ed)[ -]?out|stalled|hung|hang\w*|tiempo de espera|tempo limite|zeitüberschreitung|انتهت المهلة",
    ),
    ("slow", r"slow\w*|latency|lag\w*|too long|lent[oa]s?|langsam\w*|بط[يئ]\w*"),
    ("repeated", r"retry|retries|loop\w*|bucle|schleife|حلقة"),
    (
        "failed",
        r"error\w*|fail\w*|crash\w*|exception\w*|falló|falla\w*|erro|falh\w*|fehler\w*|abgestürzt|خطأ|فشل\w*",
    ),
)


def _select(patterns, text):
    return next(
        (name for name, pattern in patterns if re.search(rf"\b(?:{pattern})\b", text)),
        None,
    )


@dataclass(frozen=True)
class Finding:
    area: str
    symptom: str

    def __post_init__(self):
        if (
            not isinstance(self.area, str)
            or not isinstance(self.symptom, str)
            or self.area not in AREAS
            or (self.symptom not in SYMPTOMS and self.code not in MAIL_GUIDANCE)
        ):
            raise ValueError("Unknown developer finding")

    @property
    def code(self) -> str:
        return f"{self.area}/{self.symptom}"

    @classmethod
    def from_code(cls, code: str) -> Finding:
        if not isinstance(code, str) or code.count("/") != 1:
            raise ValueError("Invalid developer finding")
        return cls(*code.split("/"))

    @classmethod
    def catalog(cls) -> Iterator[Finding]:
        """Enumerate every allowed task, including operation-specific symptoms."""
        for area in AREAS:
            for symptom in SYMPTOMS:
                yield cls(area, symptom)
        for code in MAIL_GUIDANCE:
            yield cls.from_code(code)

    @classmethod
    def feedback(
        cls, text: str, latest: Finding | None = None, *, inbox_skill: bool = False
    ) -> Finding:
        """Classify locally. An ambiguous report needs an area or a preceding observation."""
        if not isinstance(text, str) or not text.strip() or len(text) > 4096:
            raise ValueError("Describe the issue in 1 to 4096 characters")
        lowered = text.casefold()
        symptom = _select(_SYMPTOM_WORDS, lowered)
        # A report can name both the surface showing a leak and the tool
        # responsible. Retain the operation so even a UI edit gets the probe.
        # A chat may narrow a generic paraphrase. The original request stays
        # in the UI or native agent. No prior tool can broaden a skill edit.
        area = None
        if inbox_skill or re.search(
            r"\b(?:inbox[- ]triage\s+skill|skill\s+inbox[- ]triage|(?:hub/)?skills/inbox-triage)\b",
            lowered,
        ):
            area = "inbox-skill"
        elif symptom == "disclosure":
            area = _select(_MAIL_OPERATIONS, lowered) or _select(
                _MAIL_AREA_WORDS, lowered
            )
        area = (
            area or _select(_AREA_WORDS, lowered) or (latest.area if latest else None)
        )
        if not area and re.search(r"\bagent\b", lowered):
            area = "response"
        if not area:
            raise ValueError(
                "Choose the affected feature, such as inbox, skills, files or Agent UI"
            )
        if area in ("mail-read", "mail-thread") and symptom in (
            None,
            "missing",
            "failed",
        ):
            if re.search(
                r"\b(?:read(?:ing)? limit|budget refusal|turn budget)\b", lowered
            ):
                return cls(area, "read-limit")
        if (
            area == "mail-thread"
            and symptom == "empty"
            and re.search(r"\b(?:error|guidance|message|explanation)\b", lowered)
        ):
            return cls(area, "empty-guidance")
        if not symptom:
            symptom = latest.symptom if latest and latest.area == area else "feedback"
        return cls(area, symptom)

    def task(self) -> str:
        if self.code in MAIL_GUIDANCE:
            return (
                f"{MAIL_GUIDANCE[self.code]} Inspect src/gaia/agents/tools/email_tools.py. "
                "Compose local explanations without inserting the ID. Preserve provider "
                "error redaction. Do not replace substrings in an ID-free message."
            )
        if self.code in BROWSER_LAYOUTS:
            hint = (
                " Check its positioning and narrow-screen styles. Render Composer as in "
                "__tests__/Composer.test.tsx with window.innerWidth set to the affected width. "
                "Assert on the rendered DOM or style. Avoid regex tests on source or CSS text."
                if self.area == "composer"
                else ""
            )
            return f"{BROWSER_LAYOUTS[self.code]} {AREAS[self.area][1]}{hint} {UI_REGRESSION}"
        if self.code in MAIL_HTTP:
            if self.symptom == "http-404":
                hint = (
                    "Inspect src/gaia/agents/tools/email_tools.py. Exercise both Gmail "
                    "and Graph. Preserve successful reads."
                )
            elif self.area in ("mail-search", "inbox"):
                hint = _MAIL_LIST_HINT
                if self.area == "mail-search":
                    hint += "For Graph fail the query directly. "
                hint += _MAIL_TRANSPORT_HINT
            else:
                hint = _MAIL_READ_HINT + _MAIL_TRANSPORT_HINT
            return (
                f"{MAIL_HTTP[self.code]} {hint} "
                "Never call a provider. If already correct, report no change."
            )
        if self.code == "developer/disclosure":
            return (
                "Developer settings. Check env_override in src/gaia/developer_mode.py. "
                "Reject an invalid GAIA_DEVELOPER_MODE value without echoing it. "
                "Keep the wording 'must be 1 (on) or 0 (off)' checked by tests/unit/test_developer_mode.py "
                "and the instructions for unsetting the variable. Leave the settings API unchanged. "
                "If already correct, make no change. Otherwise use a synthetic marker to test "
                "env_override directly in a new standalone Python test file."
            )
        case = REPRODUCTIONS.get(self.code, SYMPTOMS[self.symptom])
        return (
            f"{AREAS[self.area][0]}. {case} {AREAS[self.area][1]} "
            "Find a specific defect that explains this behavior before editing. If the reproduction "
            "already works, report no change. Use only synthetic data in regressions."
        )

    @classmethod
    def handoff(cls, context: str, summary: str = "") -> tuple[str, str]:
        """Build the entire outbound snapshot locally, including its title."""
        if not isinstance(summary, str) or not isinstance(context, str):
            raise ValueError("Describe the affected feature and symptom")
        finding = cls.feedback((summary + "\n" + context).strip())
        return finding.code, finding.task()

    def summary(self) -> dict:
        return {
            "code": self.code,
            "area": self.area,
            "symptom": self.symptom,
            "task": self.task(),
        }


class Findings:
    """Bounded per-profile counters. No transcript, trace identifiers, dates or tool names."""

    def __init__(self, root: Path):
        self.path = root / "findings.json"
        self.lock = root / "findings.lock"

    def _read(self):
        counts = read_json(self.path) if self.path.exists() else {}
        for code, count in counts.items():
            Finding.from_code(code)
            if not is_json_integer(count) or not 1 <= count <= 999:
                raise ValueError("Invalid developer count")
        return counts

    def record(self, events: list[Finding]):
        if not events:
            return
        with repository_lock(self.lock):
            counts = self._read()
            for event in dict.fromkeys(events):
                counts[event.code] = min(counts.pop(event.code, 0) + 1, 999)
            atomic_json(self.path, counts)

    def dismiss(self, code: str):
        finding = Finding.from_code(code)
        with repository_lock(self.lock):
            counts = self._read()
            counts.pop(finding.code, None)
            atomic_json(self.path, counts)

    def list(self) -> list[dict]:
        counts = self._read()
        return [
            dict(Finding.from_code(code).summary(), count=count)
            for code, count in reversed(counts.items())
        ]
