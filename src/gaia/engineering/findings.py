# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A closed vocabulary between private use and public-source development.

No string from a turn, log, tool payload or feedback form is interpolated
into a task. Only the following locally authored reproductions can cross
that boundary. A new category needs a synthetic example and a test.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from gaia.engineering.repository import repository_lock
from gaia.engineering.store import atomic_json, read_json

# Keep the pointers narrow. A guided read is much cheaper than a repository walk.
AREAS = {
    "inbox": (
        "Inbox triage",
        "Inspect hub/skills/inbox-triage/SKILL.md and the read tools in cpp/agents/gaiacpp/mail_tools.cpp. "
        "Use an artificial inbox with two messages in a single thread, one unread newsletter and one "
        "request awaiting a reply. Triage each thread once. Do not contact a mailbox, draft or send mail.",
    ),
    "mail-search": (
        "Mail search",
        "Check search_email in src/gaia/mail_service.py and cpp/agents/gaiacpp/mail_tools.cpp. "
        "Use a fake mailbox with two pages, one duplicate result and an empty final page. "
        "Preserve access checks and distinguish empty results from a failed lookup.",
    ),
    "mail-read": (
        "Reading a thread",
        "Check read_email and get_thread in src/gaia/mail_service.py and cpp/agents/gaiacpp/mail_tools.cpp. "
        "Use a synthetic three-message thread with one unavailable message. "
        "Show partial coverage without inventing text or asking for broader access.",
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
    "activity": (
        "Activity history",
        "Inspect src/gaia/apps/webui/src/components/AgentActivity.tsx and AgentActivityViews.tsx in "
        "the same directory. Simulate a long tool title, an error, then a retry at 390px and 1280px. "
        "Keep status, focus and actions visible.",
    ),
    "developer": (
        "Developer settings",
        "Inspect src/gaia/developer_mode.py and tests/unit/test_developer_mode.py. "
        "Use synthetic saved settings, explicit overrides and a missing account. "
        "Keep Developer mode off by default. Never echo a setting value or credential.",
    ),
    "response": (
        "Agent responses",
        "Inspect the native turn loop in cpp/src/agent.cpp and related mocked tests. "
        "Use a stub provider returning a partial response, a tool error and a successful retry. "
        "Preserve cancellation, confirmation requirements and accurate final status.",
    ),
}

SYMPTOMS = {
    "disclosure": "A diagnostic repeated private input. Use a synthetic marker and ensure errors omit the value while retaining recovery instructions.",
    "failed": "A tool reported failure. Exercise an unavailable item followed by a valid item and check recovery.",
    "timeout": "A request timed out. Use a stalled fake and check bounded cancellation and retry.",
    "slow": "A step was slow even after excluding approval time. Check redundant work with an invocation counter.",
    "repeated": "Repeated attempts failed in one turn. Check that the same failure cannot cause a retry loop.",
    "empty": "The outcome was empty. Distinguish no matches from unavailable or incomplete data.",
    "duplicate": "Results were repeated. Test stable ordering and deduplication without dropping distinct items.",
    "missing": "An expected item was absent. Check pagination, truncation and truthful partial results.",
    "layout": "A control or text was clipped. Reproduce overflow and verify narrow and desktop layouts.",
    "feedback": "The reported behavior did not match expectations. Check the synthetic case against existing tests.",
}

# Keyword matches select constants. They never supply values to a template.
_AREA_WORDS = (
    ("activity", r"activity|tool card|tool (?:row|history)|step history"),
    ("developer", r"developer|dev mode|developer_mode|gaia_developer_mode"),
    (
        "interface",
        r"layout|screen|window|mobile|interface|ui|ux|button|sidebar|composer|overflow|wrap|clipp\w*",
    ),
    (
        "mail-search",
        r"search_email|search(?:ing)? (?:my )?(?:mail|email|inbox)|mail search",
    ),
    (
        "mail-read",
        r"read_email|get_thread|read(?:ing)? (?:an? )?(?:email|thread)|mail thread",
    ),
    ("inbox", r"inbox|triag\w*|e-?mails?|mailbox|mail|outlook|gmail|list_inbox"),
    ("skills", r"skills?|load_skill|run_skill_tool"),
    ("documents", r"documents?|pdf|rag|indexing"),
    ("files", r"files?|folders?|file_read|file_search|file_write|file_edit"),
    ("response", r"response|answers?|stream\w*|provider|assistant|agent"),
)
_SYMPTOM_WORDS = (
    (
        "disclosure",
        r"leak\w*|disclos\w*|expos\w*|redact\w*|echo\w*|"
        r"(?:print\w*|reveal\w*|show\w*|display\w*|includ\w*|log\w*)\b.{0,60}"
        r"\b(?:input|value|secret|credential\w*|key|personal|private|address)",
    ),
    ("duplicate", r"duplicat\w*|twice|dedup\w*|repeat(?:s|ed)?"),
    ("layout", r"clipp\w*|overflow\w*|overlap\w*|cut off|wrap\w*|offscreen|cropp\w*"),
    ("empty", r"empty|no results?|nothing"),
    ("missing", r"miss\w*|skipp\w*|absent|lost|truncat\w*"),
    ("timeout", r"tim(?:e|ed)[ -]?out|stalled|hung|hang\w*"),
    ("slow", r"slow\w*|latency|lag\w*|too long"),
    ("repeated", r"retry|retries|loop\w*"),
    ("failed", r"error\w*|fail\w*|crash\w*|exception\w*"),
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
        if self.area not in AREAS or self.symptom not in SYMPTOMS:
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
    def feedback(cls, text: str, latest: Finding | None = None) -> Finding:
        """Classify locally. An ambiguous report needs an area or a preceding observation."""
        if not isinstance(text, str) or not text.strip() or len(text) > 4096:
            raise ValueError("Describe the issue in 1 to 4096 characters")
        lowered = text.casefold()
        area = _select(_AREA_WORDS, lowered) or (latest.area if latest else None)
        if not area:
            raise ValueError(
                "Choose the affected feature, such as inbox, skills, files or Agent UI"
            )
        symptom = _select(_SYMPTOM_WORDS, lowered)
        if not symptom:
            symptom = latest.symptom if latest and latest.area == area else "feedback"
        return cls(area, symptom)

    def task(self) -> str:
        if self.code == "developer/disclosure":
            return (
                "Developer settings. Check env_override in src/gaia/developer_mode.py. "
                "Use a synthetic invalid GAIA_DEVELOPER_MODE value named marker. The error must reject it "
                "without echoing the value and must still explain how to select 1, 0 or unset. "
                "If already correct, make no change. Otherwise add a small standalone Python regression."
            )
        return (
            f"{AREAS[self.area][0]}. {SYMPTOMS[self.symptom]} {AREAS[self.area][1]} "
            "Find a specific defect that explains this behavior before editing. If the reproduction "
            "already works, report no change. Use only synthetic data in regressions."
        )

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
            if type(count) is not int or not 1 <= count <= 999:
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
