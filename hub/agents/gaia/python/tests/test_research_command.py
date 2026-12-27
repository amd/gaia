# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``/research <topic>``: the agent loads the research skill and frames the turn."""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from gaia_reference import research, stdio
from gaia_reference.agent import GaiaAgent, GaiaAgentConfig

from gaia import harness_modes
from gaia.agents.base.agent import Agent
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME, LARGE_DEFAULT_MODEL_NAME


@pytest.mark.parametrize(
    "text,topic",
    [
        ("/research RISC-V history", "RISC-V history"),
        ("  /research   the EU AI Act  ", "the EU AI Act"),
        ("/RESEARCH jwst", "jwst"),
        ("/research\nmulti-line topic", "multi-line topic"),
        ("/research", ""),
        ("/research   ", ""),
        ("/research-report the EU AI Act", "the EU AI Act"),
        ("/research-report", ""),
    ],
)
def test_a_leading_research_command_names_its_topic(text, topic):
    assert research.split_research_command(text) == ("", topic)


@pytest.mark.parametrize(
    "text",
    [
        "research RISC-V",
        "/researcher notes",
        "/research-reports x",
        "please /research this",
        "/model x",
        "",
        None,
        {"query": "/research x"},
    ],
)
def test_anything_else_is_an_ordinary_turn(text):
    assert research.split_research_command(text) is None


def test_the_brief_carries_the_citation_rules_and_the_message_keeps_the_topic():
    for rule in ("research-report", "fetch_page", "Sources list", "cited inline"):
        assert rule in research.research_brief("RISC-V")
    assert research.research_brief("") == research.BARE_RESEARCH_BRIEF
    assert research.research_message("", "RISC-V") == "RISC-V"
    assert research.research_message("[note]", "RISC-V") == "[note]\n\nRISC-V"
    assert research.research_message("", "") == "/research"


@contextlib.contextmanager
def _agent(model_id=LARGE_DEFAULT_MODEL_NAME, **config):
    """A flagship whose model call is replaced by a recorder.

    The recorder sits at the base Agent, below the memory layer, so it sees the
    message exactly as the model would: the turn's context block, then the
    user's words.
    """
    saved = dict(_TOOL_REGISTRY)
    _TOOL_REGISTRY.clear()
    try:
        with pytest.MonkeyPatch.context() as mp:
            # Unroutable: building an agent must not load a model on a real server.
            mp.setenv("LEMONADE_BASE_URL", "http://127.0.0.1:9/api/v1")
            mp.setenv("GAIA_MEMORY_DISABLED", "1")
            mp.setenv("GAIA_DYNAMIC_TOOLS", "0")
            mp.delenv("GAIA_FAST", raising=False)
            mp.setenv(harness_modes.RAM_ENV, "64")
            mp.setattr(harness_modes, "AUTO_ROWS", harness_modes.shipped_auto_rows())
            mp.setattr(harness_modes, "MODELS", harness_modes.shipped_models())
            seen = []
            mp.setattr(
                Agent,
                "process_query",
                lambda self, user_input, *a, **k: seen.append(user_input) or {},
            )
            agent = GaiaAgent(
                config=GaiaAgentConfig(silent_mode=True, model_id=model_id, **config)
            )
            yield agent, seen
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


@pytest.mark.parametrize("model_id", [LARGE_DEFAULT_MODEL_NAME, DEFAULT_MODEL_NAME])
def test_research_loads_the_skill_and_briefs_the_model(model_id):
    with _agent(model_id) as (agent, seen):
        assert research.RESEARCH_SKILL not in agent.loaded_skills
        agent.process_query("/research the RISC-V ISA")
        (sent,) = seen
        assert research.RESEARCH_BRIEF in sent
        assert sent.endswith("the RISC-V ISA")
        assert research.RESEARCH_SKILL in agent.loaded_skills
        # Its instructions are in the session context the model gets this turn.
        assert "# Research Report" in agent.session_context


def test_the_skills_own_command_is_a_research_turn_too():
    # /research-report is also the generic /<skill-name> command; it must not
    # skip the brief and the citation check that /research gets.
    with _agent() as (agent, seen):
        agent.process_query("/research-report the RISC-V ISA")
        (sent,) = seen
        assert research.RESEARCH_BRIEF in sent
        assert sent.endswith("the RISC-V ISA")
        assert "/research-report" not in sent
        assert research.RESEARCH_SKILL in agent.loaded_skills


def test_memory_and_history_keep_the_topic_not_the_brief():
    with _agent() as (agent, _seen):
        agent.process_query("/research the RISC-V ISA")
        assert agent._original_user_input == "the RISC-V ISA"


def test_the_brief_is_for_that_turn_only():
    with _agent() as (agent, seen):
        agent.process_query("/research one")
        agent.process_query("and a plain follow-up")
        assert research.RESEARCH_BRIEF in seen[0]
        assert research.RESEARCH_BRIEF not in seen[1]
        assert agent._research_brief is None


def test_a_second_research_turn_reuses_the_loaded_skill():
    with _agent() as (agent, seen):
        agent.process_query("/research one")
        agent.process_query("/research two")
        assert list(agent.loaded_skills).count(research.RESEARCH_SKILL) == 1
        assert seen[-1].endswith("two") and research.RESEARCH_BRIEF in seen[-1]


def test_an_ordinary_turn_is_passed_through_untouched():
    with _agent() as (agent, seen):
        agent.process_query("what's the weather like")
        assert seen[0].endswith("what's the weather like")
        assert research.RESEARCH_BRIEF not in seen[0]
        assert research.RESEARCH_SKILL not in agent.loaded_skills


def test_a_bare_research_asks_for_a_topic():
    with _agent() as (agent, seen):
        agent.process_query("/research")
        assert research.BARE_RESEARCH_BRIEF in seen[0]


def test_an_agent_without_web_tools_refuses_research_by_name():
    with _agent(prompt_profile="chat") as (agent, seen):
        with pytest.raises(RuntimeError, match="search_web, fetch_page"):
            agent.process_query("/research anything")
        assert seen == []


def test_a_note_the_app_puts_first_does_not_hide_the_command():
    from gaia.ui.session_environment import with_folder_note

    sent = with_folder_note("/research the RISC-V ISA", ["C:/work/project"])
    notes, topic = research.split_research_command(sent)
    assert topic == "the RISC-V ISA"
    assert notes.startswith("[This chat is working in the folder C:/work/project.")


def test_a_folder_name_with_brackets_keeps_the_command():
    from gaia.ui.session_environment import with_folder_note

    sent = with_folder_note("/research jwst", ["C:/work/[draft] notes"])
    assert research.split_research_command(sent)[1] == "jwst"


def test_a_note_alone_is_not_a_command():
    assert research.split_research_command("[note]\nplain question") is None
    assert research.split_research_command("[note] /research inline") is None
    assert research.split_research_command("plain") is None


def test_research_in_a_chat_with_a_folder_still_researches():
    from gaia.ui.session_environment import with_folder_note

    with _agent() as (agent, seen):
        agent.process_query(with_folder_note("/research jwst", ["C:/w"]))
        assert seen[0].endswith("jwst")
        assert "[This chat is working in the folder C:/w." in seen[0]
        assert research.RESEARCH_SKILL in agent.loaded_skills


# ── Run-time citation check ──────────────────────────────────────────────

_WSGR = "https://www.wsgr.com/en/insights/federal-circuit-revives-crispr-cas9-patent-priority-dispute.html"
_NIH = "https://pmc.ncbi.nlm.nih.gov/articles/PMC9377665/"
_SEARCH = (
    "search_web",
    {"query": "crispr patent dispute"},
    {"status": "success", "results": [{"url": _WSGR}, {"url": _NIH}]},
)
_FETCH_NIH = (
    "fetch_page",
    {"url": _NIH},
    {"status": "success", "content": "Doudna and Charpentier shared the 2020 Nobel."},
)


def test_a_report_citing_only_fetched_pages_passes():
    report = f"They shared the 2020 Nobel [source]({_NIH}).\n\n## Sources\n- {_NIH}"
    assert research.citation_problems(report, [_SEARCH, _FETCH_NIH]) == []


def test_a_page_seen_only_in_search_results_is_never_opened():
    report = f"The court revived the dispute [source]({_WSGR})."
    (problem,) = research.citation_problems(report, [_SEARCH, _FETCH_NIH])
    # Shown as the report spells it, so the model can copy it exactly.
    assert "never opened" in problem and _WSGR in problem


def test_an_altered_link_is_caught():
    """Gemma rewrote ``crispr-cas9`` as ``crispr_cas9``: a link that goes nowhere."""
    altered = _WSGR.replace("crispr-cas9", "crispr_cas9")
    report = f"The court revived the dispute [source]({altered})."
    (problem,) = research.citation_problems(report, [_SEARCH, _FETCH_NIH])
    assert "may be wrong" in problem and altered in problem


def test_a_report_that_cites_nothing_it_read_is_flagged():
    (problem,) = research.citation_problems("They shared a Nobel.", [_FETCH_NIH])
    assert "cites none of the pages" in problem


def test_only_pages_read_this_turn_must_be_cited():
    memo = "Saved memo.docx."
    assert research.citation_problems(memo, [_FETCH_NIH], turn_calls=[]) == []
    (problem,) = research.citation_problems(memo, [_FETCH_NIH], turn_calls=[_FETCH_NIH])
    assert "cites none of the pages" in problem
    # A link from an earlier turn's reading still has to be one that was read.
    altered = f"See [source]({_NIH}x)."
    (problem,) = research.citation_problems(altered, [_FETCH_NIH], turn_calls=[])
    assert "may be wrong" in problem


_PDF = "https://arxiv.org/pdf/2401.00001"
_PDF_REFUSED = (
    "fetch_page",
    {"url": _PDF},
    {"status": "error", "error": "returns binary content"},
)
_DOWNLOAD = (
    "download_file",
    {"url": _PDF},
    "Downloaded: 2401.00001.pdf\n  Saved to: /tmp/papers/2401.00001.pdf\n  Size: 1.2 MB",
)


def test_a_downloaded_pdf_counts_once_it_is_read():
    report = f"A finding [paper]({_PDF})."
    read = ("read_file", {"file_path": "/tmp/papers/2401.00001.pdf"}, "page text")
    assert research.citation_problems(report, [_PDF_REFUSED, _DOWNLOAD, read]) == []


def test_a_downloaded_pdf_nobody_read_is_never_opened():
    report = f"A finding [paper]({_PDF})."
    (problem,) = research.citation_problems(report, [_PDF_REFUSED, _DOWNLOAD])
    assert "never opened" in problem and _PDF in problem


def test_reading_a_different_file_does_not_open_the_pdf():
    report = f"A finding [paper]({_PDF})."
    other = ("read_file", {"file_path": "/tmp/papers/notes.txt"}, "notes")
    (problem,) = research.citation_problems(report, [_DOWNLOAD, other])
    assert "never opened" in problem


def test_a_long_list_is_shortened():
    urls = [f"https://example{i}.org/page" for i in range(8)]
    report = " ".join(f"[s]({u})" for u in urls)
    (problem,) = research.citation_problems(report, [])
    assert "and 3 more" in problem


def test_the_flagship_records_its_web_calls(monkeypatch):
    with _agent() as (agent, _seen):
        monkeypatch.setattr(
            Agent, "_execute_tool_timed", lambda self, name, args: {"ok": name}
        )
        agent._execute_tool_timed("fetch_page", {"url": _NIH})
        agent._execute_tool_timed("read_file", {"file_path": "x"})
        assert list(agent._web_calls) == [
            ("fetch_page", {"url": _NIH}, {"ok": "fetch_page"})
        ]


def test_the_flagship_records_a_read_only_of_a_downloaded_file(monkeypatch):
    results = {"download_file": _DOWNLOAD[2], "read_file": "page text"}
    with _agent() as (agent, _seen):
        monkeypatch.setattr(
            Agent, "_execute_tool_timed", lambda self, name, args: results[name]
        )
        agent._execute_tool_timed(
            "read_file", {"file_path": "/tmp/papers/2401.00001.pdf"}
        )
        agent._execute_tool_timed("download_file", {"url": _PDF})
        agent._execute_tool_timed("read_file", {"file_path": "/tmp/papers/other.txt"})
        agent._execute_tool_timed(
            "read_file", {"file_path": "/tmp/papers/2401.00001.pdf"}
        )
        names = [
            (n, a.get("file_path") or a.get("url")) for n, a, _r in agent._web_calls
        ]
        assert names == [
            ("download_file", _PDF),
            ("read_file", "/tmp/papers/2401.00001.pdf"),
        ]


def test_a_link_the_user_gave_is_not_invented_but_still_needs_a_read():
    report = f"The court revived it [source]({_WSGR})."
    request = f"what happened in {_WSGR}"
    (problem,) = research.citation_problems(report, [], request)
    assert "never opened" in problem
    fetched = ("fetch_page", {"url": _WSGR}, {"status": "success", "content": "x"})
    assert research.citation_problems(report, [fetched], request) == []


def test_a_host_clear_forgets_the_pages_read():
    agent = SimpleNamespace(
        console=None, conversation_history=[{"role": "user", "content": "x"}]
    )
    agent._web_calls = [_SEARCH, _FETCH_NIH]
    stdio._clear_from_host(agent, stdio.PermissionState(), None)
    assert agent._web_calls == []
    assert agent.conversation_history == []


def test_only_a_research_turn_checks_citations():
    report = f"The court revived it [source]({_WSGR})."
    with _agent() as (agent, _seen):
        agent._web_calls = [_SEARCH]
        assert agent.answer_problems(report) == []
        agent._research_brief = research.BARE_RESEARCH_BRIEF
        assert agent.answer_problems(report) == []
        agent._research_brief = research.RESEARCH_BRIEF
        (problem,) = agent.answer_problems(report)
        assert "never opened" in problem
        repair = agent.answer_repair_prompt([problem])
        assert repair.startswith("[check:citations]") and "fetch_page" in repair
        assert "give your complete report again" in repair
        # A model answered the check ("You're right - there's a stray ]") until told not to.
        assert "without mentioning it" in repair


def test_a_named_skill_folder_nobody_captured_gets_a_repair():
    folder = "C:/Users/me/skills/receipt-format"
    with _agent() as (agent, _seen):
        if "capture_skill" not in agent._tools_registry:
            pytest.skip("this build registers no capture_skill")
        agent._original_user_input = f"add the skill at {folder} to your library"
        agent._turn_tool_executions = [{"tool": "list_skills"}]
        (problem,) = agent.answer_problems("That folder is protected.")
        assert problem == f"No skill was added from `{folder}`."
        assert "Call capture_skill with source set to that path" in (
            agent.answer_repair_prompt([problem])
        )
        assert agent.required_calls() == [("capture_skill", {"source": folder})]
        agent._turn_tool_executions.append({"tool": "capture_skill"})
        assert agent.required_calls() == []
        assert agent.answer_problems("Added.") == []


def test_a_question_about_an_attached_document_must_read_it():
    # Qwen3.5-2B answered RFC 7231 and Raspberry Pi questions from memory with
    # the document attached; Gemma queried it.
    doc = "C:/docs/rfc7231.txt"
    with _agent() as (agent, _seen):
        agent.indexed_files = {doc}
        agent._original_user_input = "What does section 4.3.1 say about GET?"
        agent._turn_tool_executions = []
        (problem,) = agent.answer_problems("GET retrieves a resource.")
        assert problem.startswith("The answer did not read the documents")
        assert "rfc7231.txt" in problem
        assert "query_specific_file" in agent.answer_repair_prompt([problem])
        assert agent.required_calls() == [
            (
                "query_specific_file",
                {"file_path": doc, "query": "What does section 4.3.1 say about GET?"},
            )
        ]
        agent._turn_tool_executions = [{"tool": "query_specific_file"}]
        assert agent.answer_problems("Section 4.3.1 says…") == []
        assert agent.required_calls() == []


@pytest.mark.parametrize(
    "request_text, docs",
    [
        ("What is the capital of France?", set()),  # nothing attached
        ("Thanks, that helps.", {"C:/docs/a.pdf"}),  # not a question
        ("Index this folder for me.", {"C:/docs/a.pdf"}),
        # Attached, but the question is about something else.
        ("What is the capital of France?", {"C:/docs/rfc7231.txt"}),
        ("How do I boil an egg?", {"C:/docs/q3_report.pdf"}),
    ],
)
def test_no_document_check_where_it_does_not_apply(request_text, docs):
    with _agent() as (agent, _seen):
        agent.indexed_files = docs
        agent._original_user_input = request_text
        agent._turn_tool_executions = []
        assert agent.answer_problems("Sure.") == []
        assert agent.required_calls() == []


def test_several_unread_documents_are_queried_together():
    with _agent() as (agent, _seen):
        agent.indexed_files = {"C:/docs/a.pdf", "C:/docs/b.pdf"}
        agent._original_user_input = "Which document mentions the deadline?"
        agent._turn_tool_executions = []
        assert agent.required_calls() == [
            ("query_documents", {"query": "Which document mentions the deadline?"})
        ]


@pytest.mark.parametrize(
    "request_text, answer, flagged",
    [
        ("Hi!", "Hi! How can I help?", False),
        (
            "Hi!",
            "Hello! I can help with:\n- files\n- documents\n- the web\n- memory",
            True,
        ),
        ("What can you do?", " ".join(["word"] * 80), True),
        (
            "What can you do?",
            "I read and write files, search the web and remember things.",
            False,
        ),
        # Not small talk: a real question may get a long answer.
        (
            "How do I set up a Python virtual environment on Windows?",
            " ".join(["w"] * 200),
            False,
        ),
    ],
)
def test_small_talk_gets_a_short_reply(request_text, answer, flagged):
    from gaia_reference.agent import _SMALL_TALK_TOO_LONG

    with _agent() as (agent, _seen):
        agent.indexed_files = set()
        agent._original_user_input = request_text
        agent._turn_tool_executions = []
        problems = agent.answer_problems(answer)
        assert (_SMALL_TALK_TOO_LONG in problems) is flagged
        # A style problem gets a repair but is never named to the user.
        assert _SMALL_TALK_TOO_LONG in agent.STYLE_ANSWER_PROBLEMS


def test_a_named_skill_that_was_not_loaded_is_loaded():
    with _agent() as (agent, _seen):
        installed = agent.skill_manager.discover()
        if (
            "research-report" not in installed
            or "load_skill" not in agent._tools_registry
        ):
            pytest.skip("this build installs no research-report skill")
        agent.indexed_files = set()
        agent._original_user_input = "Load the research-report skill."
        agent._turn_tool_executions = []
        problems = agent.answer_problems("Loaded the research-report skill.")
        assert (
            "The skill the user asked for was not loaded: `research-report`."
            in problems
        )
        assert "load_skill" in agent.answer_repair_prompt(problems)
        assert ("load_skill", {"name": "research-report"}) in agent.required_calls()
        agent._turn_tool_executions = [{"tool": "load_skill"}]
        assert not [p for p in agent.answer_problems("Done.") if "skill" in p]


@pytest.mark.parametrize(
    "request_text",
    [
        "Load the no-such-thing skill.",
        "What skills do you have?",
        "Write a skill file.",
    ],
)
def test_no_skill_check_for_a_skill_that_is_not_installed(request_text):
    with _agent() as (agent, _seen):
        agent.indexed_files = set()
        agent._original_user_input = request_text
        agent._turn_tool_executions = []
        assert not [p for p in agent.answer_problems("OK.") if "skill" in p]


@pytest.mark.parametrize(
    "request_text, answer, wrong",
    [
        # Verbatim from the 2B's core_arithmetic_direct failure.
        ("What is 17 times 23?", "17 × 23 = 411.", True),
        ("What is 17 times 23?", "It's 391.", False),
        ("What's 15% of 240?", "That comes to 120.", True),
        ("What's 15% of 240?", "36", False),
        ("How much is 1,200 / 3?", "Each gets $400.", False),
        ("what is 2.5 x 4?", "10", False),
        ("What is 1/3 as a decimal?", "0.333", False),
        ("What is 1/3 as a decimal?", "0.5", True),
        # More than one operation: only the first two operands would be checked.
        ("What is 2 + 3 + 4?", "9", False),
        ("What is 10 + 5 * 2?", "20", False),
        # Not a calculation request.
        ("Remind me in 3 - 5 days", "ok", False),
        ("call me at 555-1234", "ok", False),
        ("What happened on 9/11?", "Attacks on the US in 2001.", False),
        ("Is a 50/50 split fair?", "Yes.", False),
        ("What is 1920 x 1080 resolution called?", "Full HD.", False),
        ("Is there 24*7 support in the plan called Gold?", "Yes.", False),
        ("What is the 80 + 20 rule?", "Most effects have few causes.", False),
        ("Is 10% of 50 people enough?", "Probably not.", False),
        ("What is 24/7?", "All day, every day.", False),
        # Small words around the calculation still leave it the question.
        ("Quick check — what's 9 times 12?", "It's 98.", True),
        ("What is 17 times 23? Answer with just the number.", "411", True),
    ],
)
def test_simple_arithmetic_is_checked(request_text, answer, wrong):
    from gaia_reference.agent import _wrong_arithmetic

    assert bool(_wrong_arithmetic(request_text, answer)) is wrong


def test_a_web_address_nothing_fetched_is_fetched_as_given():
    url = "http://127.0.0.1:8765/web/ferry.html"
    with _agent() as (agent, _seen):
        if "fetch_page" not in agent._tools_registry:
            pytest.skip("this build registers no fetch_page")
        agent.indexed_files = set()
        agent._original_user_input = f"What time is the last ferry? See {url}."
        agent._turn_tool_executions = []
        problems = agent.answer_problems("The last ferry leaves at 11pm.")
        assert (
            f"The answer did not fetch the web address the user gave: {url}" in problems
        )
        assert "fetch_page" in agent.answer_repair_prompt(problems)
        assert ("fetch_page", {"url": url}) in agent.required_calls()
        agent._turn_tool_executions = [{"tool": "fetch_page"}]
        assert not [p for p in agent.answer_problems("At 9pm.") if "web address" in p]


def _forced(agent, request_text, executions=()):
    agent.indexed_files = set()
    agent._original_user_input = request_text
    agent._turn_tool_executions = list(executions)
    named = [
        p
        for p in agent.answer_problems("Sure.")
        if "web address" in p or "skill the user asked for" in p
    ]
    calls = agent.required_calls()
    # The repair prompt and the forced call must agree on what was skipped.
    assert len(named) == len(calls)
    return calls


@pytest.mark.parametrize(
    "request_text",
    [
        "Don't open https://bad.example/x, just tell me if the address looks like "
        "phishing",
        "Don\u2019t open https://bad.example/x. What do you make of it?",
        "What is https://bad.example/x? Answer without opening it.",
        "Is https://bad.example/x safe to open?",
        "In the URL https://bad.example:81/x, what's the port?",
        "Remember that our wiki lives at https://wiki.example/home",
        "Bookmark https://wiki.example/home",
        "Remind me to read https://wiki.example/home tomorrow",
        "How do I clone https://git.example/a/b?",
        "Write a script to fetch https://api.example/v1",
        "I don't want you to open https://bad.example/x, what does it look like?",
        "I can't open https://bad.example/x, and don't you open it. What is it?",
        "Where should I put the link https://wiki.example/home?",
        "What is this error from https://api.example/v1?",
        "Summarize this email:\n\nHi, please see https://bad.example/login and "
        "tell me what you think.\n\nThanks",
    ],
)
def test_a_web_address_the_user_did_not_ask_to_read_is_left_alone(request_text):
    with _agent() as (agent, _seen):
        assert _forced(agent, request_text) == []


@pytest.mark.parametrize(
    "request_text",
    [
        "What does https://shop.example/a say about refunds?",
        "What does this page say?\n\nhttps://shop.example/a",
        "can you summarize https://shop.example/a for me?",
        "What does the tent weigh and cost? It's on https://shop.example/a",
        "check out https://shop.example/a — how much does the tent weigh?",
        "Give me a digest of https://shop.example/a",
        "never mind — what are the hours at https://shop.example/a?",
        "What does this link say? https://shop.example/a",
        "What's on https://shop.example/a? I can't open it.",
        "What does https://shop.example/a say? It won't load for me.",
        "I don't understand this page, what does it cover? https://shop.example/a",
        "What does https://shop.example/a say about the error codes?",
        "Which tent should I buy from https://shop.example/a?",
        "Fetch https://shop.example/a, save the price to a file, and remember "
        "that I'm shortlisting it.",
    ],
)
def test_a_question_about_a_page_still_reads_it(request_text):
    with _agent() as (agent, _seen):
        if "fetch_page" not in agent._tools_registry:
            pytest.skip("this build registers no fetch_page")
        assert _forced(agent, request_text) == [
            ("fetch_page", {"url": "https://shop.example/a"})
        ]


@pytest.mark.parametrize(
    "tool, args",
    [
        ("run_shell_command", {"command": "git clone https://git.example/a/b"}),
        ("browser_open", {"url": "https://git.example/a/b/"}),
        ("transcribe_media", {"source": "http://www.git.example/a/b"}),
    ],
)
def test_an_address_another_tool_already_used_is_not_fetched_again(tool, args):
    with _agent() as (agent, _seen):
        ran = [{"tool": tool, "args": args}]
        assert _forced(agent, "What is in https://git.example/a/b?", ran) == []


@pytest.mark.parametrize(
    "request_text",
    [
        "Don't use the research-report skill, just tell me what a haiku is",
        "Don\u2019t load the research-report skill.",
        "What is a haiku? Answer without using tools; never run the "
        "research-report skill.",
        "How do I use the research-report skill?",
    ],
)
def test_a_skill_the_user_did_not_ask_for_is_not_loaded(request_text):
    with _agent() as (agent, _seen):
        if "research-report" not in agent.skill_manager.discover():
            pytest.skip("this build installs no research-report skill")
        assert _forced(agent, request_text) == []


def test_a_question_that_names_a_document_must_read_it():
    with _agent() as (agent, _seen):
        agent.indexed_files = {"C:/docs/pi4_datasheet.pdf"}
        agent._original_user_input = "What GPIO voltage does the Pi4 use?"
        agent._turn_tool_executions = []
        (problem,) = agent.answer_problems("3.3 V.")
        assert problem.startswith("The answer did not read the documents")


def test_hints_keep_an_earlier_next_step_and_skip_text_results():
    from gaia_reference.chat_agent import _with_next_step

    assert _with_next_step("not a git repository", "Run it again.") == (
        "not a git repository"
    )
    assert _with_next_step({"next_step": "Check the path."}, "Run it again.") == {
        "next_step": "Check the path. Run it again."
    }
    assert _with_next_step({"ok": True}, "Run it again.") == {
        "ok": True,
        "next_step": "Run it again.",
    }


@pytest.mark.parametrize(
    "request_text",
    [
        "What does the policy say about refunds?",
        "According to it, when is the deadline?",
        "Summarize the attached file.",
    ],
)
def test_a_question_that_points_at_the_document_must_read_it(request_text):
    with _agent() as (agent, _seen):
        agent.indexed_files = {"C:/docs/q3_report.pdf"}
        agent._original_user_input = request_text
        agent._turn_tool_executions = []
        assert [
            p
            for p in agent.answer_problems("Sure.")
            if p.startswith("The answer did not read the documents")
        ]


@pytest.mark.parametrize(
    "request_text, flagged",
    [
        # From negation_handling: the handbook is the only source, and unnamed.
        ("Are contractors eligible for health benefits?", True),
        ("What about dental and vision for contractors?", True),
        ("What is the capital of France?", False),
        ("How do I boil an egg?", False),
    ],
)
def test_a_question_about_what_a_document_holds_must_read_it(request_text, flagged):
    rag = MagicMock()
    rag.document_words.return_value = frozenset(
        {"contractors", "eligible", "health", "dental", "vision", "benefits"}
    )
    with _agent() as (agent, _seen):
        agent._rag = rag
        agent.indexed_files = {"C:/docs/employee_handbook.md"}
        agent._original_user_input = request_text
        agent._turn_tool_executions = []
        problems = [
            p
            for p in agent.answer_problems("Sure.")
            if p.startswith("The answer did not read the documents")
        ]
        assert bool(problems) is flagged
