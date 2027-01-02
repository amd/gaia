# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Cookie boxes: agent guidance declines optional cookies, in both harnesses.

Regression coverage for #11951. The guidance is prompt text, not an automatic
clicker, so there is no live page to drive here. These checks pin the words
each surface sends to the model: decline by meaning, never Accept all, ask
the user when accepting is the only way in, and leave manual browsing alone.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _norm(text: str) -> str:
    return " ".join(text.split()).lower()


def _python_tool_head(rel_path: str, name: str) -> str:
    """The schema description of a Python browser tool: its docstring head."""
    tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            doc = ast.get_docstring(node) or ""
            return _norm(doc.split("\nArgs:")[0])
    raise AssertionError(f"{name} not found in {rel_path}")


def _cpp_source(rel_path: str) -> str:
    text = (ROOT / rel_path).read_text(encoding="utf-8")
    # Adjacent string literals join into one description.
    return _norm(re.sub(r'"\s*\n\s*"', "", text))


def _segment(text: str, start: str, end: str) -> str:
    begin = text.index(start)
    return text[begin : text.index(end, begin)]


def _assert_declines_optional_cookies(text: str, *, ask_user: bool = True) -> None:
    for pattern in (
        r"cookie( consent)? box",
        r"declines? optional cookies",
        r"\breject\b",
        r"\bdecline\b",
        r"necessary only",
        r"(by meaning|same meaning)",
        r"page'?s language|page language",
        r"never (click )?accept all",
        r"browsing by hand",
        r"before (any )?(other|other work)",
    ):
        assert re.search(pattern, text), pattern
    # The one exception is explicit user agreement for the site.
    assert re.search(r"unless .*user.*agreed", text), "user-agreed exception"
    # If accepting optional cookies is the only way in, the user is asked.
    assert "only" in text
    if ask_user:
        assert "ask the user" in text
    else:
        assert "user must decide" in text
    # Every "Accept all" mention is the one being refused, never an instruction.
    for match in re.finditer(r"accept all", text):
        window = text[max(0, match.start() - 30) : match.start()]
        assert "never" in window, window


def test_python_browser_tools_decline_optional_cookies():
    tools = "src/gaia/agents/tools/browser_use_tools.py"
    for name in ("browser_open", "browser_snapshot"):
        _assert_declines_optional_cookies(_python_tool_head(tools, name))


def test_browser_pane_skill_declines_optional_cookies():
    skill = _norm(
        (ROOT / "hub" / "skills" / "browser-pane" / "SKILL.md").read_text(
            encoding="utf-8"
        )
    )
    _assert_declines_optional_cookies(skill)


def test_native_pane_snapshot_tool_declines_optional_cookies():
    text = _segment(
        _cpp_source("cpp/src/browser_pane.cpp"),
        'info.name = "browser_snapshot"',
        "info.parameters = {",
    )
    _assert_declines_optional_cookies(text)


def test_native_standalone_snapshot_tool_declines_optional_cookies():
    text = _cpp_source("cpp/agents/gaiacpp/standalone_browser.h")
    start = text.index('add("browser_snapshot",')
    _assert_declines_optional_cookies(text[start : text.index("{site}", start)])


def test_native_browse_worker_declines_optional_cookies():
    text = _cpp_source("cpp/agents/gaiacpp/gaia_agent.cpp")
    worker = _segment(
        text, "kbrowserbrowsesystemprompt", "gaiaagent::browserbrowsetool()"
    )
    # The worker cannot ask the user itself: assert its actual wording,
    # which stops only when the box blocks the page and otherwise
    # leaves a harmless box alone and carries on.
    _assert_declines_optional_cookies(worker, ask_user=False)
    assert "stop with done" in worker
    assert "blocks the page" in worker
    assert "leave it and carry on" in worker
    assert "still read and use the page" in worker
    assert "behind the box's settings, open them" in worker


def test_native_main_prompt_asks_when_browse_only_offers_accepting():
    text = _cpp_source("cpp/agents/gaiacpp/gaia_agent.cpp")
    assert (
        "if browser_browse stops because a cookie box that only offers accepting optional cookies blocks the page, ask the user"
        in text
    )
    assert "never accept all" in text
    assert "unless the user agreed to accept cookies for this site" in text
    assert "say so in the browser_browse goal" in text


def test_native_compact_prompt_declines_optional_cookies():
    text = _cpp_source("cpp/agents/gaiacpp/gaia_agent.cpp")
    rule = _segment(text, "krestrictedbrowserrule", "} // namespace")
    assert "decline optional cookies" in rule
    assert "never accept all unless the user agreed" in rule
    assert "only way in, ask the user" in rule


def test_native_browser_open_tools_decline_optional_cookies():
    pane = _cpp_source("cpp/src/browser_pane.cpp")
    _assert_declines_optional_cookies(
        _segment(pane, 'info.name = "browser_open"', "info.parameters = {")
    )
    standalone = _cpp_source("cpp/agents/gaiacpp/standalone_browser.h")
    _assert_declines_optional_cookies(
        _segment(standalone, 'add("browser_open",', 'add("browser_snapshot",')
    )
