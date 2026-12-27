# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the Document library's path box tells a user when indexing goes wrong.

A folder path, a missing file, a file outside the readable folders and a file
that can't be parsed each get their own plain answer; none shows a Python repr.
"""

import contextlib
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from starlette.testclient import TestClient

from gaia.ui._chat_helpers import UnreadableDocumentError
from gaia.ui.utils import DOCUMENT_ROOTS_ENV


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake home as the only readable root, with GAIA's state in tmp too."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    monkeypatch.delenv(DOCUMENT_ROOTS_ENV, raising=False)
    return fake_home


@pytest.fixture
def client(home):
    from gaia.ui.server import create_app

    # A folder job runs on between requests, so the client keeps its loop.
    with TestClient(create_app(db_path=":memory:")) as c:
        yield c


def _upload(client, path):
    return client.post("/api/documents/upload-path", json={"filepath": str(path)})


def _index_folder(client, folder, fake_index, timeout_s: float = 30.0):
    """Add *folder* with *fake_index* standing in for the RAG pipeline, and wait.

    ``fake_index=None`` keeps the real pipeline. A refused start returns as
    is; else the finished job's report, whose counts are those the one-shot
    response had.
    """
    with (
        patch("gaia.ui.server._index_document", fake_index)
        if fake_index is not None
        else contextlib.nullcontext()
    ):
        resp = client.post(
            "/api/documents/index-folder",
            json={"folder_path": str(folder), "recursive": False},
        )
        if resp.status_code != 200:
            return resp
        job_id = resp.json()["job_id"]
        deadline = time.monotonic() + timeout_s
        while resp.json()["state"] == "running":
            assert time.monotonic() < deadline, f"folder job {job_id} did not end"
            time.sleep(0.05)
            resp = client.get(f"/api/documents/index-jobs/{job_id}")
            assert resp.status_code == 200, resp.text
    return resp


class TestFolderPath:
    def test_folder_is_named_as_a_folder_not_a_file_type(self, home, client):
        folder = home / "documents"
        folder.mkdir()

        resp = _upload(client, folder)

        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert detail["status"] == "is_folder"
        assert "is a folder" in detail["message"]
        assert "File type not allowed" not in detail["message"]

    def test_folder_indexing_counts_added_and_skipped_files(self, home, client):
        folder = home / "documents"
        folder.mkdir()
        (folder / "notes.md").write_text("# Notes")
        (folder / "setup.exe").write_bytes(b"MZ")
        (folder / "photo.heic").write_bytes(b"\x00")
        (folder / "nested").mkdir()
        (folder / "nested" / "deep.md").write_text("below the top level")

        async def fake_index(_path, **_kwargs):
            return 2

        resp = _index_folder(client, folder, fake_index)

        assert resp.status_code == 200
        body = resp.json()
        assert body["indexed"] == 1
        assert body["skipped"] == 2
        assert body["failed"] == 0
        assert [d["filename"] for d in body["documents"]] == ["notes.md"]

    def test_tilde_folder_path_reaches_folder_indexing(self, home, client, monkeypatch):
        """``~`` is the user's home, not a folder named ``~`` in the server's cwd."""
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        folder = home / "documents"
        folder.mkdir()
        (folder / "notes.md").write_text("# Notes")

        resp = _upload(client, "~/documents")
        assert resp.status_code == 400
        assert resp.json()["detail"]["status"] == "is_folder"

        async def fake_index(_path, **_kwargs):
            return 1

        resp = _index_folder(client, "~/documents", fake_index)
        assert resp.status_code == 200
        assert resp.json()["indexed"] == 1


class TestBothRoutesShareOneRootCheck:
    """A folder upload-path calls a folder, index-folder must accept, and vice versa."""

    def _index_folder(self, client, folder):
        async def fake_index(_path, **_kwargs):
            return 1

        return _index_folder(client, folder, fake_index)

    def test_folder_in_an_extra_root_outside_home_indexes(
        self, tmp_path, home, client, monkeypatch
    ):
        extra = tmp_path / "shared"
        folder = extra / "reports"
        folder.mkdir(parents=True)
        (folder / "q3.md").write_text("# Q3")
        monkeypatch.setenv(DOCUMENT_ROOTS_ENV, str(extra))

        handed_off = _upload(client, folder)
        assert handed_off.json()["detail"]["status"] == "is_folder"

        resp = self._index_folder(client, folder)
        assert resp.status_code == 200
        assert resp.json()["indexed"] == 1

    def test_the_root_folder_itself_is_a_folder_on_both_routes(self, home, client):
        (home / "notes.md").write_text("# Notes")

        assert _upload(client, home).json()["detail"]["status"] == "is_folder"
        assert self._index_folder(client, home).json()["indexed"] == 1

    def test_outside_the_roots_both_routes_give_the_same_answer(
        self, tmp_path, home, client
    ):
        outside = tmp_path / "elsewhere"
        outside.mkdir()

        from_file_route = _upload(client, outside)
        from_folder_route = self._index_folder(client, outside)

        assert from_file_route.status_code == from_folder_route.status_code == 403
        assert from_file_route.json()["detail"] == from_folder_route.json()["detail"]


class TestFolderFailuresGetARow:
    """A file a folder add couldn't index shows in the library, to retry from."""

    def _index_folder(self, client, folder, fake_index):
        return _index_folder(client, folder, fake_index)

    def _library(self, client):
        documents = client.get("/api/documents").json()["documents"]
        return {d["filename"]: d for d in documents}

    def test_a_failed_file_gets_a_failed_row_with_its_reason(self, home, client):
        folder = home / "crowd"
        folder.mkdir()
        (folder / "report.md").write_text("# Report")
        (folder / "contract_summary.txt").write_text("Price 31,880 USD/t")

        async def fake_index(path, **_kwargs):
            if Path(path).name == "contract_summary.txt":
                raise RuntimeError("the embedder was restarting")
            return 2

        body = self._index_folder(client, folder, fake_index).json()

        assert (body["indexed"], body["failed"]) == (1, 1)
        assert [d["filename"] for d in body["documents"]] == ["report.md"]
        row = self._library(client)["contract_summary.txt"]
        assert row["indexing_status"] == "failed"
        assert "embedder was restarting" in row["last_error"]

    def test_each_failure_names_its_file_and_kind(self, home, client):
        folder = home / "mixed"
        folder.mkdir()
        (folder / "a_broken.pdf").write_bytes(b"%PDF-1.4 truncated")
        (folder / "b_notes.txt").write_text("notes")

        async def fake_index(path, **_kwargs):
            if Path(path).name == "a_broken.pdf":
                raise UnreadableDocumentError("Could not read PDF", "corrupted")
            raise RuntimeError("the embedder was restarting")

        body = self._index_folder(client, folder, fake_index).json()

        kinds = {f["file"]: f["kind"] for f in body["failures"]}
        assert kinds == {"a_broken.pdf": "corrupted", "b_notes.txt": None}
        for failure, error in zip(body["failures"], body["errors"], strict=True):
            assert error.startswith(f"{failure['file']}: ")

    def test_a_file_that_yields_nothing_is_failed_not_complete(self, home, client):
        folder = home / "weird"
        folder.mkdir()
        (folder / "zero.txt").write_text(" ")

        async def fake_index(_path, **_kwargs):
            return 0

        body = self._index_folder(client, folder, fake_index).json()

        assert (body["indexed"], body["failed"], body["documents"]) == (0, 1, [])
        assert self._library(client)["zero.txt"]["indexing_status"] == "failed"

    def test_a_failed_row_can_be_retried(self, home, client):
        folder = home / "crowd"
        folder.mkdir()
        (folder / "contract_summary.txt").write_text("Price 31,880 USD/t")

        async def failing(_path, **_kwargs):
            raise RuntimeError("the embedder was restarting")

        async def working(_path, **_kwargs):
            return 1

        self._index_folder(client, folder, failing)
        doc_id = self._library(client)["contract_summary.txt"]["id"]
        with patch("gaia.ui.server._index_document", working):
            resp = client.post(f"/api/documents/{doc_id}/reindex")

        assert resp.status_code == 200
        assert resp.json()["indexing_status"] == "complete"

    def test_a_row_that_cannot_be_written_keeps_the_rest_of_the_folder(
        self, home, client
    ):
        folder = home / "crowd"
        folder.mkdir()
        (folder / "a_report.md").write_text("# Report")
        (folder / "b_contract.txt").write_text("Price 31,880 USD/t")

        async def fake_index(path, **_kwargs):
            if Path(path).name == "b_contract.txt":
                raise RuntimeError("the embedder was restarting")
            return 2

        with patch(
            "gaia.ui.routers.documents._record_failed_document",
            side_effect=RuntimeError("database is locked"),
        ):
            resp = self._index_folder(client, folder, fake_index)

        assert resp.status_code == 200
        body = resp.json()
        assert [d["filename"] for d in body["documents"]] == ["a_report.md"]
        assert "no library row: database is locked" in body["errors"][0]

    def test_images_are_counted_apart_from_unsupported_files(self, home, client):
        folder = home / "scan"
        folder.mkdir()
        (folder / "letter.md").write_text("# Letter")
        (folder / "photo_receipt.png").write_bytes(b"\x89PNG")
        (folder / "photo_notice.JPG").write_bytes(b"\xff\xd8")
        (folder / "setup.exe").write_bytes(b"MZ")

        async def fake_index(_path, **_kwargs):
            return 1

        body = self._index_folder(client, folder, fake_index).json()

        assert (body["indexed"], body["skipped"], body["skipped_images"]) == (1, 1, 2)


class TestMissingAndOutOfScope:
    def test_missing_file_inside_the_roots_says_it_does_not_exist(self, home, client):
        resp = _upload(client, home / "nope" / "missing.pdf")

        assert resp.status_code == 404
        detail = resp.json()["detail"]
        assert "there is no file at" in detail
        assert "Check the path" in detail
        assert DOCUMENT_ROOTS_ENV not in detail

    def test_existing_file_outside_the_roots_explains_the_roots(
        self, tmp_path, home, client
    ):
        outside = tmp_path / "elsewhere" / "report.pdf"
        outside.parent.mkdir()
        outside.write_bytes(b"%PDF-1.4")

        resp = _upload(client, outside)

        assert resp.status_code == 403
        detail = resp.json()["detail"]
        assert str(home) in detail
        assert "move or copy it under one of those folders" in detail
        assert DOCUMENT_ROOTS_ENV not in detail

    def test_outside_the_roots_answers_the_same_whether_or_not_it_exists(
        self, tmp_path, home, client
    ):
        """No existence oracle outside the roots: a missing file looks the same."""
        present = tmp_path / "elsewhere" / "report.pdf"
        present.parent.mkdir()
        present.write_bytes(b"%PDF-1.4")
        missing = tmp_path / "elsewhere" / "missing.pdf"

        got_present = _upload(client, present)
        got_missing = _upload(client, missing)

        assert got_present.status_code == got_missing.status_code == 403
        assert got_missing.json()["detail"] == got_present.json()["detail"].replace(
            "report.pdf", "missing.pdf"
        )
        assert "not found" not in got_missing.json()["detail"].lower()


class TestUnsupportedType:
    def test_no_python_list_in_the_message(self, home, client):
        exe = home / "tool.exe"
        exe.write_bytes(b"MZ")

        detail = _upload(client, exe).json()["detail"]

        assert "File type not allowed" in detail
        assert ".exe" in detail
        assert "[" not in detail and "'.bat'" not in detail

    def test_file_without_extension_says_so(self, home, client):
        bare = home / "README"
        bare.write_text("hello")

        detail = _upload(client, bare).json()["detail"]

        assert "has no file extension" in detail
        assert "File type not allowed: ." not in detail

    def test_blob_upload_uses_the_same_plain_message(self, home, client):
        resp = client.post(
            "/api/documents/upload",
            files={"file": ("tool.exe", b"MZ", "application/octet-stream")},
        )

        assert resp.status_code == 400
        assert "[" not in resp.json()["detail"]


class TestFailureReason:
    def test_unreadable_file_reason_and_kind_are_stored_and_listed(self, home, client):
        pdf = home / "broken.pdf"
        pdf.write_bytes(b"%PDF-1.4 truncated")
        reason = (
            "RAG indexing failed for broken.pdf: Could not read PDF: broken.pdf\n"
            "The file appears to be corrupted, truncated, or not a valid PDF."
        )

        async def corrupt(_path, display_name=None, progress_key=None):
            raise UnreadableDocumentError(reason, "corrupted")

        with patch("gaia.ui.server._index_document", corrupt):
            resp = _upload(client, pdf)

        assert resp.status_code == 200
        assert resp.json()["indexing_status"] == "failed"
        assert resp.json()["last_error"] == reason
        assert resp.json()["error_kind"] == "corrupted"

        listed = client.get("/api/documents").json()["documents"]
        assert listed[0]["last_error"] == reason
        assert listed[0]["error_kind"] == "corrupted"

    def test_transient_failure_has_no_kind_and_success_clears_both(self, home, client):
        doc_file = home / "notes.md"
        doc_file.write_text("# Notes")

        async def boom(_path, display_name=None, progress_key=None):
            raise RuntimeError("embedder not loaded")

        with patch("gaia.ui.server._index_document", boom):
            failed = _upload(client, doc_file).json()
        assert failed["last_error"] == "embedder not loaded"
        assert failed["error_kind"] is None

        async def ok(_path, display_name=None, progress_key=None):
            return 3

        with patch("gaia.ui.server._index_document", ok):
            resp = client.post(f"/api/documents/{failed['id']}/reindex")

        assert resp.status_code == 200
        assert resp.json()["last_error"] is None
        assert resp.json()["error_kind"] is None


class TestIndexDocumentKinds:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["corrupted", "encrypted", "empty"])
    async def test_permanent_pdf_failures_carry_their_kind(self, kind):
        from gaia.ui._chat_helpers import _index_document

        rag = MagicMock()
        rag.index_document.return_value = {
            "success": False,
            "error": "Could not read PDF: x.pdf",
            "pdf_status": kind,
        }
        with (
            patch("gaia.rag.sdk.RAGSDK", return_value=rag),
            patch("gaia.rag.sdk.RAGConfig"),
        ):
            with pytest.raises(UnreadableDocumentError) as exc_info:
                await _index_document(Path("x.pdf"))

        assert exc_info.value.kind == kind
        assert "Could not read PDF" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_zero_byte_file_is_a_permanent_failure(self):
        from gaia.ui._chat_helpers import _index_document

        rag = MagicMock()
        rag.index_document.return_value = {
            "success": False,
            "error": "File is empty",
            "empty_file": True,
        }
        with (
            patch("gaia.rag.sdk.RAGSDK", return_value=rag),
            patch("gaia.rag.sdk.RAGConfig"),
        ):
            with pytest.raises(UnreadableDocumentError) as exc_info:
                await _index_document(Path("empty.txt"))

        assert exc_info.value.kind == "empty_file"

    def test_rag_marks_a_zero_byte_file(self, tmp_path):
        from gaia.rag.sdk import RAGSDK, RAGConfig

        empty = tmp_path / "empty.txt"
        empty.write_bytes(b"")
        # The empty-file check runs before pypdf is touched.
        with patch("gaia.rag.sdk.RAGSDK._check_dependencies"):
            rag = RAGSDK(RAGConfig(allowed_paths=[str(tmp_path)], show_stats=False))
            result = rag.index_document(str(empty))

        assert result["error"] == "File is empty"
        assert result["empty_file"] is True

    @pytest.mark.asyncio
    async def test_other_failures_stay_plain_runtime_errors(self):
        from gaia.ui._chat_helpers import _index_document

        rag = MagicMock()
        rag.index_document.return_value = {
            "success": False,
            "error": "embedder not loaded",
            "pdf_status": "unreadable",
        }
        with (
            patch("gaia.rag.sdk.RAGSDK", return_value=rag),
            patch("gaia.rag.sdk.RAGConfig"),
        ):
            with pytest.raises(RuntimeError) as exc_info:
                await _index_document(Path("x.pdf"))

        assert not isinstance(exc_info.value, UnreadableDocumentError)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "unreachable, busy, kind",
        [
            (True, False, "model_server_down"),
            (False, True, "model_server_busy"),
            (False, False, "model_server_failed"),
        ],
    )
    async def test_a_model_server_failure_is_not_blamed_on_the_file(
        self, unreachable, busy, kind
    ):
        from gaia.ui._chat_helpers import _index_document

        rag = MagicMock()
        rag.index_document.return_value = {
            "success": False,
            "error": "Lemonade Server is not reachable: HTTPConnectionPool(...)",
            "error_type": "embedding_unavailable",
            "lemonade_unreachable": unreachable,
            "embedder_busy": busy,
        }
        with (
            patch("gaia.rag.sdk.RAGSDK", return_value=rag),
            patch("gaia.rag.sdk.RAGConfig"),
        ):
            with pytest.raises(RuntimeError) as exc_info:
                await _index_document(Path("third.md"))

        assert getattr(exc_info.value, "kind", None) == kind
        assert not isinstance(exc_info.value, UnreadableDocumentError)


def _drop_while(client, index, name="lantern.md", body=b"# Lantern"):
    with patch("gaia.ui.server._index_document", index):
        return client.post(
            "/api/documents/upload",
            files={"file": (name, body)},
            headers={"x-gaia-ui": "1", "x-gaia-client": "agent-ui"},
        )


_EMBEDDER_500 = (
    "The embedding model user.embeddinggemma-300m-GGUF failed: Error generating "
    'embeddings: Request failed with status 500: {"error":{"code":500,"details":'
    '{"backend":"llama-server","response":{"error":{"code":500,"message":'
    '"decode() failed: vk::Queue::submit: ErrorDeviceLost"}}}}}'
)


class TestEmbedderServerError:
    """An embedder 500 reads as one plain sentence; the raw JSON stays in the log."""

    def _rag_answering(self, error):
        rag = MagicMock()
        rag.index_document.return_value = {
            "success": False,
            "error": error,
            "error_type": "embedding_unavailable",
            "lemonade_unreachable": False,
            "embedder_busy": False,
        }
        return rag

    def test_missing_embedder_is_named_on_each_folder_file_and_row(self, home, client):
        folder = home / "documents"
        folder.mkdir()
        for name in ("first.txt", "second.txt"):
            (folder / name).write_text(f"Contents of {name}", encoding="utf-8")

        with (
            patch("gaia.rag.sdk.AgentSDK"),
            patch("gaia.llm.lemonade_client.LemonadeClient", autospec=True) as factory,
        ):
            lemonade = factory.return_value
            lemonade.base_url = "http://library.test:9123/api/v1"
            lemonade.list_models.return_value = {"data": []}
            body = _index_folder(client, folder, None).json()
            lemonade.ensure_model_downloaded.assert_not_called()
            lemonade.load_model.assert_not_called()
            lemonade.unload_model.assert_not_called()

        assert (body["indexed"], body["failed"]) == (0, 2)
        assert {f["kind"] for f in body["failures"]} == {"embedder_missing"}
        assert {f["error_kind"] for f in body["files"]} == {"embedder_missing"}
        rows = client.get("/api/documents").json()["documents"]
        assert len(rows) == 2
        for row in rows:
            assert row["indexing_status"] == "failed"
            assert row["error_kind"] == "embedder_missing"
            assert "document search model isn't downloaded" in row["last_error"]
            assert (
                "Settings" in row["last_error"]
                and "Model provider" in row["last_error"]
            )
            assert "stopped" not in row["last_error"]

    def test_folder_add_names_the_server_not_its_json(self, home, client, caplog):
        folder = home / "orders"
        folder.mkdir()
        (folder / "orders_big.csv").write_text("id,total\n1,2\n")
        rag = self._rag_answering(_EMBEDDER_500)

        with (
            patch("gaia.rag.sdk.RAGSDK", return_value=rag),
            patch("gaia.rag.sdk.RAGConfig"),
            caplog.at_level("WARNING"),
        ):
            body = _index_folder(client, folder, None).json()

        assert (body["indexed"], body["failed"]) == (0, 1)
        assert body["failures"] == [
            {"file": "orders_big.csv", "kind": "model_server_failed"}
        ]
        assert '{"error"' not in body["errors"][0]
        assert body["errors"][0].startswith("orders_big.csv: ")
        row = client.get("/api/documents").json()["documents"][0]
        assert row["indexing_status"] == "failed"
        assert row["error_kind"] == "model_server_failed"
        assert "status 500" not in row["last_error"]
        assert "ErrorDeviceLost" in caplog.text

    def test_retry_needs_the_missing_model_then_clears_the_error(self, home, client):
        path = home / "report.txt"
        path.write_text("Quarterly sales", encoding="utf-8")
        rag = self._rag_answering("internal model details")
        rag.index_document.return_value["embedder_missing"] = True
        with patch("gaia.rag.sdk.RAGSDK", return_value=rag):
            row = _upload(client, path).json()
            assert row["error_kind"] == "embedder_missing"
            retry = f"/api/documents/{row['id']}/reindex"
            response = client.post(retry)
            assert response.status_code == 409
            assert response.json()["detail"] == {
                "status": "embedder_missing",
                "message": row["last_error"],
            }
            rag.index_document.return_value = {"success": True, "num_chunks": 1}
            ready = client.post(retry).json()
            assert ready["indexing_status"] == "complete"
            assert ready["error_kind"] is None and ready["last_error"] is None

    def test_a_file_the_parser_rejects_keeps_its_own_reason(self, home, client):
        folder = home / "mixed"
        folder.mkdir()
        (folder / "broken.pdf").write_bytes(b"%PDF-1.4 truncated")
        rag = MagicMock()
        rag.index_document.return_value = {
            "success": False,
            "error": "Could not read PDF: broken.pdf",
            "pdf_status": "corrupted",
        }

        with (
            patch("gaia.rag.sdk.RAGSDK", return_value=rag),
            patch("gaia.rag.sdk.RAGConfig"),
        ):
            body = _index_folder(client, folder, None).json()

        assert body["failures"] == [{"file": "broken.pdf", "kind": "corrupted"}]
        row = client.get("/api/documents").json()["documents"][0]
        assert "Could not read PDF" in row["last_error"]


@pytest.mark.parametrize(
    "kind",
    [
        "model_server_down",
        "model_server_busy",
        "model_server_failed",
        "embedder_missing",
    ],
)
def test_a_file_dropped_while_the_model_server_is_out_waits_in_the_library(
    client, kind
):
    """The notice promises GAIA adds it later, so the file must stay (#8814)."""
    from gaia.ui._chat_helpers import ModelServerIndexError

    async def out(*_args, **_kwargs):
        raise ModelServerIndexError(
            "RAG indexing failed for lantern.md: HTTPConnectionPool(...) [Errno 61]",
            kind,
        )

    resp = _drop_while(client, out)

    assert resp.status_code == 200, resp.text
    doc = resp.json()
    assert doc["indexing_status"] == "failed"
    assert doc["error_kind"] == kind
    assert "HTTPConnectionPool" not in (doc["last_error"] or "")
    assert Path(doc["filepath"]).is_file()
    listed = client.get("/api/documents").json()["documents"]
    assert [(d["id"], d["error_kind"]) for d in listed] == [(doc["id"], kind)]


def test_a_waiting_file_is_indexed_once_the_model_server_is_back(client):
    from gaia.ui._chat_helpers import ModelServerIndexError

    async def down(*_args, **_kwargs):
        raise ModelServerIndexError("not reachable", "model_server_down")

    async def back(*_args, **_kwargs):
        return 4

    waiting = _drop_while(client, down).json()
    with patch("gaia.ui.server._index_document", back):
        resp = client.post(f"/api/documents/{waiting['id']}/reindex")

    assert resp.status_code == 200, resp.text
    doc = resp.json()
    assert (doc["indexing_status"], doc["chunk_count"]) == ("complete", 4)
    assert doc["error_kind"] is None


def test_dropping_the_same_file_again_while_down_keeps_one_row(client):
    from gaia.ui._chat_helpers import ModelServerIndexError

    async def down(*_args, **_kwargs):
        raise ModelServerIndexError("not reachable", "model_server_down")

    first = _drop_while(client, down).json()
    second = _drop_while(client, down).json()

    assert second["id"] == first["id"]
    assert len(client.get("/api/documents").json()["documents"]) == 1


class TestTildeFilePath:
    """``~/file`` is checked as the home path it opens, not as typed."""

    @pytest.fixture
    def tilde_home(self, home, monkeypatch):
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        return home

    def test_tilde_document_is_added(self, tilde_home, client):
        (tilde_home / "notes.md").write_text("# Notes")

        async def fake_index(_path):
            return 1

        with patch("gaia.ui.server._index_document", fake_index):
            resp = _upload(client, "~/notes.md")

        assert resp.status_code == 200, resp.text
        assert Path(resp.json()["filepath"]) == (tilde_home / "notes.md").resolve()

    @pytest.mark.parametrize("rel", [".ssh/id_rsa", "secrets.json"])
    def test_tilde_credential_file_is_refused(self, tilde_home, client, rel):
        secret = tilde_home / rel
        secret.parent.mkdir(parents=True, exist_ok=True)
        secret.write_text("SECRET")

        resp = _upload(client, f"~/{rel}")

        assert resp.status_code == 403
        assert "credentials" in resp.json()["detail"]
