# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Tests that per-file RAG tools resolve the requested file without guessing.

Asking about ``report.pdf`` must not silently answer from ``q3_report.pdf``;
when a request genuinely matches several indexed files the tool returns an
ambiguity error listing the candidates instead of picking one.
"""

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base.agent import Agent
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools.rag_tools import (
    RAGToolsMixin,
    _match_indexed_files,
    damaged_documents_note,
)

Q3 = "/docs/finance/q3_report.pdf"
REPORT = "/docs/finance/report.pdf"
OTHER_REPORT = "/archive/report.pdf"


class TestMatchIndexedFiles:
    def test_exact_path_wins_over_substring(self):
        assert _match_indexed_files({Q3, REPORT}, REPORT) == [REPORT]

    def test_exact_basename_wins_over_substring(self):
        assert _match_indexed_files({Q3, REPORT}, "report.pdf") == [REPORT]

    def test_trailing_components_disambiguate_same_basename(self):
        files = {REPORT, OTHER_REPORT}
        assert _match_indexed_files(files, "finance/report.pdf") == [REPORT]

    def test_same_basename_in_two_dirs_returns_all_candidates(self):
        files = {REPORT, OTHER_REPORT, Q3}
        assert _match_indexed_files(files, "report.pdf") == [OTHER_REPORT, REPORT]

    def test_single_substring_match_still_resolves(self):
        assert _match_indexed_files({Q3, "/docs/notes.md"}, "q3_rep") == [Q3]

    def test_multiple_substring_matches_return_all(self):
        files = {Q3, "/docs/q3_summary.pdf"}
        assert _match_indexed_files(files, "q3_") == sorted(files)

    def test_backslash_path_matches_forward_slash_index(self):
        assert _match_indexed_files({Q3, REPORT}, "finance\\report.pdf") == [REPORT]

    def test_no_match_returns_empty(self):
        assert _match_indexed_files({Q3}, "budget.xlsx") == []


class _RagHost(Agent, RAGToolsMixin):
    def __init__(self, rag, **kwargs):
        self.rag = rag
        self.max_chunks = 5
        super().__init__(**kwargs)

    def _register_tools(self):
        self.register_rag_tools()

    def _generate_search_keys(self, query):
        return [query]


def _fake_rag(indexed_files):
    rag = MagicMock()
    rag.indexed_files = set(indexed_files)
    rag.chunks = ["chunk text"]
    rag.file_metadata = {}
    rag.file_to_chunk_indices = {}
    rag._retrieve_chunks_from_file.return_value = (["chunk text"], [0.9])
    return rag


def _tool(name):
    return _TOOL_REGISTRY[name]["function"]


def _make_host(rag):
    with patch("gaia.agents.base.agent.AgentSDK"):
        return _RagHost(rag, skip_lemonade=True, silent_mode=True)


class TestQuerySpecificFile:
    def test_an_attachment_is_cited_by_the_name_the_user_knows(self, tmp_path):
        uploads = tmp_path / "chat" / "uploads"
        uploads.mkdir(parents=True)
        copy = uploads / "0123456789ab_kestrel-plan.txt"
        copy.write_text("chunk text", encoding="utf-8")
        rag = _fake_rag({str(copy)})
        _make_host(rag)

        result = _tool("query_specific_file")(file_path=str(copy), query="plan")

        assert result["status"] == "success", result
        assert "'According to kestrel-plan.txt:'" in result["instruction"]
        assert "0123456789ab" not in result["instruction"]
        assert result["message"].endswith("in kestrel-plan.txt")
        # The path stays exact, so the file can still be opened.
        assert result["file"] == str(copy)

    def test_exact_basename_queries_that_file_not_the_substring_match(self):
        rag = _fake_rag({Q3, REPORT})
        _make_host(rag)

        result = _tool("query_specific_file")(file_path="report.pdf", query="revenue")

        assert result.get("status") != "error", result
        searched = {c.args[1] for c in rag._retrieve_chunks_from_file.call_args_list}
        assert searched == {REPORT}

    def test_ambiguous_request_returns_candidates_and_queries_nothing(self):
        rag = _fake_rag({REPORT, OTHER_REPORT})
        _make_host(rag)

        result = _tool("query_specific_file")(file_path="report.pdf", query="revenue")

        assert result["status"] == "error"
        assert "Ambiguous" in result["error"]
        assert result["candidates"] == [OTHER_REPORT, REPORT]
        rag._retrieve_chunks_from_file.assert_not_called()

    def test_single_substring_match_still_queries_it(self):
        rag = _fake_rag({Q3, "/docs/notes.md"})
        _make_host(rag)

        result = _tool("query_specific_file")(file_path="q3_rep", query="revenue")

        assert result.get("status") != "error", result
        searched = {c.args[1] for c in rag._retrieve_chunks_from_file.call_args_list}
        assert searched == {Q3}

    def test_it_gets_the_window_index_document_gets(self):
        """It indexes an unindexed file first; capped at the default, a large PDF
        was abandoned mid-index and the model's retry indexed it a second time."""
        _make_host(_fake_rag(set()))
        build = _TOOL_REGISTRY["index_document"]["timeout"]
        assert build is not None
        assert _TOOL_REGISTRY["query_specific_file"]["timeout"] == build

    def test_a_text_file_is_not_cited_with_the_previous_pdfs_page(self):
        pdf, txt = "/docs/handbook.pdf", "/docs/fed.txt"
        rag = _fake_rag({pdf, txt})
        rag.chunks = ["[Page 1667] end of the handbook", "Fed decision text"]
        rag.chunk_to_file = {0: pdf, 1: txt}
        rag._retrieve_chunks_from_file.return_value = (["Fed decision text"], [0.9])
        _make_host(rag)

        result = _tool("query_specific_file")(file_path="fed.txt", query="rate")

        assert result["chunks"][0]["content"] == "Fed decision text"
        assert "page" not in result["chunks"][0]


@pytest.mark.parametrize("tool_name", ["index_document", "query_specific_file"])
@pytest.mark.parametrize("save_succeeds", [False, True])
def test_indexing_reports_session_save_failure(tmp_path, tool_name, save_succeeds):
    document = tmp_path / "report.txt"
    document.write_text("chunk text", encoding="utf-8")
    file_path = str(document)
    rag = _fake_rag(set())
    rag.chunk_to_file = {0: file_path}
    host = _make_host(rag)
    host.indexed_files = set()
    host.current_session = SimpleNamespace(indexed_documents=[])
    host.session_manager = MagicMock()
    host.session_manager.save_session.return_value = save_succeeds
    host.rebuild_system_prompt = MagicMock()

    def index_file(_rag, path, **_kwargs):
        rag.indexed_files.add(path)
        return {"success": True, "file_name": document.name}, None

    arguments = {"file_path": file_path}
    if tool_name == "query_specific_file":
        arguments["query"] = "chunk"
    with patch("gaia.agents.tools.rag_tools._index_within_budget", index_file):
        result = _tool(tool_name)(**arguments)

    assert result["status"] == "success", result
    assert file_path in host.indexed_files
    assert file_path in host.current_session.indexed_documents
    host.session_manager.save_session.assert_called_once_with(host.current_session)
    if save_succeeds:
        assert "warning" not in result
    else:
        assert "not saved" in result["warning"]
        assert result["warning"] in result["message"]
        if tool_name == "query_specific_file":
            assert result["chunks"][0]["content"] == "chunk text"


class TestDumpDocument:
    def test_ambiguous_request_returns_candidates(self):
        rag = _fake_rag({Q3, "/docs/q3_summary.pdf"})
        _make_host(rag)

        result = _tool("dump_document")(file_name="q3_")

        assert result["status"] == "error"
        assert result["candidates"] == [Q3, "/docs/q3_summary.pdf"]


class TestSummarizeDocument:
    def test_ambiguous_request_returns_candidates(self):
        rag = _fake_rag({Q3, "/docs/q3_summary.pdf"})
        _make_host(rag)

        result = _tool("summarize_document")(file_path="q3_")

        assert result["status"] == "error"
        assert result["candidates"] == [Q3, "/docs/q3_summary.pdf"]


class TestIndexDocumentEviction:
    def _host(self, tmp_path, rag_result):
        old = tmp_path / "old.txt"
        new = tmp_path / "new.txt"
        for doc in (old, new):
            doc.write_text("chunk text", encoding="utf-8")
        rag = _fake_rag(set())
        host = _make_host(rag)
        host.indexed_files = {str(old)}
        host.current_session = None
        host.rebuild_system_prompt = MagicMock()
        calls = []

        def index_file(_rag, path, **_kwargs):
            calls.append(path)
            return dict(rag_result(old, new, path)), None

        return host, old, new, index_file, calls

    def test_the_reply_names_the_evicted_document(self, tmp_path):
        host, old, new, index_file, _ = self._host(
            tmp_path,
            lambda old, new, path: {
                "success": True,
                "file_name": new.name,
                "evicted": [os.path.realpath(old)],
            },
        )
        with patch("gaia.agents.tools.rag_tools._index_within_budget", index_file):
            result = _tool("index_document")(file_path=str(new))

        assert result["status"] == "success"
        assert result["evicted"] == [os.path.realpath(old)]
        assert "old.txt" in result["message"]
        assert str(old) not in host.indexed_files
        assert str(new) in host.indexed_files

    def test_an_evicted_document_is_indexed_again_not_reported_already_indexed(
        self, tmp_path
    ):
        host, old, new, index_file, calls = self._host(
            tmp_path,
            lambda old, new, path: {
                "success": True,
                "file_name": Path(path).name,
                "evicted": [os.path.realpath(old)] if path.endswith("new.txt") else [],
            },
        )
        with patch("gaia.agents.tools.rag_tools._index_within_budget", index_file):
            _tool("index_document")(file_path=str(new))
            again = _tool("index_document")(file_path=str(old))

        assert not again.get("already_indexed"), again
        assert calls == [os.path.realpath(new), os.path.realpath(old)]

    def test_no_eviction_adds_no_field_and_keeps_the_library(self, tmp_path):
        host, old, new, index_file, _ = self._host(
            tmp_path,
            lambda old, new, path: {"success": True, "file_name": new.name},
        )
        with patch("gaia.agents.tools.rag_tools._index_within_budget", index_file):
            result = _tool("index_document")(file_path=str(new))

        assert "evicted" not in result
        assert "removed" not in result["message"]
        assert str(old) in host.indexed_files

    def test_a_similarly_named_document_is_not_forgotten(self, tmp_path):
        keep = tmp_path / "old.txt.bak"
        keep.write_text("chunk text", encoding="utf-8")
        host, old, new, index_file, _ = self._host(
            tmp_path,
            lambda old, new, path: {
                "success": True,
                "file_name": new.name,
                "evicted": [os.path.realpath(old)],
            },
        )
        host.indexed_files.add(str(keep))
        with patch("gaia.agents.tools.rag_tools._index_within_budget", index_file):
            _tool("index_document")(file_path=str(new))

        assert str(keep) in host.indexed_files
        assert str(old) not in host.indexed_files


class TestIndexDocumentUnreadImages:
    """The agent hears when a document's images were not read (#4799)."""

    def _index(self, tmp_path, extra):
        doc = tmp_path / "q3.pdf"
        doc.write_bytes(b"%PDF-1.4")
        host = _make_host(_fake_rag(set()))
        host.indexed_files = set()
        host.current_session = None
        host.rebuild_system_prompt = MagicMock()

        def index_file(_rag, path, **_kwargs):
            return {"success": True, "file_name": doc.name, **extra}, None

        with patch("gaia.agents.tools.rag_tools._index_within_budget", index_file):
            return _tool("index_document")(file_path=str(doc))

    def test_the_reply_says_which_images_went_unread(self, tmp_path):
        note = "Text in images on 2 page(s) was not read because the vision model (v) was not available."
        result = self._index(
            tmp_path, {"unread_image_pages": 2, "unread_images_note": note}
        )

        assert result["status"] == "success"
        assert result["unread_image_pages"] == 2
        assert note in result["message"]
        assert "Tell the user" in result["message"]

    def test_a_fully_read_document_says_nothing_about_images(self, tmp_path):
        result = self._index(tmp_path, {})

        assert "unread_image_pages" not in result
        assert "images" not in result["message"]


class TestIndexDocumentVisionModelFailed:
    """A broken vision model is blamed, not the file (#4741)."""

    def test_the_reply_keeps_the_model_error_and_does_not_blame_the_file(
        self, tmp_path
    ):
        doc = tmp_path / "scan.pdf"
        doc.write_bytes(b"%PDF-1.4")
        host = _make_host(_fake_rag(set()))
        host.indexed_files = set()
        host.current_session = None
        error = "Could not read the images in scan.pdf: the vision model v failed"

        def index_file(_rag, _path, **_kwargs):
            return {
                "success": False,
                "file_name": doc.name,
                "error": error,
                "error_type": "vision_model_failed",
            }, None

        with patch("gaia.agents.tools.rag_tools._index_within_budget", index_file):
            result = _tool("index_document")(file_path=str(doc))

        assert result["status"] == "error"
        assert result["error"] == error
        assert result["error_type"] == "vision_model_failed"
        assert "not the file" in result["hint"]
        assert "check the file" not in result["hint"]


class TestIndexDocumentRereadsUnreadImages:
    """A tracked file whose images went unread is indexed again once they can be read."""

    def _index(self, tmp_path, readable):
        doc = tmp_path / "q3.pdf"
        doc.write_bytes(b"%PDF-1.4")
        rag = _fake_rag({str(doc)})
        rag.is_current.return_value = True
        rag.unread_images_readable.return_value = readable
        host = _make_host(rag)
        host.indexed_files = {str(doc)}
        host.current_session = None
        host.rebuild_system_prompt = MagicMock()
        calls = []

        def index_file(_rag, path, **_kwargs):
            calls.append(path)
            return {"success": True, "file_name": doc.name, "reindexed": True}, None

        with patch("gaia.agents.tools.rag_tools._index_within_budget", index_file):
            result = _tool("index_document")(file_path=str(doc))
        return result, calls

    def test_readable_images_send_it_back_to_the_index(self, tmp_path):
        result, calls = self._index(tmp_path, readable=True)

        assert (
            calls
        ), "the tool answered 'Already indexed' instead of reading the images"
        assert not result.get("already_indexed")

    def test_otherwise_it_stays_already_indexed(self, tmp_path):
        result, calls = self._index(tmp_path, readable=False)

        assert calls == []
        assert result["already_indexed"]


class TestDamagedPages:
    """The agent hears which pages of a PDF could not be read."""

    def _host(self, tmp_path, indexed=True):
        doc = tmp_path / "q3.pdf"
        doc.write_bytes(b"%PDF-1.4")
        path = os.path.realpath(doc)
        rag = _fake_rag({path} if indexed else set())
        rag.freshness.return_value = "current"
        rag.is_current.return_value = True
        rag.unread_images_readable.return_value = False
        rag.full_by.return_value = None
        rag.chunk_to_file = {0: path}
        rag.file_to_chunk_indices = {path: [0]}
        rag._retrieve_chunks.return_value = (["chunk text"], [0.9])
        rag.file_metadata = {path: {"damaged_pages": [2, 3, 7]}}
        host = _make_host(rag)
        host.indexed_files = {path} if indexed else set()
        host.current_session = None
        host.rebuild_system_prompt = MagicMock()
        return path, rag

    def test_the_index_reply_names_them(self, tmp_path):
        path, _ = self._host(tmp_path, indexed=False)
        note = "Pages 2-3, 7 are damaged and couldn't be read."

        def index_file(_rag, _path, **_kwargs):
            return {
                "success": True,
                "file_name": "q3.pdf",
                "damaged_pages": [2, 3, 7],
                "damaged_pages_note": note,
            }, None

        with patch("gaia.agents.tools.rag_tools._index_within_budget", index_file):
            result = _tool("index_document")(file_path=path)

        assert result["status"] == "success"
        assert result["damaged_pages"] == "2-3, 7"
        assert result["message"] == (
            f"Successfully indexed: q3.pdf. {note} Tell the user."
        )

    def test_an_already_indexed_file_still_names_them(self, tmp_path):
        path, _ = self._host(tmp_path)

        result = _tool("index_document")(file_path=path)

        assert result["already_indexed"]
        assert result["damaged_pages"] == "2-3, 7"
        assert "Pages 2-3, 7 are damaged" in result["message"]

    @pytest.mark.parametrize(
        "tool_name, arguments",
        [
            ("query_documents", {"query": "chunk"}),
            ("query_specific_file", {"file_path": "q3.pdf", "query": "chunk"}),
            ("search_indexed_chunks", {"pattern": "chunk"}),
            ("search_indexed_chunks", {"pattern": "not in the text"}),
        ],
    )
    def test_a_search_names_them(self, tmp_path, tool_name, arguments):
        self._host(tmp_path)

        result = _tool(tool_name)(**arguments)

        assert result["status"] == "success", result
        assert result["damaged_pages"] == {"q3.pdf": "2-3, 7"}
        assert "q3.pdf: 2-3, 7" in result["instruction"]

    @pytest.mark.parametrize("words", [20000, 6])
    def test_a_summary_names_them(self, tmp_path, words):
        path, rag = self._host(tmp_path)
        rag.file_metadata[path]["full_text"] = "[Page 1]\none two\n[Page 4]\nsix ten"
        rag.chat.effective_model = None
        rag.chat.send.return_value = SimpleNamespace(text="Short.", finish_reason="stop")

        result = _tool("summarize_document")(
            file_path="q3.pdf", max_words_per_section=words
        )

        assert result["status"] == "success", result
        assert result["damaged_pages"] == {"q3.pdf": "2-3, 7"}
        assert "q3.pdf: 2-3, 7" in result["instruction"]
        assert "Present this as a draft" in result["instruction"]

    def test_a_summary_cut_short_names_them_too(self, tmp_path):
        path, rag = self._host(tmp_path)
        rag.file_metadata[path]["full_text"] = "[Page 1]\none two\n[Page 4]\nsix ten"
        rag.chat.effective_model = None
        rag.chat.send.side_effect = [
            SimpleNamespace(text="Short.", finish_reason="stop"),
            RuntimeError("no answer"),
        ]

        result = _tool("summarize_document")(
            file_path="q3.pdf", max_words_per_section=6
        )

        assert result["status"] == "partial", result
        assert result["damaged_pages"] == {"q3.pdf": "2-3, 7"}

    def test_a_search_of_undamaged_files_says_nothing(self, tmp_path):
        path, rag = self._host(tmp_path)
        rag.file_metadata = {path: {}}

        result = _tool("query_specific_file")(file_path="q3.pdf", query="chunk")

        assert result["status"] == "success", result
        assert "damaged_pages" not in result
        assert "amaged pages" not in result["instruction"]

    def test_many_damaged_documents_are_counted_not_all_named(self):
        damaged = {f"r{n:02d}.pdf": "1" for n in range(12)}

        note = damaged_documents_note(damaged)

        assert "r09.pdf: 1" in note
        assert "r10.pdf" not in note
        assert "and 2 more documents" in note
