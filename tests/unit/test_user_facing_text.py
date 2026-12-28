# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Text the desktop app or the TUI can show must not send the user to a terminal.

A desktop install has no ``gaia`` on PATH and no ``pip``, so a reply that says
"run `gaia connectors connect google`" or "pip install ..." leaves the user
with nothing they can do (rc18: #7209). The same goes for features that are
gone: GAIA is one agent, so text must not offer an agent list, an agent
catalog, an Agent Hub or the standalone email agent (rc18: #7200).

The scan reads every string the agent, its tools and the Agent UI backend can
produce, the Agent UI's English strings, and the TUI's strings. Existing
violations are counted per file in ``KNOWN`` with the issue that tracks them;
matches that are not text for a user sit in ``NOT_USER_TEXT`` with the reason.
The count is exact: a new one fails, and so does fixing one without lowering
the number, so the list can only shrink.
"""

from __future__ import annotations

import argparse
import ast
import re
from collections import Counter
from pathlib import Path

from gaia.cli import build_parser

REPO = Path(__file__).resolve().parents[2]

#: Python the desktop app and TUI run: what it returns reaches the chat.
PYTHON_ROOTS = (
    "src/gaia/ui",
    "src/gaia/agents",
    "hub/agents/gaia/python/gaiapy",
)
#: Skill search and install share their errors with the CLI. The native
#: agent sends its descriptions, approval prompts and narration to both apps.
SKILL_TEXT = (
    "src/gaia/hub/catalog.py",
    "src/gaia/skills/hub.py",
    "src/gaia/skills/install.py",
    "src/gaia/skills/capture.py",
    "src/gaia/skills/tiers.py",
    "src/gaia/skills/drift.py",
    "src/gaia/skills/cli.py",
    "cpp/agents/gaiacpp/skill_packages.cpp",
    "cpp/src/approval_text.cpp",
    "cpp/src/skill_library.cpp",
)
#: A copy of docs/guides, which name commands for readers who have a terminal.
#: ``app_help`` hands it to the model with its command blocks removed and the
#: rule that an app user gets the way inside the app, never a command to type
#: (``tests/unit/test_app_help_tools.py``).
GUIDE_COPIES = frozenset({"src/gaia/agents/tools/app_help_sections.py"})
#: The Agent UI's own English text.
LOCALE = "src/gaia/apps/webui/src/i18n/locales/en.ts"
#: The TUI. It is a terminal, so a `gaia ...` command is something its user
#: can run; pip, dead commands and removed features are wrong there too.
TUI_ROOT = "tui"
TUI_RULES = ("pip", "dead command", "removed feature")


def _subcommands() -> list[str]:
    names: set[str] = set()
    for action in build_parser()._actions:
        if isinstance(action, argparse._SubParsersAction):
            names |= set(action.choices)
    return sorted(names)


RULES = {
    # `gaia <any registered subcommand>`, written as something to type.
    "terminal command": re.compile(
        r"(?:^|[`'\"(]|\b[Rr]un:?\s+|\b[Ww]ith:?\s+)gaia\s+(?:-p\b|(?:"
        + "|".join(re.escape(name) for name in _subcommands())
        + r")\b)"
    ),
    "pip": re.compile(r"\bpip3?\s+install\b|\bpython3?\s+-m\s+(?:pip|playwright)\b"),
    # Lemonade 10.7 removed it; see CLAUDE.md.
    "dead command": re.compile(r"lemonade-server\s+serve"),
    "removed feature": re.compile(
        r"gaia agent list|\b(?:agent|skill) (?:catalog(?:ue)?|hub)\b"
        r"|\bhub (?:skills?|manifest|catalog|link)\b|\bfrom the hub\b"
        r"|\bpublished on the hub\b|\bthe hub has no version\b"
        r"|\bgaia hub\b|\bgaia email\b|\bemail agent\b",
        re.IGNORECASE,
    ),
}

#: ``{file: {rule: (count, issue)}}`` for text that breaks a rule today.
KNOWN: dict[str, dict[str, tuple[int, str]]] = {}

#: Matches that cannot reach an app user, each with why. Counted like KNOWN.
#: Keep CLI advice counted too: an extra match must fail even in these files.
NOT_USER_TEXT: dict[str, dict[str, tuple[int, str]]] = {
    "hub/agents/gaia/python/gaiapy/entry.py": {
        "pip": (1, "_upgrade_hint excludes the HTTP sidecar and bundled apps"),
    },
    "src/gaia/agents/base/bootstrap.py": {
        "terminal command": (2, "interactive gaia memory bootstrap only"),
    },
    "src/gaia/agents/base/memory.py": {
        "terminal command": (
            5,
            "three _note_memory_write_failure logs, one CLI onboarding error, "
            "one forget_everything hint guarded by in_app",
        ),
    },
    "src/gaia/agents/base/readiness.py": {
        "terminal command": (
            2,
            "HTTP /init hints replaced by _missing_local_model_text and "
            "_app_readiness_hint before chat displays them",
        ),
    },
    "src/gaia/agents/base/skill_deltas.py": {
        "terminal command": (
            2,
            "DeltaRefused keeps CLI instructions out of its reason",
        ),
    },
    "src/gaia/agents/base/console.py": {
        "pip": (1, "printed by a pip install that lacks rich, never by an app"),
    },
    "src/gaia/agents/base/tool_grants.py": {
        "pip": (2, "names commands GAIA holds for approval"),
    },
    "src/gaia/agents/base/project_map.py": {
        "terminal command": (
            1,
            "stderr of a run nobody can answer, such as gaia -p; the apps ask",
        ),
    },
    "src/gaia/agents/tools/connect_card.py": {
        "terminal command": (
            1,
            "only for a caller outside both apps, already in a terminal",
        ),
    },
    "src/gaia/agents/tools/email_tools.py": {
        "terminal command": (
            7,
            "non-app branches only, covered by agents/tools/test_connect_card.py",
        ),
    },
    "src/gaia/agents/tools/package_installs.py": {
        "pip": (1, "tells the agent to use the project's own environment"),
    },
    "src/gaia/agents/tools/rag_tools.py": {
        "terminal command": (
            1,
            "_embedding_next_step returns the app setup hint first",
        ),
    },
    "src/gaia/agents/tools/skill_learning_tools.py": {
        "terminal command": (
            3,
            "deletion, activation and undo hints outside apps only",
        ),
    },
    "src/gaia/agents/tools/skill_library_tools.py": {
        "terminal command": (2, "import and promotion commands outside apps only"),
    },
    "src/gaia/ui/routers/chat.py": {
        "terminal command": (1, "returned only to the eval harness"),
    },
    "src/gaia/ui/security.py": {
        "terminal command": (1, "returned only to the eval harness"),
    },
    "src/gaia/ui/setup_runner.py": {
        "terminal command": (
            1,
            "run_command records the invoked command, not an instruction",
        ),
    },
}

_LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical", "log"}


def _python_strings(path: Path):
    """Every string a module can produce: no docstrings, no log lines."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    hidden: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            hidden.add(id(node.value))
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _LOG_METHODS
        ):
            hidden.update(id(part) for part in ast.walk(node))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in hidden
        ):
            yield node.lineno, node.value


# Consume comments, character literals and strings in one pass. This keeps
# URLs inside strings and backticks in comments or C++ characters separate.
_TOKEN = re.compile(
    r"//[^\n]*|/\*[\s\S]*?\*/|'(?:[^'\\\n]|\\.)'" r'|"((?:[^"\\\n]|\\.)*)"|`([^`]*)`'
)


def _quoted_strings(path: Path):
    """Ordinary quoted strings in Go and C++, plus Go raw strings."""
    text = path.read_text(encoding="utf-8", errors="replace")
    for match in _TOKEN.finditer(text):
        if match.lastindex:
            yield text.count("\n", 0, match.start()) + 1, match.group(match.lastindex)


def test_quoted_strings_ignore_comments_and_backtick_characters(tmp_path):
    source = tmp_path / "sample.cpp"
    source.write_text(
        "char tick = '`'; // the skill catalog\n"
        'auto url = "https://example.org"; /* "Agent Hub" */\n'
        'return "Install from the hub";\n',
        encoding="utf-8",
    )
    assert list(_quoted_strings(source)) == [
        (2, "https://example.org"),
        (3, "Install from the hub"),
    ]


def _sources():
    """``(relative path, rules that apply, strings)`` for every scanned file."""
    for root in PYTHON_ROOTS:
        folder = REPO / root
        assert folder.is_dir(), f"{root} is gone; update PYTHON_ROOTS"
        for path in sorted(folder.rglob("*.py")):
            if "tests" in path.parts:
                continue
            if path.relative_to(REPO).as_posix() in GUIDE_COPIES:
                continue
            yield path, tuple(RULES), _python_strings(path)
    for source in SKILL_TEXT:
        path = REPO / source
        read = _python_strings if path.suffix == ".py" else _quoted_strings
        yield path, ("removed feature",), read(path)
    locale = REPO / LOCALE
    assert locale.is_file(), f"{LOCALE} is gone; update LOCALE"
    lines = locale.read_text(encoding="utf-8").splitlines()
    yield locale, tuple(RULES), list(enumerate(lines, 1))
    tui = REPO / TUI_ROOT
    assert tui.is_dir(), f"{TUI_ROOT} is gone; update TUI_ROOT"
    for path in sorted(tui.rglob("*.go")):
        if path.name.endswith("_test.go") or "test" in path.relative_to(tui).parts:
            continue
        yield path, TUI_RULES, _quoted_strings(path)


def _violations() -> dict[tuple[str, str], list[str]]:
    found: dict[tuple[str, str], list[str]] = {}
    for path, rules, strings in _sources():
        relative = path.relative_to(REPO).as_posix()
        for line, text in strings:
            for rule in rules:
                match = RULES[rule].search(text)
                if match:
                    start = max(0, match.start() - 40)
                    excerpt = " ".join(text[start : match.end() + 40].split())
                    found.setdefault((relative, rule), []).append(
                        f"{relative}:{line}: {excerpt}"
                    )
    return found


VIOLATIONS = _violations()


def _allowed(path: str, rule: str) -> int:
    return (
        KNOWN.get(path, {}).get(rule, (0, ""))[0]
        + NOT_USER_TEXT.get(path, {}).get(rule, (0, ""))[0]
    )


def test_no_new_text_sends_the_user_to_a_terminal_or_a_removed_feature():
    new = []
    for (path, rule), lines in sorted(VIOLATIONS.items()):
        allowed = _allowed(path, rule)
        if len(lines) > allowed:
            new.append(
                f"[{rule}] {path}: {len(lines)} found, {allowed} known\n    "
                + "\n    ".join(lines)
            )
    assert not new, (
        "Text the desktop app or TUI can show breaks a rule. Say what the app "
        "does or where in Settings to go; do not name a command to type, and "
        "do not offer a feature that is gone.\n" + "\n".join(new)
    )


def test_a_fixed_violation_is_taken_off_the_list():
    stale = []
    for table in (KNOWN, NOT_USER_TEXT):
        for path, rules in sorted(table.items()):
            for rule, (_count, why) in sorted(rules.items()):
                found = len(VIOLATIONS.get((path, rule), []))
                if found < _allowed(path, rule):
                    stale.append(
                        f"{path} [{rule}]: {found} left, "
                        f"{_allowed(path, rule)} allowed ({why})"
                    )
    assert not stale, (
        "Fewer violations than KNOWN allows. Lower the count (or delete the "
        "entry at 0) so it cannot grow back:\n" + "\n".join(stale)
    )


def test_every_known_violation_names_its_issue():
    for table in (KNOWN, NOT_USER_TEXT):
        for path, rules in table.items():
            assert (REPO / path).is_file(), f"{path} is gone; delete its entry"
            for rule, (allowed, why) in rules.items():
                assert rule in RULES, f"{path}: unknown rule {rule!r}"
                assert allowed > 0, f"{path} [{rule}]: delete the entry instead of 0"
                assert why, f"{path} [{rule}]: say why"
    for path, rules in KNOWN.items():
        for rule, (_allowed_count, issue) in rules.items():
            assert re.fullmatch(r"amd/gaia#\d+", issue), f"{path} [{rule}]: {issue!r}"


def test_the_rules_catch_what_rc18_shipped():
    """The exact strings from the release test, so a rule cannot be loosened."""
    caught = Counter()
    for text in (
        "Connect an account first: Google: `gaia connectors connect google`",
        "No mailbox is connected. Run `gaia connectors connect google`.",
        "Install it with: pip install amd-gaia[browser] && "
        "python -m playwright install chromium",
        "Install one with: gaia agent install <id>",
        "Start it with: lemonade-server serve",
        "See `gaia agent list` for what is available to install.",
        "Browse the agent catalog to add one.",
        "Search the Agent Hub for new skills.",
        "Searching the skill hub",
        "Searching the skill catalog",
        "Install this Hub skill for future chats.",
        "Could not fetch the hub manifest for this skill.",
        "Install a signed copy from the hub instead.",
        "GAIA couldn't check the Hub catalog.",
        "GAIA can't capture skills from a Hub link.",
        "That skill is published on the Hub.",
        "The Hub has no version matching that request.",
        "The email agent is not installed.",
    ):
        hit = [rule for rule, pattern in RULES.items() if pattern.search(text)]
        assert hit, f"no rule catches: {text!r}"
        caught.update(hit)
    assert set(caught) == set(RULES)


def test_the_rules_leave_ordinary_text_alone():
    for text in (
        "The gaia daemon supervises the model server.",
        "GAIA agent sessions are kept for 30 days.",
        "Open Settings > Connectors and connect your Google account.",
        "It installs packages into the project's own environment.",
        "Send it as an email to the agent's owner.",
        "Search for skills or install a GitHub skill.",
        "search_skill_hub",
        "Set GAIA_HUB_URL or pass --hub-url to search a private server.",
    ):
        hit = [rule for rule, pattern in RULES.items() if pattern.search(text)]
        assert not hit, f"{hit} wrongly catches: {text!r}"
