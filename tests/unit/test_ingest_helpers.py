import os
import sys
import tempfile
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, os.path.abspath("src"))

from gaia.messaging.ingest import (
    index_uploaded_document,
    ingest_document_to_rag,
    ingest_image_to_vlm,
)


class DummyVLM:
    def __init__(self, *args, **kwargs):
        self.vlm_model = "dummy-vlm"

    def extract_from_image(self, image_bytes, **kwargs):
        return "extracted-text"


def test_ingest_image_to_vlm_monkeypatch(monkeypatch):
    # Patch VLMClient used by ingest helpers
    monkeypatch.setattr("gaia.messaging.ingest.VLMClient", DummyVLM)

    with tempfile.NamedTemporaryFile(delete=False) as tf:
        tf.write(b"\x89PNG\r\n\x1a\n" + b"data")
        tf.flush()
        path = tf.name

    try:
        res = ingest_image_to_vlm(path)
        assert res["status"] == "success"
        assert "extracted-text" in res["text"]
    finally:
        os.remove(path)


def _chat():
    from gaia.chat.sdk import AgentConfig, AgentSDK

    chat = AgentSDK.__new__(AgentSDK)
    chat.config = AgentConfig(model="test")
    chat.log = Mock()
    chat.rag = None
    chat.rag_enabled = False
    return chat


def test_first_document_enables_rag_on_the_session(monkeypatch):
    monkeypatch.setattr(
        "gaia.agents.registry.machine_embedding_model", lambda: "the-pc-embedder"
    )
    chat = _chat()
    with patch("gaia.rag.sdk.RAGSDK") as rag:
        rag.return_value.index_document.return_value = {"success": True}
        assert ingest_document_to_rag("doc.txt", chat) is True
    assert rag.call_args.args[0].embedding_model == "the-pc-embedder"
    rag.return_value.index_document.assert_called_once_with("doc.txt")


def test_later_documents_are_added_to_the_same_index():
    chat = _chat()
    chat.rag_enabled = True
    chat.rag = Mock()
    chat.rag.index_document.return_value = {"success": True}
    assert ingest_document_to_rag("doc2.txt", chat) is True
    chat.rag.index_document.assert_called_once_with("doc2.txt")


def test_indexing_needs_an_enabled_session():
    with pytest.raises(ValueError, match="enable_rag"):
        _chat().index_document("doc.txt")


@pytest.mark.parametrize("raises", [False, True])
def test_pasting_text_after_the_first_upload_fails(tmp_path, monkeypatch, raises):
    chat = _chat()
    monkeypatch.setattr("gaia.agents.registry.machine_embedding_model", lambda: "test")
    doc = tmp_path / "bad.txt"
    doc.write_text("x", encoding="utf-8")
    with patch("gaia.rag.sdk.RAGSDK") as rag:
        index = rag.return_value.index_document
        if raises:
            index.side_effect = RuntimeError("index failed")
            with pytest.raises(RuntimeError, match="index failed"):
                ingest_document_to_rag(str(doc), chat)
        else:
            index.return_value = {"success": False, "empty_file": True}
            assert ingest_document_to_rag(str(doc), chat) is False

    assert not chat.rag_enabled and chat.rag is None
    assert chat._enhance_with_rag("pasted text") == ("pasted text", None)
    rag.return_value.query.assert_not_called()


def test_failed_second_upload_keeps_the_first_index(tmp_path, monkeypatch):
    chat = _chat()
    monkeypatch.setattr("gaia.agents.registry.machine_embedding_model", lambda: "test")
    with patch("gaia.rag.sdk.RAGSDK") as rag:
        rag.return_value.index_document.side_effect = [
            {"success": True},
            {"success": False},
        ]
        assert ingest_document_to_rag(str(tmp_path / "first.txt"), chat) is True
        assert ingest_document_to_rag(str(tmp_path / "bad.txt"), chat) is False

    rag.assert_called_once()
    assert chat.rag_enabled and chat.rag is rag.return_value
    chat.rag.query.return_value.chunks = []
    chat._enhance_with_rag("What did the first file say?")
    chat.rag.query.assert_called_once()


def test_a_missing_model_on_another_server_needs_that_servers_manager(tmp_path):
    from gaia.llm.lemonade_client import DEFAULT_EMBEDDING_MODEL

    chat = _chat()
    chat.rag_enabled = True
    chat.rag = Mock()
    chat.rag.config.embedding_model = DEFAULT_EMBEDDING_MODEL
    chat.rag.config.base_url = "http://private-server.invalid"
    chat.rag.index_document.return_value = {
        "success": False,
        "error_type": "embedding_unavailable",
        "embedder_missing": True,
        "error": "private details",
    }
    indexed, reason = index_uploaded_document(str(tmp_path / "note.txt"), chat)
    assert not indexed
    assert "Model Manager" in reason
    assert "private" not in reason and "gaia init" not in reason


def test_whitespace_document_reports_no_text(tmp_path):
    from gaia.rag.sdk import RAGSDK, RAGConfig

    config = RAGConfig(
        allowed_paths=[str(tmp_path)],
        cache_dir=str(tmp_path / "cache"),
        use_llm_chunking=False,
        model="test",
        vlm_model=None,
    )
    with patch("gaia.rag.sdk.AgentSDK"):
        rag = RAGSDK(config)
    doc = tmp_path / "whitespace.txt"
    doc.write_text(" \n ", encoding="utf-8")
    with patch.object(rag, "_load_embedder") as load:
        result = rag.index_document(str(doc))
    assert result["success"] is False
    assert result["error_type"] == "no_text"
    load.assert_not_called()
