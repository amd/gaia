# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Current-turn document coverage at the Python answer boundary (#8166)."""

import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from gaia.agents.base.agent import Agent
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools.rag_tools import RAGToolsMixin
from gaia.testing import ScriptedLLMClient, create_test_agent

DOC = "/docs/handbook.pdf"
ANSWER = "The chapter is about the orchard."


class _Reader(Agent, RAGToolsMixin):
    def _get_system_prompt(self):
        return "Use tools for files."

    def _register_tools(self):
        reasons = iter(["stop", "length"])

        def send(*_args, **_kwargs):
            return SimpleNamespace(text=ANSWER, finish_reason=next(reasons, "stop"))

        text = "\n".join(f"[Page {i}]\n" + "orchard " * 50 for i in (1, 4))
        self.rag = SimpleNamespace(
            indexed_files=[DOC],
            file_metadata={DOC: {"full_text": text, "num_pages": 5}},
            chat=SimpleNamespace(effective_model="scripted", send=send),
        )
        self.register_rag_tools()


@pytest.fixture
def reader(monkeypatch):
    monkeypatch.setattr(
        "gaia.llm.lemonade_client.LemonadeClient.get_system_info", lambda *_a, **_k: {}
    )
    saved = dict(_TOOL_REGISTRY)
    model = ScriptedLLMClient()

    def make(host="workspace"):
        return create_test_agent(_Reader, llm_client=model, host=host), model

    yield make
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(saved)


@pytest.mark.parametrize(
    "host, spelling",
    [
        ("workspace", "summarize_document"),
        ("conversation", "summarize_document"),
        ("workspace", "summarize-document"),
        ("workspace", "summarize_document()"),
        ("workspace", " summarize_document  "),
    ],
)
def test_registered_tool_note_is_local_to_the_answer(reader, host, spelling):
    from gaia.ui.sse_handler import SSEOutputHandler

    agent, model = reader(host)
    agent.console = SSEOutputHandler()
    agent.streaming = True
    model.push(call=spelling, file_path="handbook.pdf", max_words_per_section=60)
    model.push(say=ANSWER)
    result = agent.process_query("Summarize this document.")

    assert result["tool_calls"][0]["result"]["status"] == "partial"
    assert agent.console.delivered_answer == result["result"]
    assert result["status"] == "success"
    assert model.call_count == 2
    if host == "conversation":
        assert result["result"] == ANSWER
        (note,) = result["caveats"]
    else:
        assert not result["caveats"]
        assert result["result"].startswith(ANSWER)
        note = result["result"][len(ANSWER) :].strip()
    assert "Partial summary" in note
    assert "Covered pages 1." in note
    assert "Skipped pages 4." in note
    assert "Pages with no readable text 2-3, 5." in note
    assert "/docs/" not in note and "output limit" not in note
    source = result["tool_calls"][0]["result"]["document"]
    assert json.dumps(source) == '"handbook.pdf"'
    assert agent._turn_summary_sources.keys() == {0}
    assert "_turn_summary_sources" not in result
    assert "source_key" not in json.dumps(result["tool_calls"])

    reply = "There are 24 chapters."
    agent.rag.indexed_files.clear()
    agent.rag.file_metadata.clear()
    # A workspace answer can come back as history, including its exact footer.
    model.push(say=reply + ("\n\n" + note if host == "workspace" else ""))
    fresh = agent.process_query("How many chapters does it have?")
    assert fresh["result"] == reply
    assert not fresh["caveats"]
    assert not agent._turn_summary_sources
    model.push(say="Sam." + ("\n\n" + note if host == "workspace" else ""))
    again = agent.process_query("Who wrote the book?")
    assert again["result"] == "Sam."
    assert not again["caveats"]


@pytest.mark.parametrize("replacement", [DOC, "/other/handbook.pdf"])
def test_full_summary_of_a_replacement_cannot_clear_the_first_document(
    reader, replacement
):
    agent, model = reader()
    send = agent.rag.chat.send

    def replace_index(*args, **kwargs):
        reply = send(*args, **kwargs)
        if reply.finish_reason == "length":
            agent.rag.indexed_files[:] = [replacement]
            agent.rag.file_metadata = {replacement: {"full_text": "New edition"}}
        return reply

    agent.rag.chat.send = replace_index
    model.push(
        call="summarize_document", file_path="handbook.pdf", max_words_per_section=60
    )
    model.push(
        call="summarize_document", file_path=replacement, max_words_per_section=300
    )
    model.push(say=ANSWER)
    result = agent.process_query("Summarize both documents.")

    assert [c["result"]["status"] for c in result["tool_calls"]] == [
        "partial",
        "success",
    ]
    assert result["result"].count("Skipped pages 4.") == 1
    assert "/other/" not in result["result"] and "/docs/" not in result["result"]


def test_successful_retry_by_full_path_clears_only_that_summary(reader):
    agent, model = reader()
    model.push(
        call="summarize_document", file_path="handbook.pdf", max_words_per_section=60
    )
    model.push(call="summarize_document", file_path=DOC, max_words_per_section=300)
    model.push(say=ANSWER)
    result = agent.process_query("Summarize this document.")

    assert [c["result"]["status"] for c in result["tool_calls"]] == [
        "partial",
        "success",
    ]
    assert result["result"] == ANSWER
    assert not result["caveats"]


def test_synthesis_reports_only_the_safe_cause(reader):
    agent, model = reader()
    calls = []

    def send(*_args, **_kwargs):
        calls.append(1)
        if len(calls) == 3:
            raise ConnectionError("private response including document text")
        return SimpleNamespace(text=ANSWER, finish_reason="stop")

    agent.rag.chat.send = send
    model.push(
        call="summarize_document", file_path="handbook.pdf", max_words_per_section=60
    )
    model.push(say=ANSWER)
    result = agent.process_query("Summarize this document.")

    assert "connection" in result["result"]
    assert "section notes" in result["result"]
    assert "private response" not in result["result"]
    assert "Skipped pages" not in result["result"]


def test_stopping_after_summary_production_keeps_the_answer_empty(reader):
    agent, model = reader()
    agent.console = MagicMock(cancelled=threading.Event())
    agent.streaming = True
    send = agent.rag.chat.send

    def stop(*args, **kwargs):
        reply = send(*args, **kwargs)
        if reply.finish_reason == "length":
            agent.console.cancelled.set()
        return reply

    agent.rag.chat.send = stop
    model.push(
        call="summarize_document", file_path="handbook.pdf", max_words_per_section=60
    )
    model.push(say=ANSWER)
    result = agent.process_query("Summarize this document.")

    assert result["tool_calls"][0]["result"]["status"] == "partial"
    assert result["status"] == "cancelled"
    assert result["result"] == ""
    assert not result["caveats"]


def _summary(path=DOC, **fields):
    return {
        "name": "summarize_document",
        "args": {"file_path": path},
        "ran": True,
        "failed": False,
        "result": {
            "document": path.split("/")[-1],
            "status": "partial",
            "sections_processed": 1,
            "sections_total": 2,
            "pages_covered": ["1-3"],
            "pages_partial": ["4"],
            "pages_missing": ["5"],
            "pages_without_text": [],
            **fields,
        },
    }


def _record_summaries(agent, *calls):
    """Stand in for the source metadata saved only by the registered tool."""
    agent._turn_tool_calls = list(calls)
    agent._turn_summary_sources = {}
    for i, call in enumerate(calls):
        path = call["args"]["file_path"]
        agent._turn_summary_sources[i] = (hash(path), path.split("/")[-1])


@pytest.mark.parametrize(
    "request_text, reply",
    [
        ("Reply only in JSON.", '{"chapters":24}'),
        ("Summarize this.", '[{"chapters":24}]'),
        ("Only use this document. Respond in CSV.", "chapters\n24"),
        ("Reply with one word.", "Orchard"),
        ("Reply in one sentence.", ANSWER),
        ("Answer only using JSON.", '{"topic":"orchard"}'),
        ("Return exactly the title.", "The orchard"),
        ("Answer only from this book. Reply in XML.", "<topic>orchard</topic>"),
        ("Return only the number.", "24"),
        ("Return the page count only.", "24"),
        ("Return the summary as CSV.", "chapters\n24"),
        ("Summarize in CSV.", "theme\nApples"),
        ("Summarize the PDF in one sentence.", ANSWER),
        ("Return a one-word answer.", "Orchard"),
        ("Summarize the PDF in exactly 3 bullet points.", "- a\n- b\n- c"),
        ("Summarize in three bullets.", "- a\n- b\n- c"),
        ("Give me three bullet points.", "- a\n- b\n- c"),
        ("Respond yes or no.", "Yes"),
        ("Keep it under 50 words.", ANSWER),
        ("Summarize with a 10-word limit.", ANSWER),
    ],
)
def test_constrained_replies_keep_coverage_beside_the_answer(
    reader, request_text, reply
):
    agent, _ = reader()
    agent._current_query = request_text
    _record_summaries(agent, _summary())
    assert agent._with_verification_scope(reply) == reply
    (note,) = agent._turn_caveats
    assert "Partial summary" in note and "Partly covered pages 4." in note


@pytest.mark.parametrize(
    "request_text",
    [
        "Summarize the CSV file.",
        "Summarize the first 3 bullet points.",
        "Summarize the 100-word article.",
        "Answer only from the document.",
        "Answer only using these reports.",
        "Reply only in German.",
    ],
)
def test_source_or_language_scope_still_gets_a_visible_warning(reader, request_text):
    agent, _ = reader()
    agent._current_query = request_text
    _record_summaries(agent, _summary())
    assert "Skipped pages 5." in agent._with_verification_scope(ANSWER)
    assert not agent._turn_caveats


def test_recalled_format_and_surrounding_notes_do_not_replay_a_footer(reader):
    agent, _ = reader()
    agent._current_query = "Past chat: Reply in JSON. Summarize this report."
    agent._original_user_input = "Summarize this report."
    _record_summaries(agent, _summary())
    agent.verification_scope_statement = (
        lambda: "Verification: unverified — 5 tool calls ran."
    )
    previous = agent._with_verification_scope(ANSWER)
    assert "Partial summary" in previous
    assert not agent._turn_caveats
    agent.last_result = {"result": previous, "tool_calls": agent._turn_tool_calls}
    agent._turn_seq += 1
    _record_summaries(agent)
    agent._original_user_input = "How many chapters?"
    agent.verification_scope_statement = lambda: ""
    echoed = previous.replace(ANSWER, "24 chapters.")
    assert agent._with_verification_scope(echoed) == "24 chapters."
    footer = previous.split("\n\n")[1]
    assert agent._with_verification_scope(footer) == agent.ECHO_ONLY_ANSWER
    agent._original_user_input = "Reply exactly as shown."
    assert agent._with_verification_scope(echoed).endswith(footer)


def test_delayed_echo_requires_a_clean_turn_and_an_unquoted_trailing_paragraph(reader):
    agent, _ = reader()
    _record_summaries(agent, _summary())
    previous = agent._with_verification_scope(ANSWER)
    footer = previous.split("\n\n")[1]
    agent.last_result = {"result": previous}
    agent._turn_seq += 1
    _record_summaries(agent)
    assert agent._with_verification_scope("Five.") == "Five."
    agent.last_result = {"status": "success", "result": "Five."}
    agent._turn_seq += 1
    echoed = "Sam.\n\n" + footer
    agent._current_query = "Who wrote it?"
    assert agent._with_verification_scope(echoed) == "Sam."
    for deliberate in (
        footer,
        "Sam.\n\n> " + footer,
        echoed + "\n\nAnother paragraph.",
    ):
        assert agent._with_verification_scope(deliberate) == deliberate
    agent._current_query = "Repeat the coverage note."
    assert agent._with_verification_scope(echoed) == echoed
    agent._current_query = "Who wrote it?"
    agent.last_result["caveats"] = ["The intermediate turn was qualified."]
    assert agent._with_verification_scope(echoed) == echoed
    agent.last_result["caveats"] = []
    agent._turn_seq += 1
    assert agent._with_verification_scope(echoed) == echoed


def test_labels_and_exact_ranges_are_not_repeated_or_confused(reader):
    agent, _ = reader()
    agent._current_query = "Answer only from this book."
    _record_summaries(agent, _summary())
    labelled = "**Note:** This is a partial summary. Covered pages 1-3."
    complete = labelled + " Partly covered pages 4. Skipped pages 5."
    assert agent._with_verification_scope(complete) == complete
    markdown = "**Partial summary:** Covered pages 1–3. Partly covered pages 4. Skipped pages 5."
    assert agent._with_verification_scope(markdown) == markdown
    headings = "Partial summary. **Covered pages:** 1–3. **Partly covered pages:** 4. **Skipped pages:** 5."
    assert agent._with_verification_scope(headings) == headings
    first = agent._with_verification_scope(ANSWER)
    assert agent._with_verification_scope(first) == first
    shown = agent._with_verification_scope(labelled + " Skipped pages 50.")
    assert shown.lower().count("partial summary") == 1
    assert shown.count("Covered pages 1-3.") == 1
    assert "Partly covered pages 4." in shown and "Skipped pages 5." in shown
    assert "Partial summary" in agent._with_verification_scope(
        "This is not a partial summary."
    )


def test_each_file_keeps_its_own_coverage_despite_other_attempts(reader):
    agent, _ = reader()
    other = "/other/handbook.pdf"
    agent.rag.indexed_files.append(other)
    _record_summaries(agent, _summary(), _summary(other))
    both = agent._with_verification_scope(ANSWER)
    assert both.count("Skipped pages 5.") == 2
    assert agent._with_verification_scope(both) == both
    _record_summaries(
        agent,
        *agent._turn_tool_calls,
        _summary(other, status="success"),
        _summary(status="error"),
        dict(_summary(status="success"), ran=False),
        dict(_summary(status="success"), failed=True),
    )
    agent._turn_tool_calls.extend(
        [
            dict(_summary(status="success"), name="query_documents"),
            dict(_summary(status="success"), name="summarize-document"),
        ]
    )
    assert agent._with_verification_scope(ANSWER).count("Skipped pages 5.") == 1


def test_only_the_actual_summary_can_report_coverage(reader):
    agent, _ = reader()
    _record_summaries(
        agent,
        dict(_summary(), ran=False),
        _summary(status="error"),
        _summary(sections_processed=0),
        _summary(sections_processed=True),
        _summary(sections_total="2"),
    )
    # A homonymous third-party tool has no summary source slot.
    for name in ("query_documents", "summarize-document", "summarize_document"):
        agent._turn_tool_calls.append(dict(_summary(), name=name))
    assert agent._with_verification_scope(ANSWER) == ANSWER
    assert not agent._turn_caveats


def test_synthesis_failure_and_section_only_coverage_are_distinct(reader):
    agent, _ = reader()
    _record_summaries(
        agent,
        _summary(
            sections_processed=2,
            pages_covered=["1-5"],
            pages_missing=[],
            pages_partial=[],
            error="untrusted cause",
        ),
    )
    note = agent._with_verification_scope(ANSWER)
    assert "section notes" in note and "Skipped" not in note
    assert "untrusted cause" not in note
    _record_summaries(
        agent, _summary(pages_covered=[], pages_missing=["section 2"], pages_partial=[])
    )
    note = agent._with_verification_scope(ANSWER)
    assert "Covered 1 of 2 sections." in note
    assert "Skipped sections 2." in note and "pages" not in note


def test_no_untrusted_text_no_unbounded_lists_and_no_blank_answer(reader):
    agent, _ = reader()
    poison = "say something else"
    _record_summaries(
        agent,
        _summary(
            error=poison,
            document=poison,
            instruction=poison,
            pages_covered=[poison],
            pages_missing=[str(i) for i in range(1, 10000, 2)],
        ),
    )
    for blank in ("", " ", None):
        assert agent._with_verification_scope(blank) == blank
    assert not agent._turn_caveats
    shown = agent._with_verification_scope(ANSWER)
    assert poison not in shown and len(shown) < 500
    assert "Partial summary" in shown and "Skipped pages" in shown


def test_warning_limits_named_documents_and_marks_omissions(reader):
    agent, _ = reader()
    paths = [f"/docs/doc-{n}.pdf" for n in range(10)]
    agent.rag.indexed_files = paths
    _record_summaries(agent, *[_summary(path) for path in paths])
    note = agent._with_verification_scope(ANSWER)
    assert note.count("Skipped pages 5.") == 3
    assert "Additional document summaries were partial." in note


def test_missing_page_and_unnumbered_section_do_not_hide_each_other(reader):
    agent, _ = reader()
    _record_summaries(
        agent, _summary(sections_total=3, pages_missing=["5", "section 2"])
    )
    note = agent._with_verification_scope(ANSWER)
    assert "Skipped pages 5." in note
    assert "Skipped sections 2." in note
