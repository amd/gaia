# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""ChatAgent document indexing, retrieval and tool surface — no live server.

The RAG SDK's two external boundaries are replaced: the Lemonade client that
loads the embedder and computes embeddings (an autospec of the real class, so
every call is checked against the real signature), and the chat SDK that turns
retrieved chunks into an answer. Chunking, vector indexing and retrieval all run
for real.
"""

import hashlib
import os
import platform
import re
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, create_autospec, patch

import numpy as np
import pytest
from gaiapy.chat_agent import ChatAgent, ChatAgentConfig

from gaia.agents.tools.rag_tools import SUMMARY_MAX_TOKENS
from gaia.llm.lemonade_client import MODELS, LemonadeClient

EMBED_DIM = 64


def _embed(text: str) -> list:
    """Bag-of-words hash embedding: texts sharing words land close together."""
    vec = np.zeros(EMBED_DIM, dtype=np.float32)
    for word in re.findall(r"\w+", text.lower()):
        vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % EMBED_DIM] += 1.0
    if not vec.any():
        vec[0] = 1.0
    return (vec / np.linalg.norm(vec)).tolist()


def _fake_embeddings(input_texts, model=None, timeout=None):
    texts = [input_texts] if isinstance(input_texts, str) else input_texts
    return {"data": [{"index": i, "embedding": _embed(t)} for i, t in enumerate(texts)]}


@pytest.fixture(autouse=True)
def _restore_tool_registry():
    """A real agent rebinds the process-global tool registry; undo it."""
    from gaia.agents.base.tools import _TOOL_REGISTRY

    saved = dict(_TOOL_REGISTRY)
    yield
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(saved)


@pytest.fixture
def lemonade():
    client = create_autospec(LemonadeClient, instance=True)
    client.ensure_model_downloaded.return_value = True
    client.is_users_server.return_value = False  # GAIA's own server
    client.load_model.return_value = {"status": "success"}
    client.unload_model.return_value = {"status": "success"}
    client.embeddings.side_effect = _fake_embeddings
    return client


@pytest.fixture
def workdir(tmp_path):
    # The agent compares realpaths, and macOS tmp dirs sit behind a symlink.
    work = (tmp_path / "work").resolve()
    work.mkdir()
    return work


@pytest.fixture
def agent(tmp_path, workdir, lemonade, monkeypatch):
    # Memory probes the embedder at construction; it is not under test here.
    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    config = ChatAgentConfig(
        silent_mode=True, debug=False, max_steps=5, allowed_paths=[str(workdir)]
    )
    with (
        patch(
            "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready",
            return_value=True,
        ),
        patch("gaia.agents.base.agent.AgentSDK"),
        patch("gaia.rag.sdk.AgentSDK"),
        patch("gaia.llm.lemonade_client.LemonadeClient", return_value=lemonade),
    ):
        chat_agent = ChatAgent(config)
        chat_agent._rag_config.cache_dir = str(tmp_path / "rag_cache")
        rag = chat_agent.rag
        assert rag is not None, "RAG SDK failed to build — is pypdf installed?"
        rag.chat = MagicMock()
        rag.chat.send.return_value = MagicMock(text="mocked answer", stats={})
        yield chat_agent
        chat_agent.stop_watching()


def _index(agent, path) -> None:
    result = agent.rag.index_document(str(Path(path).resolve()))
    assert result["success"], f"Indexing {path} failed: {result.get('error')}"


def _llm_prompt(agent) -> str:
    return agent.rag.chat.send.call_args.args[0]


# ── Indexing ─────────────────────────────────────────────────────────────


SINGLE_FILES = {
    "text": (
        "test.txt",
        "This is a test document about machine learning.\n"
        "It contains information about AI.",
    ),
    "markdown": (
        "test.md",
        "# Test Document\n\nThis is a markdown file about neural networks.",
    ),
    "csv": ("test.csv", "Name,Age,City\nAlice,30,NYC\nBob,25,LA"),
    "json": ("test.json", '{"name": "Test", "description": "A test JSON document"}'),
    "python": (
        "test.py",
        "def authenticate(username, password):\n"
        '    """Authenticate user with credentials."""\n'
        "    return check_database(username, password)\n\n"
        "class UserAuth:\n"
        "    def __init__(self, db_connection):\n"
        "        self.db = db_connection\n",
    ),
    "javascript": (
        "test.js",
        "function fetchUserData(userId) {\n"
        "    return fetch(`/api/users/${userId}`).then(r => r.json());\n}\n\n"
        "class DataManager {\n    constructor() { this.cache = new Map(); }\n}\n",
    ),
}


@pytest.mark.parametrize("kind", list(SINGLE_FILES))
def test_index_document_by_type(agent, workdir, kind):
    name, content = SINGLE_FILES[kind]
    path = workdir / name
    path.write_text(content)

    _index(agent, path)

    assert str(path) in agent.rag.indexed_files
    assert agent.rag.chunks, "indexing produced no chunks"


def test_embedder_load_and_embed_requests_match_lemonade_contract(
    agent, workdir, lemonade
):
    """The embedder is registered with its checkpoint/recipe (a ``user.``
    model is not a Lemonade built-in), loaded scoped, and embedded by name."""
    path = workdir / "doc.txt"
    path.write_text("Lemonade serves the embedding model for retrieval.")

    _index(agent, path)

    model = agent.rag.config.embedding_model
    record = next((m for m in MODELS.values() if m.model_id == model), None)
    if record and model.startswith("user."):
        kwargs = lemonade.ensure_model_downloaded.call_args.kwargs
        assert lemonade.ensure_model_downloaded.call_args.args[0] == model
        assert kwargs["checkpoint"] == record.checkpoint
        assert kwargs["recipe"] == record.recipe
        assert kwargs["embedding"] == record.embedding
    lemonade.unload_model.assert_called_once_with(model, ignore_if_not_loaded=True)
    lemonade.load_model.assert_called_once_with(
        model, llamacpp_args="--ubatch-size 2048"
    )
    texts = lemonade.embeddings.call_args.args[0]
    assert isinstance(texts, list) and all(isinstance(t, str) for t in texts)
    assert lemonade.embeddings.call_args.kwargs["model"] == model


# ── Retrieval ────────────────────────────────────────────────────────────


def test_query_after_indexing_sends_retrieved_context_to_llm(agent, workdir):
    path = workdir / "ml.txt"
    path.write_text("This document is about machine learning and neural networks.")
    _index(agent, path)

    response = agent.rag.query("What is this document about?")

    assert response.text == "mocked answer"
    assert any("machine learning" in c for c in response.chunks)
    prompt = _llm_prompt(agent)
    assert "machine learning" in prompt
    assert "What is this document about?" in prompt


def test_query_code_file_retrieves_definition(agent, workdir):
    path = workdir / "auth.py"
    path.write_text(SINGLE_FILES["python"][1])
    _index(agent, path)

    response = agent.rag.query("Where is UserAuth defined?")

    assert any("class UserAuth" in c for c in response.chunks)
    assert "class UserAuth" in _llm_prompt(agent)
    assert response.query_metadata["source_files"] == ["auth.py"]


# ── Code and web projects ────────────────────────────────────────────────


@pytest.fixture
def sample_codebase(workdir):
    src = workdir / "src"
    src.mkdir()
    (src / "auth.py").write_text(
        "class UserAuth:\n"
        "    def authenticate(self, username, password):\n"
        "        # TODO: Add rate limiting\n"
        "        return self.check_credentials(username, password)\n"
    )
    (src / "api.js").write_text(
        "class APIClient {\n"
        "    async fetchUser(userId) {\n"
        "        // TODO: Add error handling\n"
        "        return fetch(`${this.baseUrl}/users/${userId}`);\n"
        "    }\n}\n"
    )
    (src / "config.yaml").write_text(
        "database:\n  host: localhost\n  port: 5432\n  name: myapp\n"
    )
    return src


@pytest.fixture
def sample_web_project(workdir):
    web = workdir / "web"
    web.mkdir()
    (web / "index.html").write_text(
        "<html><body><div class='container'><h1>Welcome</h1></div></body></html>"
    )
    (web / "styles.css").write_text(
        ".container { max-width: 1200px; }\n"
        ".button:hover { background-color: #0056b3; transform: scale(1.05); }\n"
    )
    (web / "UserCard.vue").write_text(
        "<template><div class='user-card'><h2>{{ user.name }}</h2></div></template>\n"
        "<script>\nexport default { props: ['user'] }\n</script>\n"
    )
    (web / "Button.jsx").write_text(
        "export function Button({ onClick, children }) {\n"
        "  return <button className='btn' onClick={onClick}>{children}</button>;\n}\n"
    )
    (web / "variables.scss").write_text(
        "$primary-color: #007bff;\n.btn-primary { background-color: $primary-color; }\n"
    )
    return web


def test_index_multiple_code_files(agent, sample_codebase):
    for path in sample_codebase.iterdir():
        _index(agent, path)

    assert agent.rag.indexed_files == {str(p) for p in sample_codebase.iterdir()}


def test_query_across_codebase_spans_files(agent, sample_codebase):
    for path in sample_codebase.iterdir():
        _index(agent, path)

    response = agent.rag.query("Find TODO comments")

    sources = set(response.query_metadata["source_files"])
    assert {"auth.py", "api.js"} <= sources
    prompt = _llm_prompt(agent)
    assert "TODO: Add rate limiting" in prompt
    assert "TODO: Add error handling" in prompt


def test_index_web_files(agent, sample_web_project):
    for path in sample_web_project.iterdir():
        _index(agent, path)

    assert len(agent.rag.indexed_files) == 5


@pytest.mark.parametrize(
    "filename,question,expected",
    [
        ("styles.css", "Find CSS classes with hover effects", ".button:hover"),
        ("UserCard.vue", "What props does this component use?", "props: ['user']"),
        ("Button.jsx", "What does the Button component do?", "export function Button"),
        ("variables.scss", "What is the primary color?", "$primary-color: #007bff"),
    ],
    ids=["css", "vue", "react", "scss"],
)
def test_query_web_file(agent, sample_web_project, filename, question, expected):
    _index(agent, sample_web_project / filename)

    response = agent.rag.query(question)

    assert any(expected in c for c in response.chunks)
    assert expected in _llm_prompt(agent)


def test_query_across_web_project_finds_buttons(agent, sample_web_project):
    for path in sample_web_project.iterdir():
        _index(agent, path)

    response = agent.rag.query("Find all references to button")

    sources = set(response.query_metadata["source_files"])
    assert "Button.jsx" in sources
    assert len(sources) > 1


def test_file_type_detection(agent):
    for ext in (".py", ".js", ".ts", ".java", ".go", ".rs", ".css", ".html"):
        assert agent.rag._get_file_type(f"test{ext}") == ext
    for ext in (".vue", ".jsx", ".scss"):
        assert agent.rag._get_file_type(f"Test{ext.upper()}") == ext
    assert agent.rag._get_file_type("Makefile") == ".unknown"


# ── Summarization ────────────────────────────────────────────────────────


def test_summarize_document_sends_full_text_to_llm(agent, workdir):
    from gaia.agents.base.tools import _TOOL_REGISTRY

    path = workdir / "small.txt"
    path.write_text("This is a short document about testing release pipelines.")
    _index(agent, path)
    agent.rag.chat.send.return_value = MagicMock(text="A summary.", stats={})

    result = _TOOL_REGISTRY["summarize_document"]["function"](file_path=str(path))

    assert result["status"] == "success", result
    assert result["summary"] == "A summary."
    prompt = _llm_prompt(agent)
    assert "testing release pipelines" in prompt
    assert agent.rag.chat.send.call_args.kwargs == {
        "no_history": True,
        "max_tokens": SUMMARY_MAX_TOKENS,
    }


# ── Search keys and tool surface ─────────────────────────────────────────


@pytest.mark.parametrize(
    "query",
    [
        "What is machine learning?",
        "How to train a neural network?",
        "When was AI invented?",
    ],
)
def test_search_keys_keep_query_and_add_keywords(agent, query):
    keys = agent._generate_search_keys(query)

    assert keys[0] == query
    assert len(keys) > 1
    assert all(k.strip() for k in keys)


def test_rag_tools_registered(agent):
    names = {t["name"] for t in agent.get_tools()}
    expected = {
        "query_documents",
        "query_specific_file",
        "search_file_content",
        "evaluate_retrieval",
        "index_document",
        "list_indexed_documents",
        "rag_status",
        "summarize_document",
    }
    assert expected <= names, f"missing: {expected - names}"


def test_file_and_shell_tools_registered(agent):
    names = {t["name"] for t in agent.get_tools()}
    assert "add_watch_directory" in names
    assert "run_shell_command" in names


def test_shell_command_lists_allowed_directory(agent, workdir):
    from gaia.agents.base.tools import _TOOL_REGISTRY

    (workdir / "marker.txt").write_text("x")
    command = "dir" if platform.system() == "Windows" else "ls"

    result = _TOOL_REGISTRY["run_shell_command"]["function"](
        command=command, working_directory=str(workdir)
    )

    assert result["status"] == "success", result
    assert "marker.txt" in result["stdout"], result


def _write_office_document(path, text, extension):
    extension = extension.lower()
    if extension == ".docx":
        from docx import Document

        document = Document()
        document.add_paragraph(text)
        document.save(path)
    elif extension == ".pptx":
        from pptx import Presentation

        document = Presentation()
        slide = document.slides.add_slide(document.slide_layouts[5])
        slide.shapes.title.text = text
        document.save(path)
    elif extension == ".xlsx":
        from openpyxl import Workbook

        document = Workbook()
        document.active["A1"] = text
        document.save(path)
        document.close()
    else:
        path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    "extension", [".docx", ".pptx", ".xlsx", ".DOCX", ".PPTX", ".XLSX", ".txt"]
)
def test_watched_documents_reindex_after_save(agent, workdir, extension):
    path = workdir / f"report{extension}"
    _write_office_document(path, "The current project code is ALPHA.", extension)
    agent.reindex_file(str(path))
    assert any("ALPHA" in chunk for chunk in agent.rag.chunks)

    reindexed = threading.Event()
    reindex = agent.rag.reindex_document

    def record_reindex(filename):
        result = reindex(filename)
        reindexed.set()
        return result

    with patch.object(agent.rag, "reindex_document", side_effect=record_reindex):
        agent._watch_directory(str(workdir))
        _write_office_document(path, "The current project code is BRAVO.", extension)
        assert reindexed.wait(10), f"Saving {extension} was not reindexed"
        assert agent.file_handlers[0].wait_idle(timeout=30)

    assert any("BRAVO" in chunk for chunk in agent.rag.chunks)
    assert not any("ALPHA" in chunk for chunk in agent.rag.chunks)
    assert str(path) in agent.indexed_files


def test_successful_reindex_clears_document_restore_failure(agent, workdir):
    path = workdir / "restored.txt"
    path.write_text("Recovered document contents.", encoding="utf-8")
    agent.attached_documents = [str(path)]
    agent._document_restore_failures[str(path)] = "previous embedding failure"

    agent.reindex_file(str(path))

    assert str(path) in agent.indexed_files
    assert str(path) not in agent._document_restore_failures
    assert "Document restore failed" not in agent._indexed_documents_line()


def test_restore_failure_context_snapshots_while_background_update_runs(agent):
    snapshot_started = threading.Event()
    release_snapshot = threading.Event()
    writer_attempted = threading.Event()
    writer_finished = threading.Event()
    context = {}

    class BlockingFailures(dict):
        def copy(self):
            snapshot_started.set()
            assert release_snapshot.wait(timeout=2)
            return super().copy()

    class ObservedLock:
        def __init__(self):
            self._lock = threading.Lock()

        def __enter__(self):
            if threading.current_thread().name == "restore-failure-writer":
                writer_attempted.set()
            self._lock.acquire()

        def __exit__(self, *_args):
            self._lock.release()

    agent._document_restore_failures = BlockingFailures(
        {"/docs/old.pdf": "previous restore failure"}
    )
    agent._restore_failure_lock = ObservedLock()
    reader = threading.Thread(
        target=lambda: context.setdefault("line", agent._indexed_documents_line())
    )
    reader.start()
    assert snapshot_started.wait(timeout=2)

    def record_failure():
        agent._record_document_restore_failure("/docs/new.pdf", "index failed")
        writer_finished.set()

    writer = threading.Thread(target=record_failure, name="restore-failure-writer")
    writer.start()
    try:
        assert writer_attempted.wait(timeout=2)
        assert not writer_finished.wait(timeout=0.1)
    finally:
        release_snapshot.set()
        reader.join(timeout=2)
        writer.join(timeout=2)

    assert not reader.is_alive()
    assert not writer.is_alive()
    assert "old.pdf" in context["line"]
    assert "new.pdf" not in context["line"]
    assert agent._document_restore_failures["/docs/new.pdf"] == "index failed"


def test_watcher_start_failure_is_removed_and_named(agent, workdir, monkeypatch):
    class BrokenObserver:
        def schedule(self, *_args, **_kwargs):
            raise OSError("watcher unavailable")

        def start(self):
            raise AssertionError("observer should not start after schedule failed")

    monkeypatch.setattr("gaiapy.chat_agent.check_watchdog_available", lambda: True)
    monkeypatch.setattr("gaiapy.chat_agent.Observer", BrokenObserver)
    agent.watch_directories = [str(workdir)]

    agent._start_watching()

    assert agent.watch_directories == []
    assert agent._watch_failures[str(workdir)] == "OSError: watcher unavailable"
    assert "Directory watching failed" in agent.get_memory_dynamic_context()

    class WorkingObserver:
        def schedule(self, *_args, **_kwargs):
            pass

        def start(self):
            pass

        def stop(self):
            pass

        def join(self):
            pass

    monkeypatch.setattr("gaiapy.chat_agent.Observer", WorkingObserver)
    assert agent._watch_directory(str(workdir)) is True
    assert str(workdir) not in agent._watch_failures
    agent.stop_watching()


@pytest.mark.parametrize("extension", [".docx", ".pptx", ".xlsx"])
def test_watched_office_owner_files_are_ignored(agent, workdir, extension):
    owner = workdir / f"~$report{extension}"
    with patch.object(
        agent.rag, "reindex_document", wraps=agent.rag.reindex_document
    ) as reindex:
        agent._watch_directory(str(workdir))
        handler = agent.file_handlers[0]
        _write_office_document(owner, "Owner file", extension)
        assert not handler._should_process(str(owner))
        assert not handler._should_process(str(owner.with_suffix(extension.upper())))
        assert handler.wait_idle(timeout=30)
        reindex.assert_not_called()


def test_watched_office_save_by_rename_ignores_temporary_files(agent, workdir):
    path = workdir / "report.docx"
    _write_office_document(path, "The project code is ALPHA.", ".docx")
    agent.reindex_file(str(path))

    removed = threading.Event()
    reindexed = threading.Event()
    remove = agent.rag.remove_document
    reindex = agent.rag.reindex_document

    def record_remove(filename):
        result = remove(filename)
        removed.set()
        return result

    def record_reindex(filename):
        result = reindex(filename)
        reindexed.set()
        return result

    with (
        patch.object(agent.rag, "remove_document", side_effect=record_remove),
        patch.object(
            agent.rag, "reindex_document", side_effect=record_reindex
        ) as indexed,
    ):
        agent._watch_directory(str(workdir))
        path.rename(workdir / "~WRL0001.tmp")
        assert removed.wait(10), "Moving the document away did not remove it"
        assert agent.file_handlers[0].wait_idle(timeout=30)
        indexed.assert_not_called()

        replacement = workdir / "~WRD0002.tmp"
        _write_office_document(replacement, "The project code is BRAVO.", ".docx")
        replacement.rename(path)
        assert reindexed.wait(10), "The replacement document was not indexed"
        assert agent.file_handlers[0].wait_idle(timeout=30)
        assert all(call.args[0] == str(path) for call in indexed.call_args_list)

    assert any("BRAVO" in chunk for chunk in agent.rag.chunks)
    assert not any("ALPHA" in chunk for chunk in agent.rag.chunks)


def test_watched_document_saved_over_by_rename_stays_indexed(agent, workdir):
    path = workdir / "report.docx"
    _write_office_document(path, "The project code is ALPHA.", ".docx")
    agent.reindex_file(str(path))

    reindexed = threading.Event()
    reindex = agent.rag.reindex_document

    def record_reindex(filename):
        result = reindex(filename)
        reindexed.set()
        return result

    with patch.object(agent.rag, "reindex_document", side_effect=record_reindex):
        agent._watch_directory(str(workdir))
        time.sleep(0.5)  # FSEvents drops events from before its stream starts
        staged = workdir / "~WRL0001.tmp"
        _write_office_document(staged, "The project code is BRAVO.", ".docx")
        os.replace(staged, path)
        assert reindexed.wait(10), "The saved document was not reindexed"
        time.sleep(1.0)  # macOS follows the move with a delete of the old file
        assert agent.file_handlers[0].wait_idle(timeout=30)

    assert str(path) in agent.indexed_files
    assert any("BRAVO" in chunk for chunk in agent.rag.chunks)
    assert not any("ALPHA" in chunk for chunk in agent.rag.chunks)


def test_system_info_reports_free_disk_space_as_macos_counts_it(agent, monkeypatch):
    # macOS's "/" is the sealed system volume: 12.6 GB used of a 245 GB
    # container whose free space, 5.3 GB, every volume shares.
    from collections import namedtuple

    import psutil

    from gaia.agents.base.tools import _TOOL_REGISTRY

    usage = namedtuple("usage", "total used free percent")(
        245_100_000_000, 12_600_000_000, 5_300_000_000, 70.3
    )
    monkeypatch.setattr(psutil, "disk_usage", lambda path: usage)

    info = _TOOL_REGISTRY["get_system_info"]["function"]()

    assert info["disk_free_gb"] == 5.3
    assert info["disk_used_pct"] == 97.8


def test_system_info_names_available_gpu_and_npu(agent, lemonade):
    from gaia.agents.base.tools import _TOOL_REGISTRY

    lemonade.get_system_info.return_value = {
        "devices": {
            "amd_gpu": [{"name": "Radeon 860M", "available": True}],
            "amd_npu": {"name": "Ryzen AI NPU", "available": True},
            "nvidia_gpu": {"name": "Unavailable GPU", "available": False},
        }
    }
    info = _TOOL_REGISTRY["get_system_info"]["function"]()

    assert info["cpu_model"]
    assert "GPU/NPU" not in info.get("note", ""), info.get("note")
    assert info["gpu_devices"] == ["Radeon 860M"]
    assert info["npu_devices"] == ["Ryzen AI NPU"]


def test_system_info_uses_configured_model_server(agent, lemonade):
    from gaia.agents.base.tools import _TOOL_REGISTRY

    agent._base_url = "http://127.0.0.1:8111/api/v1"
    lemonade.get_system_info.return_value = {"devices": {}}

    with patch(
        "gaia.llm.lemonade_client.LemonadeClient", return_value=lemonade
    ) as client:
        _TOOL_REGISTRY["get_system_info"]["function"]()

    assert client.call_args.kwargs["base_url"] == agent._base_url


def test_system_info_reports_the_cpu_name_not_the_family_id(
    agent, lemonade, monkeypatch
):
    from gaia.agents.base.tools import _TOOL_REGISTRY

    monkeypatch.setattr(
        "gaiapy.chat_agent.get_processor_name", lambda: "AMD Ryzen AI 9 HX 370"
    )
    monkeypatch.setattr(platform, "processor", lambda: "AMD64 Family 25 Model 116")
    lemonade.get_system_info.return_value = {"devices": {}}

    info = _TOOL_REGISTRY["get_system_info"]["function"]()

    assert info["cpu_model"] == "AMD Ryzen AI 9 HX 370"


@pytest.mark.parametrize(
    "system,cpu_model", [("Linux", "aarch64"), ("Windows", None), ("Darwin", None)]
)
def test_system_info_with_no_cpu_name_falls_back_only_on_linux(
    agent, lemonade, monkeypatch, system, cpu_model
):
    from gaia.agents.base.tools import _TOOL_REGISTRY

    monkeypatch.setattr("gaiapy.chat_agent.get_processor_name", lambda: "")
    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(platform, "processor", lambda: "aarch64")
    lemonade.get_system_info.return_value = {"devices": {}}

    info = _TOOL_REGISTRY["get_system_info"]["function"]()

    assert info.get("cpu_model") == cpu_model
    assert ("CPU model could not be read." in info.get("note", "")) == (
        cpu_model is None
    )


def test_system_info_distinguishes_missing_device_list_from_server_failure(
    agent, lemonade
):
    from gaia.agents.base.tools import _TOOL_REGISTRY

    lemonade.get_system_info.return_value = {}
    info = _TOOL_REGISTRY["get_system_info"]["function"]()

    assert info["gpu_devices"] == []
    assert "not reported" in info["note"]
    assert "unavailable" not in info["note"]


def test_system_info_marks_devices_unknown_when_server_is_down(agent, lemonade, caplog):
    from gaia.agents.base.tools import _TOOL_REGISTRY

    lemonade.get_system_info.side_effect = ConnectionError("server offline")
    info = _TOOL_REGISTRY["get_system_info"]["function"]()

    assert info["gpu_devices"] == []
    assert info["npu_devices"] == []
    assert "could not be read" in info["note"]
    assert "server offline" in caplog.text
