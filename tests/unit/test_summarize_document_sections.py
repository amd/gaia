# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""summarize_document sends every section on its own, and stops when abandoned.

The RAG chat SDK keeps conversation history, so summarizing section N used to
carry sections 1..N-1 along with it: on a 1,666-page PDF the third request was
79,102 tokens against a 65,536-token context, and every later section failed.

Each reply also gets a summary-sized output budget and never comes back cut
short: under the RAG client's 1,024-token default a thinking model reasoned
through most of it, and a 46-minute meeting's summary stopped mid-sentence,
before any owner or date.
"""

import threading
from types import SimpleNamespace

import pytest

from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools.rag_tools import (
    SUMMARY_MAX_SECTIONS,
    SUMMARY_MAX_TOKENS,
    SUMMARY_TIME_BUDGET_S,
    RAGToolsMixin,
)
from gaia.llm.lemonade_client import LARGE_DEFAULT_MODEL_NAME
from gaia.tool_cancellation import set_tool_cancel_event

DOC = "/docs/handbook.pdf"


class _Chat:
    effective_model = "Gemma-4-E4B-it-GGUF"

    def __init__(self, on_send=None, finish_reasons=()):
        self.calls = []
        self.prompts = []
        self._on_send = on_send
        self._finish_reasons = list(finish_reasons)

    def send(self, prompt, **kwargs):
        self.prompts.append(prompt)
        self.calls.append(kwargs)
        if self._on_send:
            self._on_send()
        reason = self._finish_reasons.pop(0) if self._finish_reasons else "stop"
        return SimpleNamespace(text="summary", finish_reason=reason)


class _Host(RAGToolsMixin):
    def __init__(self, chat, pages):
        text = "\n".join(f"[Page {i}]\n" + "word " * 50 for i in range(1, pages + 1))
        self.rag = SimpleNamespace(
            indexed_files=[DOC],
            file_metadata={DOC: {"full_text": text, "num_pages": pages}},
            chat=chat,
        )


@pytest.fixture
def summarize():
    saved = dict(_TOOL_REGISTRY)

    def build(chat, pages, *, damaged=(), partly_read=(), cached=True):
        host = _Host(chat, pages)
        if partly_read:
            host.rag.file_metadata[DOC]["partly_read_pages"] = list(partly_read)
        if damaged:
            metadata = host.rag.file_metadata[DOC]
            metadata["damaged_pages"] = list(damaged)
            for page in damaged:
                marker = f"[Page {page}]\n"
                metadata["full_text"] = metadata["full_text"].replace(
                    marker + "word " * 50, marker
                )
            if not cached:
                text = metadata.pop("full_text")
                host.rag.file_metadata = {}
                host.rag._extract_text_from_file = lambda path: (text, metadata)
        host.register_rag_tools()
        return _TOOL_REGISTRY["summarize_document"]["function"]

    yield build
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(saved)


@pytest.mark.parametrize("cached", [True, False])
@pytest.mark.parametrize(
    "words,finishes,field",
    [
        (500, (), "summary"),
        (60, (), "summary"),
        (60, ("stop", "length"), "section_summaries"),
        (60, ("stop", "stop", "length"), "segment_summaries"),
    ],
)
def test_damaged_page_is_reported_with_every_summary(
    summarize, cached, words, finishes, field
):
    chat = _Chat(finish_reasons=finishes)
    tool = summarize(chat, pages=3, damaged=[2], cached=cached)
    result = tool(file_path=DOC, max_words_per_section=words)

    assert result.get(field), result
    assert result["status"] == "partial"
    assert result["damaged_pages"] == "2"
    assert "Page 2 is damaged and couldn't be read." in result["note"]
    if field == "section_summaries":
        assert result["pages_covered"] == ["1"]
        assert result["pages_missing"] == ["3"]


def test_a_partly_read_page_makes_the_summary_partial(summarize):
    chat = _Chat()
    tool = summarize(chat, pages=3, partly_read=[2])
    result = tool(file_path=DOC, max_words_per_section=1000)

    assert result["status"] == "partial"
    assert result["partly_read_pages"] == "2"
    assert "damaged_pages" not in result
    assert "Page 2 is damaged and only partly read." in result["note"]


def test_summary_coverage_leaves_a_gap_for_a_damaged_middle_page(summarize):
    chat = _Chat(finish_reasons=("stop", "length"))
    tool = summarize(chat, pages=4, damaged=[2])
    result = tool(file_path=DOC, max_words_per_section=120)

    assert result["status"] == "partial"
    assert result["damaged_pages"] == "2"
    assert result["pages_covered"] == ["1, 3"]
    assert result["pages_missing"] == ["3-4"]


def test_each_section_and_the_synthesis_are_sent_without_history(summarize):
    chat = _Chat()
    tool = summarize(chat, pages=6)

    result = tool(file_path=DOC, summary_type="brief", max_words_per_section=120)

    assert result.get("status") != "error", result
    assert len(chat.calls) > 2, "expected several sections plus a synthesis"
    assert all(call.get("no_history") is True for call in chat.calls)


def test_a_single_section_document_is_sent_without_history(summarize):
    chat = _Chat()
    tool = summarize(chat, pages=1)

    tool(file_path=DOC, summary_type="brief")

    assert [call.get("no_history") for call in chat.calls] == [True]


def test_an_abandoned_summary_stops_between_sections(summarize):
    cancelled = threading.Event()
    chat = _Chat(on_send=cancelled.set)
    tool = summarize(chat, pages=6)

    set_tool_cancel_event(cancelled)
    try:
        tool(file_path=DOC, summary_type="brief", max_words_per_section=120)
    finally:
        set_tool_cancel_event(None)

    assert len(chat.calls) == 1


def test_every_summary_call_gets_the_summary_budget(summarize):
    chat = _Chat()
    tool = summarize(chat, pages=6)

    tool(file_path=DOC, summary_type="brief", max_words_per_section=120)

    assert chat.calls
    assert all(call["max_tokens"] == SUMMARY_MAX_TOKENS for call in chat.calls)


def test_a_thinking_model_summarizes_with_thinking_off(summarize):
    chat = _Chat()
    chat.effective_model = LARGE_DEFAULT_MODEL_NAME
    tool = summarize(chat, pages=1)

    tool(file_path=DOC, summary_type="brief")

    assert chat.calls[0]["chat_template_kwargs"] == {"enable_thinking": False}


@pytest.mark.parametrize(
    ("summary_type", "required", "forbidden"),
    [
        (
            "brief",
            ("at most three complete sentences", "no headings or Markdown bullets"),
            ("## Key Takeaways", "Create a concise 2-3 paragraph"),
        ),
        (
            "bullets",
            ("at most three top-level bullets", "under 20 words", "nested sub-bullets"),
            ("## Key Takeaways", "Use sub-bullets"),
        ),
        (
            "detailed",
            ("at least 250 words", "every number, percentage, dollar amount"),
            ("## Key Takeaways",),
        ),
    ],
)
def test_business_summary_styles_match_the_skill_contract(
    summarize, summary_type, required, forbidden
):
    chat = _Chat()
    tool = summarize(chat, pages=1)

    result = tool(file_path=DOC, summary_type=summary_type)

    assert result["status"] == "success"
    [prompt] = chat.prompts
    assert all(text in prompt for text in required)
    assert all(text not in prompt for text in forbidden)


def test_long_documents_keep_section_detail_for_final_style_synthesis(summarize):
    chat = _Chat()
    tool = summarize(chat, pages=6)

    result = tool(file_path=DOC, summary_type="brief", max_words_per_section=120)

    assert result["status"] == "success"
    *section_prompts, final_prompt = chat.prompts
    assert len(section_prompts) > 1
    assert "at most three complete sentences" in final_prompt
    assert "# Document Summary" not in final_prompt
    assert "## Key Takeaways" not in final_prompt
    assert all(
        "Extract the key facts, numbers, decisions" in prompt
        for prompt in section_prompts
    )
    assert all("[Page N] markers" in prompt for prompt in section_prompts)
    assert all(
        "at most three complete sentences" not in prompt for prompt in section_prompts
    )


_STYLE_MARKERS = {
    "brief": "at most three complete sentences",
    "detailed": "at least 250 words",
    "bullets": "at most three top-level bullets",
}


@pytest.mark.parametrize("summary_type", sorted(_STYLE_MARKERS))
@pytest.mark.parametrize("pages", [1, 6])
def test_no_prompt_leaks_metadata_or_drops_grounding(summarize, summary_type, pages):
    chat = _Chat()
    tool = summarize(chat, pages=pages)

    result = tool(file_path=DOC, summary_type=summary_type, max_words_per_section=120)

    assert result["status"] == "success"
    final_prompt = chat.prompts[-1]
    assert "CRITICAL GROUNDING RULE" in final_prompt
    last_paragraph = final_prompt.strip().split(chr(10) * 2)[-1]
    assert _STYLE_MARKERS[summary_type] in last_paragraph
    other_styles = [m for t, m in _STYLE_MARKERS.items() if t != summary_type]
    for prompt in chat.prompts:
        for leaked in ("Document Information", "**Pages**", "Total Words"):
            assert leaked not in prompt
        assert all(marker not in prompt for marker in other_styles)
    for prompt in chat.prompts[:-1]:
        assert all(marker not in prompt for marker in _STYLE_MARKERS.values())


@pytest.mark.parametrize("pages", [1, 6])
def test_result_tells_the_agent_to_reshape_unsupported_styles(summarize, pages):
    tool = summarize(_Chat(), pages=pages)

    result = tool(file_path=DOC, summary_type="brief", max_words_per_section=120)

    assert "reshape the draft" in result["instruction"]
    assert "document metadata" not in result["instruction"]


@pytest.mark.parametrize("summary_type", ["executive", "action_items", "Brief", ""])
def test_unsupported_styles_are_still_rejected_before_any_llm_call(
    summarize, summary_type
):
    chat = _Chat()
    tool = summarize(chat, pages=1)

    result = tool(file_path=DOC, summary_type=summary_type)

    assert result["status"] == "error"
    assert chat.prompts == []


def test_a_summary_cut_off_at_the_limit_is_an_error_not_a_summary(summarize):
    chat = _Chat(finish_reasons=["length"])
    tool = summarize(chat, pages=1)

    result = tool(file_path=DOC, summary_type="detailed")

    assert result["status"] == "error"
    assert "summary" not in result
    assert "cut off" in result["error"]


def test_text_with_no_page_markers_is_still_summarized_in_sections(summarize):
    """A transcript has no [Page N], so it used to go out as one oversized prompt."""
    chat = _Chat()
    tool = summarize(chat, pages=1)
    host_text = "spoken word " * 5000
    meta = _TOOL_REGISTRY["summarize_document"]["function"].__closure__
    rag = next(c.cell_contents for c in meta if isinstance(c.cell_contents, _Host)).rag
    rag.file_metadata[DOC]["full_text"] = host_text

    result = tool(file_path=DOC, summary_type="brief", max_words_per_section=1000)

    assert result["status"] == "success"
    *sections, _final = chat.prompts
    assert len(sections) >= 10
    longest = max(len(prompt.split()) for prompt in sections)
    assert longest < 1500, "a section must stay near the requested size"
    sent = " ".join(sections)
    assert sent.count("spoken") >= 5000, "every word still reaches the model"


def test_a_section_cut_off_returns_what_was_done_and_names_the_gap(summarize):
    """One failed section used to discard every finished one (#8166)."""
    chat = _Chat(finish_reasons=["stop", "length"])
    tool = summarize(chat, pages=6)

    result = tool(file_path=DOC, summary_type="brief", max_words_per_section=120)

    assert result["status"] == "partial"
    assert "cut off" in result["error"]
    assert result["sections_processed"] == 1
    assert result["pages_covered"] == ["1-2"]
    assert result["pages_missing"] and result["pages_missing"][0].startswith("2")
    assert "leaves out" in result["instruction"]
    assert len(chat.calls) == 2, "no synthesis or later section after the failure"


def test_a_first_section_cut_off_is_still_an_error(summarize):
    chat = _Chat(finish_reasons=["length"])
    tool = summarize(chat, pages=6)

    result = tool(file_path=DOC, summary_type="brief", max_words_per_section=120)

    assert result["status"] == "error"
    assert "cut off" in result["error"]


def test_a_stop_mid_section_is_not_reported_as_a_partial_summary(summarize):
    from gaia.tool_cancellation import ToolCancelled

    sent = []

    def stop_on_second():
        sent.append(1)
        if len(sent) == 2:
            raise ToolCancelled()

    tool = summarize(_Chat(on_send=stop_on_second), pages=6)

    result = tool(file_path=DOC, summary_type="brief", max_words_per_section=120)

    assert result["status"] == "error"


# A page of 50 words with a 60-word cap: every page after the first opens a section.
_ONE_PAGE_PER_SECTION = 60


@pytest.mark.parametrize("pages", [SUMMARY_MAX_SECTIONS])
def test_a_document_at_the_section_cap_is_summarized(summarize, pages):
    chat = _Chat()
    tool = summarize(chat, pages=pages)

    result = tool(
        file_path=DOC,
        summary_type="brief",
        max_words_per_section=_ONE_PAGE_PER_SECTION,
    )

    assert result["status"] == "success", result
    assert result["sections_processed"] == SUMMARY_MAX_SECTIONS


@pytest.mark.parametrize("pages", [SUMMARY_MAX_SECTIONS + 1, 1666])
def test_a_document_past_the_section_cap_is_refused_before_any_model_call(
    summarize, pages
):
    """A 1,666-page PDF planned 44 sections and timed out after an hour (#8218)."""
    chat = _Chat()
    tool = summarize(chat, pages=pages)

    result = tool(
        file_path=DOC,
        summary_type="brief",
        max_words_per_section=_ONE_PAGE_PER_SECTION,
    )

    assert result["status"] == "error"
    assert chat.calls == []
    assert "query_documents" in result["hint"]
    assert result["sections_total"] == pages


class _Clock:
    """Stands in for ``time`` in rag_tools: each model call takes *per_call* s."""

    def __init__(self, per_call):
        self.now = 0.0
        self.per_call = per_call

    def monotonic(self):
        return self.now

    def tick(self):
        self.now += self.per_call

    def __getattr__(self, name):
        import time

        return getattr(time, name)


def test_a_summary_that_would_outrun_its_time_stops_with_what_it_has(
    summarize, monkeypatch
):
    import gaia.agents.tools.rag_tools as rag_tools

    clock = _Clock(per_call=SUMMARY_TIME_BUDGET_S / 3 + 1)
    monkeypatch.setattr(rag_tools, "time", clock)
    chat = _Chat(on_send=clock.tick)
    tool = summarize(chat, pages=10)

    result = tool(
        file_path=DOC,
        summary_type="brief",
        max_words_per_section=_ONE_PAGE_PER_SECTION,
    )

    assert result["status"] == "partial"
    assert "out of time" in result["error"]
    # Two sections fit; a third would cross the budget, so it never starts.
    assert result["sections_processed"] == 2
    assert result["sections_total"] == 10
    assert len(chat.calls) == 2
    assert result["pages_missing"][-1] == "9-10"


def test_a_fast_summary_never_hits_the_time_budget(summarize, monkeypatch):
    import gaia.agents.tools.rag_tools as rag_tools

    clock = _Clock(per_call=1.0)
    monkeypatch.setattr(rag_tools, "time", clock)
    chat = _Chat(on_send=clock.tick)
    tool = summarize(chat, pages=10)

    result = tool(
        file_path=DOC,
        summary_type="brief",
        max_words_per_section=_ONE_PAGE_PER_SECTION,
    )

    assert result["status"] == "success"
