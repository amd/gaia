# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""An embedder that cannot run is an error, not "no relevant information" (#5111).

With Lemonade down, every embedding search raised, the tool swallowed each one
and answered as if the documents held nothing on the topic.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
import requests
import responses

from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools import rag_tools
from gaia.agents.tools.rag_tools import RAGToolsMixin
from gaia.daemon.broker_client import LeaseWaitCancelled
from gaia.llm.lemonade_client import (
    DEFAULT_EMBEDDING_MODEL,
    LemonadeClient,
    LemonadeClientError,
)
from gaia.rag.sdk import (
    RAGSDK,
    EmbeddingUnavailableError,
    IndexingStopped,
    RAGConfig,
    _EmbedderRelease,
)

# A stop is Cancel reaching the indexer, or a cancelled model-slot wait.
_STOPS = [
    lambda: IndexingStopped("report.pdf"),
    lambda: LeaseWaitCancelled("stopped while waiting for the model slot"),
]

MODEL = "nomic-embed-text-v2-moe-GGUF"


def _lemonade_down() -> LemonadeClientError:
    """The exception chain LemonadeClient.embeddings raises with no server."""
    try:
        try:
            raise requests.exceptions.ConnectionError(
                "HTTPConnectionPool(host='localhost', port=13305): Max retries "
                "exceeded (Caused by NewConnectionError('Failed to establish a "
                "new connection: [WinError 10061]'))"
            )
        except requests.exceptions.RequestException as e:
            raise LemonadeClientError(f"Request failed: {e}")
    except LemonadeClientError as e:
        try:
            raise LemonadeClientError(f"Error generating embeddings: {e}")
        except LemonadeClientError as outer:
            return outer


@pytest.fixture(autouse=True)
def _start_hint(monkeypatch):
    hint = MagicMock()
    hint.instruction = "Start Lemonade Server from the tray icon."
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.describe_start_hint", lambda *a, **k: hint
    )


class _RagHost(RAGToolsMixin):
    def __init__(self, rag):
        self.rag = rag
        self.indexed_files = set()
        self.current_session = None
        self.max_chunks = 5
        self.rebuild_system_prompt = MagicMock()

    def _generate_search_keys(self, query):
        return [query, f"{query} details"]


def _rag(chunks, retrieve_error=None):
    rag = MagicMock()
    rag.index = object()
    rag.chunks = chunks
    rag.chunk_to_file = {i: "/docs/handbook.md" for i in range(len(chunks))}
    rag.indexed_files = {"/docs/handbook.md"}
    rag.file_to_chunk_indices = {"/docs/handbook.md": list(range(len(chunks)))}
    rag.file_metadata = {"/docs/handbook.md": {"full_text": "\n".join(chunks)}}
    if retrieve_error is not None:
        rag._retrieve_chunks.side_effect = retrieve_error
        rag._retrieve_chunks_from_file.side_effect = retrieve_error
    else:
        rag._retrieve_chunks.return_value = ([], [])
        rag._retrieve_chunks_from_file.return_value = ([], [])
    return rag


def _tool(name, **kwargs):
    return _TOOL_REGISTRY[name]["function"](**kwargs)


class TestClassification:
    def test_unreachable_server_is_named(self):
        error = EmbeddingUnavailableError(MODEL, _lemonade_down())
        assert error.unreachable
        assert str(error).startswith("Lemonade Server is not reachable")
        assert MODEL in str(error)

    def test_server_error_is_not_called_unreachable(self):
        error = EmbeddingUnavailableError(
            MODEL, LemonadeClientError("Error generating embeddings: 500 model crashed")
        )
        assert not error.unreachable
        assert str(error).startswith(f"The embedding model {MODEL} failed")


class TestSdk:
    @pytest.fixture
    def sdk(self, tmp_path):
        with patch("gaia.rag.sdk.AgentSDK"):
            rag = RAGSDK(
                RAGConfig(
                    cache_dir=str(tmp_path / "cache"), allowed_paths=[str(tmp_path)]
                )
            )
        rag._get_hmac_key = lambda: b"test-index-key" * 3
        return rag

    @pytest.mark.parametrize(
        "model, entries",
        [
            (DEFAULT_EMBEDDING_MODEL, []),
            (
                DEFAULT_EMBEDDING_MODEL,
                [{"id": DEFAULT_EMBEDDING_MODEL, "downloaded": False}],
            ),
            (
                DEFAULT_EMBEDDING_MODEL,
                [{"id": DEFAULT_EMBEDDING_MODEL, "downloaded": "false"}],
            ),
            (DEFAULT_EMBEDDING_MODEL, [{"id": DEFAULT_EMBEDDING_MODEL}]),
            (
                "embed-gemma-300m-FLM",
                [{"id": DEFAULT_EMBEDDING_MODEL, "downloaded": True}],
            ),
            (
                "user.Twin",
                [
                    {"id": "Twin", "recipe": "llamacpp", "downloaded": True},
                    {"id": "user.Twin", "recipe": "llamacpp", "downloaded": False},
                ],
            ),
            (
                "user.Twin",
                [
                    {"id": "Twin", "recipe": "llamacpp", "downloaded": True},
                    {"id": "TWIN", "recipe": "llamacpp", "downloaded": False},
                ],
            ),
        ],
        ids=[
            "unregistered",
            "missing",
            "bad-flag",
            "no-flag",
            "wrong-model",
            "missing-exact",
            "ambiguous-alias",
        ],
    )
    def test_indexing_never_pulls_or_loads_a_missing_embedder(
        self, sdk, tmp_path, model, entries
    ):
        doc = tmp_path / "doc.txt"
        doc.write_text("The plant inventory is 391.", encoding="utf-8")
        sdk.config.embedding_model = model
        sdk.config.base_url = "http://rag.test:9123/api/v1"
        with responses.RequestsMock() as http:
            http.get(f"{sdk.config.base_url}/models", json={"data": entries})
            result = sdk.index_document(str(doc))
            assert [(c.request.method, c.request.url) for c in http.calls] == [
                ("GET", f"{sdk.config.base_url}/models?show_all=true")
            ]
        assert not result["success"] and result["error_type"] == "embedding_unavailable"
        assert model in result["error"] and "download" in result["error"]
        assert result["embedder_missing"] is True
        assert not result["lemonade_unreachable"] and not result["embedder_busy"]
        # An SDK override points at a different server than gaia init would use.
        assert "Model Manager" in result["error"] and "gaia init" not in result["error"]
        assert sdk.embedder is None and not sdk.indexed_files

    def test_install_advice_for_the_setup_server(self, sdk, monkeypatch):
        url = "http://setup.test:9123/api/v1"
        monkeypatch.setenv("LEMONADE_BASE_URL", url)
        with responses.RequestsMock() as http:
            http.get(f"{url}/models", json={"data": []})
            with pytest.raises(EmbeddingUnavailableError) as exc:
                sdk._load_embedder()
            assert [c.request.method for c in http.calls] == ["GET"]
        assert exc.value.missing
        assert f"gaia init --download-model {DEFAULT_EMBEDDING_MODEL}" in str(exc.value)
        advice = rag_tools._embedding_error(exc.value)
        assert "download" in advice["next_step"]
        assert "--profile rag" not in advice["next_step"]

        host = _RagHost(sdk)
        host.config = SimpleNamespace(surface="agent_ui")
        desktop = rag_tools._embedding_error(exc.value, host)
        assert "Settings > Models > Setup" in desktop["error"]
        assert "gaia init" not in str(desktop)
        entry = rag_tools._reindex_failure(
            "file.txt",
            {
                "error_type": "embedding_unavailable",
                "error": str(exc.value),
                "embedder_missing": True,
            },
            host,
        )
        assert "Settings > Models > Setup" in entry["message"]
        assert "gaia init" not in str(entry)

    @pytest.mark.parametrize("recipe", ["cloud", "collection.router"])
    def test_a_hosted_or_routed_embedder_is_never_loaded(self, sdk, recipe):
        sdk.config.embedding_model = "company.embedding"
        sdk.llm_client = MagicMock()
        sdk.llm_client.list_models.return_value = {
            "data": [{"id": "company.embedding", "downloaded": True, "recipe": recipe}]
        }
        with pytest.raises(EmbeddingUnavailableError, match="local"):
            sdk._load_embedder()
        sdk.llm_client.load_model.assert_not_called()
        sdk.llm_client.unload_model.assert_not_called()

    @pytest.mark.parametrize("alias", [False, True])
    @pytest.mark.parametrize(
        "metadata",
        [
            {"labels": ["cloud"]},
            {"cloud_provider": "venice"},
            {"recipe": "llamacpp", "labels": ["embedding", "cloud"]},
        ],
    )
    def test_cloud_metadata_rules_out_a_declared_embedder(self, sdk, alias, metadata):
        model = DEFAULT_EMBEDDING_MODEL
        name = model.removeprefix("user.") if alias else model
        client = sdk.llm_client = MagicMock()
        client.list_models.return_value = {
            "data": [{"id": name, "downloaded": True, **metadata}]
        }
        with pytest.raises(EmbeddingUnavailableError, match="local"):
            sdk._load_embedder()
        _EmbedderRelease.release(client, model, sdk.log)
        client.unload_model.assert_not_called()
        client.load_model.assert_not_called()

    @pytest.mark.parametrize("missing", [True, False])
    def test_check_the_id_lemonade_will_load_before_either_swap(self, sdk, missing):
        registered = DEFAULT_EMBEDDING_MODEL
        alias = registered.removeprefix("user.")
        assert alias != registered
        sdk.config.embedding_model = alias
        client = sdk.llm_client = LemonadeClient(base_url="http://127.0.0.1:1/api/v1")
        catalog = {
            "data": [
                {"id": alias, "recipe": "llamacpp", "downloaded": True},
                {
                    "id": registered,
                    "recipe": "llamacpp" if missing else "cloud",
                    "downloaded": not missing,
                },
            ]
        }
        with (
            patch.object(client, "list_models", return_value=catalog),
            patch.object(client, "is_users_server", return_value=False),
            patch.object(client, "unload_model") as unload,
            patch.object(client, "_load_model_leased", return_value={}) as load,
            patch("gaia.daemon.broker_client.model_lease"),
        ):
            with pytest.raises(
                EmbeddingUnavailableError, match="downloaded" if missing else "local"
            ):
                sdk._load_embedder()
            _EmbedderRelease.release(client, alias, sdk.log)
            unload.assert_not_called()
            load.assert_not_called()

    def test_failed_catalog_read_is_not_reported_as_a_missing_download(self, sdk):
        sdk.llm_client = MagicMock()
        sdk.llm_client.list_models.side_effect = _lemonade_down()
        with pytest.raises(EmbeddingUnavailableError) as exc:
            sdk._load_embedder()
        assert exc.value.unreachable and not exc.value.missing
        sdk.llm_client.ensure_model_downloaded.assert_not_called()
        sdk.llm_client.load_model.assert_not_called()

    def test_retry_after_setup_recognises_a_downloaded_stripped_id(self, sdk):
        model = sdk.config.embedding_model
        sdk.llm_client = MagicMock()
        sdk.llm_client.list_models.side_effect = [
            {"data": []},
            {"data": [{"id": model.removeprefix("user.").lower(), "downloaded": True}]},
        ]
        with patch("gaia.daemon.broker_client.model_lease"):
            with pytest.raises(EmbeddingUnavailableError):
                sdk._load_embedder()
            sdk._load_embedder()
            sdk._load_embedder()
        assert sdk.llm_client.list_models.call_count == 2
        sdk.llm_client.ensure_model_downloaded.assert_not_called()
        sdk.llm_client.load_model.assert_called_once()
        assert sdk.llm_client.load_model.call_args.args == (model,)
        assert sdk.embedder is sdk.llm_client

    def test_encode_failure_raises_embedding_unavailable(self, sdk, monkeypatch):
        monkeypatch.setattr("gaia.rag.sdk.time.sleep", lambda _s: None)
        sdk.embedder = MagicMock()
        sdk.embedder.embeddings.side_effect = _lemonade_down()
        with pytest.raises(EmbeddingUnavailableError) as exc:
            sdk._encode_texts(["hello"])
        assert exc.value.unreachable

    def test_embedder_load_failure_raises_embedding_unavailable(self, sdk):
        sdk.llm_client = MagicMock()
        sdk.llm_client.list_models.return_value = {
            "data": [{"id": sdk.config.embedding_model, "downloaded": True}]
        }
        sdk.llm_client.load_model.side_effect = _lemonade_down()
        with patch("gaia.daemon.broker_client.model_lease"):
            with pytest.raises(EmbeddingUnavailableError) as exc:
                sdk._load_embedder()
        assert exc.value.unreachable

    @pytest.mark.parametrize("make_stop", _STOPS)
    def test_a_stop_during_the_embedder_load_is_a_stop_not_a_failure(
        self, sdk, make_stop
    ):
        """Cancel can reach a wait for the embedder's model slot. Wrapped as an
        embedder failure, it was logged as one."""
        stopped = make_stop()
        sdk.llm_client = MagicMock()
        sdk.llm_client.list_models.return_value = {
            "data": [{"id": sdk.config.embedding_model, "downloaded": True}]
        }
        sdk.llm_client.load_model.side_effect = LemonadeClientError("wrapped")
        sdk.llm_client.load_model.side_effect.__cause__ = stopped
        with patch("gaia.daemon.broker_client.model_lease"):
            with pytest.raises(type(stopped)) as exc:
                sdk._load_embedder()
        assert exc.value is stopped

    @pytest.mark.parametrize("make_stop", _STOPS)
    def test_a_stop_during_an_embedding_request_is_a_stop_not_a_failure(
        self, sdk, caplog, make_stop
    ):
        stopped = make_stop()
        wrapped = LemonadeClientError("Error generating embeddings: wrapped")
        wrapped.__cause__ = stopped
        sdk.embedder = MagicMock()
        sdk.embedder.embeddings.side_effect = wrapped

        with pytest.raises(type(stopped)) as exc:
            sdk._encode_texts(["hello"])
        assert exc.value is stopped
        assert "failed" not in caplog.text

    def test_index_document_reports_the_embedding_cause(self, sdk, tmp_path):
        doc = tmp_path / "doc.txt"
        doc.write_text("some content to index", encoding="utf-8")
        sdk._load_embedder = lambda: None

        def _down(texts, **kwargs):
            raise EmbeddingUnavailableError(MODEL, _lemonade_down())

        sdk._encode_texts = _down
        stats = sdk.index_document(str(doc))
        assert stats["success"] is False
        assert stats["error_type"] == "embedding_unavailable"
        assert stats["lemonade_unreachable"] is True
        assert "not reachable" in stats["error"]

    def test_search_still_works_when_embedding_succeeds(self, sdk, tmp_path):
        doc = tmp_path / "doc.txt"
        doc.write_text("some content to index", encoding="utf-8")
        sdk._load_embedder = lambda: None
        sdk._encode_texts = lambda texts, **kw: np.ones((len(texts), 4), "float32")
        assert sdk.index_document(str(doc))["success"]
        chunks, _ = sdk._retrieve_chunks("content")
        assert chunks


class TestQueryTools:
    def test_query_documents_outage_is_an_error(self):
        down = EmbeddingUnavailableError(MODEL, _lemonade_down())
        # A keyword hit must not pass a search that never ran off as a result.
        _RagHost(_rag(["the vacation policy is 20 days"], down)).register_rag_tools()
        result = _tool("query_documents", query="vacation policy")
        assert result["status"] == "error", result
        assert result["error_type"] == "embedding_unavailable"
        assert "not reachable" in result["error"]
        assert "tray icon" in result["next_step"]
        assert "No relevant information" not in str(result)

    @pytest.mark.parametrize(
        "surface,step", [("agent_ui", "Settings > Models > Setup"), ("tui", "/setup")]
    )
    def test_apps_get_setup_instead_of_a_launch_or_install_command(self, surface, step):
        for cause in (
            _lemonade_down(),
            LemonadeClientError("Error generating embeddings: 500"),
        ):
            down = EmbeddingUnavailableError(MODEL, cause)
            host = _RagHost(_rag(["the vacation policy is 20 days"], down))
            host.config = SimpleNamespace(surface=surface)
            host.register_rag_tools()
            result = _tool("query_documents", query="vacation policy")
            assert step in result["next_step"]
            assert "gaia init" not in str(result) and "tray icon" not in str(result)

    def test_missing_document_search_in_the_app_does_not_prescribe_pip(self):
        host = _RagHost(None)
        host.config = SimpleNamespace(surface="agent_ui")
        host._rag_init_error = ImportError("missing module")
        host.register_rag_tools()
        result = _tool("list_indexed_documents")
        assert "Paste the relevant text" in result["error"]
        assert "pip" not in str(result)

    def test_query_documents_genuine_empty_result_is_a_success(self):
        _RagHost(_rag(["the vacation policy is 20 days"])).register_rag_tools()
        result = _tool("query_documents", query="quarterly revenue")
        assert result["status"] == "success"
        assert result["num_chunks"] == 0
        assert "No relevant information" in result["message"]

    def test_query_documents_unexpected_error_is_not_a_fallback(self):
        class _Broken(_RagHost):
            def _generate_search_keys(self, query):
                raise RuntimeError("search-key model crashed")

        _Broken(_rag(["x"])).register_rag_tools()
        result = _tool("query_documents", query="anything")
        assert result["status"] == "error"
        assert "search-key model crashed" in result["error"]
        assert "general knowledge" not in str(result)

    def test_query_specific_file_outage_is_an_error(self):
        down = EmbeddingUnavailableError(
            MODEL, LemonadeClientError("Error generating embeddings: 500")
        )
        _RagHost(_rag(["the vacation policy is 20 days"], down)).register_rag_tools()
        result = _tool(
            "query_specific_file", file_path="/docs/handbook.md", query="vacation"
        )
        assert result["status"] == "error", result
        assert result["error_type"] == "embedding_unavailable"
        assert "gaia init --profile rag" in result["next_step"]

    def test_one_failed_search_key_is_not_an_outage(self):
        rag = _rag(["the vacation policy is 20 days"])
        rag._retrieve_chunks.side_effect = [
            EmbeddingUnavailableError(MODEL, LemonadeClientError("blip")),
            (["the vacation policy is 20 days"], [0.9]),
        ]
        _RagHost(rag).register_rag_tools()
        result = _tool("query_documents", query="vacation")
        assert result["status"] == "success"
        assert result["num_chunks"] == 1


class TestIndexTools:
    STATS = {
        "success": False,
        "file_name": "doc.txt",
        "error": f"Lemonade Server is not reachable, so the embedding model {MODEL} could not run",
        "error_type": "embedding_unavailable",
        "lemonade_unreachable": True,
    }

    def test_index_document_outage_names_the_cause(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rag_tools, "INDEX_FOREGROUND_BUDGET_S", 5, raising=False)
        doc = tmp_path / "doc.txt"
        doc.write_text("hello", encoding="utf-8")
        rag = MagicMock()
        rag.index_document.return_value = dict(self.STATS)
        host = _RagHost(rag)
        host.register_rag_tools()
        result = _tool("index_document", file_path=str(doc))
        assert result["status"] == "error"
        assert result["error_type"] == "embedding_unavailable"
        assert "tray icon" in result["next_step"]
        assert str(doc) not in host.indexed_files

    def test_index_directory_stops_at_an_outage(self, tmp_path):
        for name in ("a.txt", "b.txt", "c.txt"):
            (tmp_path / name).write_text("hello", encoding="utf-8")
        rag = MagicMock()
        rag.index_document.return_value = dict(self.STATS)
        _RagHost(rag).register_rag_tools()
        result = _tool("index_directory", directory_path=str(tmp_path))
        assert result["status"] == "error"
        assert result["error_type"] == "embedding_unavailable"
        assert rag.index_document.call_count == 1

    def test_missing_embedder_needs_a_download_before_retry(self, tmp_path):
        for name in ("a.txt", "b.txt"):
            (tmp_path / name).write_text(name, encoding="utf-8")
        rag = MagicMock()
        rag.index_document.return_value = {
            "success": False,
            "error": "Download the model in Lemonade's Model Manager.",
            "error_type": "embedding_unavailable",
            "embedder_missing": True,
        }
        _RagHost(rag).register_rag_tools()
        result = _tool("index_directory", directory_path=str(tmp_path))
        assert result["status"] == "error"
        assert "Model Manager" in result["error"]
        assert "download" in result["next_step"]
        assert "gaia init" not in result["next_step"]
        assert rag.index_document.call_count == 1

    def test_app_directory_failure_names_no_command_even_in_per_file_reasons(
        self, tmp_path
    ):
        (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
        rag = MagicMock()
        rag.index_document.return_value = {
            "success": False,
            "error": f"Not downloaded. Run `gaia init --download-model {DEFAULT_EMBEDDING_MODEL}`.",
            "error_type": "embedding_unavailable",
            "embedder_missing": True,
        }
        host = _RagHost(rag)
        host.config = SimpleNamespace(surface="agent_ui")
        host.register_rag_tools()
        result = _tool("index_directory", directory_path=str(tmp_path))
        assert result["status"] == "error"
        assert "Settings > Models > Setup" in result["failure_reasons"]["a.txt"]
        assert "gaia init" not in str(result)

    def test_index_directory_with_every_file_failing_is_an_error(self, tmp_path):
        for name in ("a.txt", "b.txt"):
            (tmp_path / name).write_text("hello", encoding="utf-8")
        rag = MagicMock()
        rag.index_document.return_value = {"success": False, "error": "bad file"}
        _RagHost(rag).register_rag_tools()
        result = _tool("index_directory", directory_path=str(tmp_path))
        assert result["status"] == "error"
        assert result["failed_count"] == 2
        assert set(result["failure_reasons"].values()) == {"bad file"}

    def test_index_directory_partial_failure_is_a_success_with_reasons(self, tmp_path):
        for name in ("a.txt", "b.txt"):
            (tmp_path / name).write_text("hello", encoding="utf-8")
        rag = MagicMock()
        rag.index_document.side_effect = [
            {"success": True},
            {"success": False, "error": "bad file"},
        ]
        _RagHost(rag).register_rag_tools()
        result = _tool("index_directory", directory_path=str(tmp_path))
        assert result["status"] == "success"
        assert result["indexed_count"] == 1
        assert result["failed_count"] == 1
        assert "1 failed" in result["message"]


class TestOutageAdversarial:
    """An outage, an empty result and a partial failure stay distinguishable."""

    @pytest.mark.parametrize(
        "errors",
        [
            # Every key fails, for different reasons.
            [
                EmbeddingUnavailableError(MODEL, _lemonade_down()),
                EmbeddingUnavailableError(MODEL, LemonadeClientError("500")),
            ],
            # Every key fails the same way.
            [EmbeddingUnavailableError(MODEL, LemonadeClientError("timeout"))] * 2,
        ],
    )
    def test_every_key_failing_is_an_outage_whatever_the_mix(self, errors):
        rag = _rag(["the vacation policy is 20 days"])
        rag._retrieve_chunks.side_effect = errors
        _RagHost(rag).register_rag_tools()

        result = _tool("query_documents", query="vacation policy")

        assert result["status"] == "error", result
        assert result["error_type"] == "embedding_unavailable"
        assert "No relevant information" not in str(result)

    def test_a_key_that_worked_but_found_nothing_beside_a_failed_one(self):
        """One search ran and found nothing: an empty answer, never an outage."""
        rag = _rag(["the vacation policy is 20 days"])
        rag._retrieve_chunks.side_effect = [
            ([], []),
            EmbeddingUnavailableError(MODEL, LemonadeClientError("blip")),
        ]
        _RagHost(rag).register_rag_tools()

        result = _tool("query_documents", query="quarterly revenue")

        assert result["status"] == "success", result
        assert result["num_chunks"] == 0

    def test_the_last_key_failing_after_a_hit_keeps_the_hit(self):
        rag = _rag(["the vacation policy is 20 days"])
        rag._retrieve_chunks.side_effect = [
            (["the vacation policy is 20 days"], [0.9]),
            EmbeddingUnavailableError(MODEL, _lemonade_down()),
        ]
        _RagHost(rag).register_rag_tools()

        result = _tool("query_documents", query="vacation")

        assert result["status"] == "success"
        assert result["num_chunks"] == 1

    def test_a_non_embedding_failure_on_every_key_is_an_error_not_empty(self):
        rag = _rag(["the vacation policy is 20 days"])
        rag._retrieve_chunks.side_effect = RuntimeError("faiss index corrupt")
        _RagHost(rag).register_rag_tools()

        result = _tool("query_documents", query="vacation")

        assert result["status"] == "error", result
        assert "No relevant information" not in str(result)
        assert "general knowledge" not in str(result)

    def test_a_keyword_only_hit_is_not_returned_when_no_search_ran(self):
        down = EmbeddingUnavailableError(MODEL, _lemonade_down())
        chunks = ["quarterly revenue was $4M", "quarterly revenue table"]
        _RagHost(_rag(chunks, down)).register_rag_tools()

        result = _tool("query_documents", query="quarterly revenue")

        assert result["status"] == "error"
        assert "quarterly revenue was $4M" not in str(result)

    def test_a_server_error_is_not_mislabelled_unreachable(self):
        cause = LemonadeClientError("Error generating embeddings: 503 overloaded")
        error = EmbeddingUnavailableError(MODEL, cause)

        assert not error.unreachable
        assert "not reachable" not in str(error)

    def test_a_deeply_chained_connection_failure_is_unreachable(self):
        try:
            try:
                raise _lemonade_down()
            except LemonadeClientError as inner:
                raise RuntimeError("embed batch 3 of 9 failed") from inner
        except RuntimeError as outer:
            error = EmbeddingUnavailableError(MODEL, outer)

        assert error.unreachable

    def test_a_file_search_whose_every_key_failed_is_an_error_not_a_hit(self):
        rag = _rag(["the vacation policy is 20 days"])
        rag._retrieve_chunks_from_file.side_effect = RuntimeError("faiss index corrupt")
        _RagHost(rag).register_rag_tools()

        result = _tool(
            "query_specific_file", file_path="/docs/handbook.md", query="vacation"
        )

        assert result["status"] == "error", result
        assert "faiss index corrupt" in result["error"]

    def test_one_key_failing_for_another_reason_is_still_a_search(self):
        rag = _rag(["the vacation policy is 20 days"])
        rag._retrieve_chunks.side_effect = [
            RuntimeError("one bad key"),
            (["the vacation policy is 20 days"], [0.9]),
        ]
        _RagHost(rag).register_rag_tools()

        result = _tool("query_documents", query="vacation")

        assert result["status"] == "success"
        assert result["num_chunks"] == 1
