# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A missing embedding model is downloaded at startup, not left off (#2831).

From a cold state (Lemonade running, the embedder never pulled) memory used to
start disabled for the whole session. It now pulls the embedder itself and
starts on; when the pull fails, the session reports the pull error and says a
restart retries it. Every test mocks Lemonade.
"""

import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from gaia.agents.base.memory import (
    MEMORY_UNAVAILABLE_MODEL_NOT_PULLED,
    MEMORY_UNAVAILABLE_SERVICE_UNREACHABLE,
    MemoryMixin,
)
from gaia.llm.lemonade_client import (
    DEFAULT_EMBEDDING_CHECKPOINT,
    DEFAULT_EMBEDDING_MODEL,
    ModelDownloadCancelledError,
)
from gaia.llm.retry import (
    current_cancel_check,
    current_retry_listener,
    model_retry_notices,
)

NOT_FOUND = RuntimeError(
    "Embedding failed: Error generating embeddings: Request failed with status "
    '404: {"error":{"code":"model_not_found","message":"Model '
    f"'{DEFAULT_EMBEDDING_MODEL}' was not found.\"}}}}"
)
VECTOR = [np.ones(768, dtype=np.float32).tolist()]


class _Host(MemoryMixin):
    pass


@contextmanager
def _lemonade(embed_side_effect, pulled=True, pull_error=None):
    """Mock the embedder and the Lemonade client the pull goes through.

    ``pull_error`` is sent as the pull stream's error event before it returns.
    Yields the ``LemonadeClient`` class mock, so a test can read the pull call.
    """

    def ensure_model_downloaded(name, on_progress=None, **kwargs):
        if pull_error is not None:
            on_progress({"event": "error", "error": pull_error})
        return pulled

    embedder = MagicMock()
    embedder.embed.side_effect = embed_side_effect
    with (
        patch.object(MemoryMixin, "_get_embedder", return_value=embedder),
        patch.object(MemoryMixin, "_get_embedding_cache") as cache,
        patch.object(MemoryMixin, "_backfill_embeddings", return_value=0),
        patch.object(MemoryMixin, "_rebuild_vector_index", return_value=None),
        patch.object(MemoryMixin, "_rebuild_proc_vector_index", return_value=None),
        patch(
            "gaia.agents.base.memory._system_context_is_enabled",
            return_value=False,
        ),
        patch("gaia.llm.lemonade_client.LemonadeClient") as client_cls,
    ):
        cache.return_value.get.return_value = None
        client_cls.return_value.ensure_model_downloaded.side_effect = (
            ensure_model_downloaded
        )
        yield client_cls


@pytest.fixture(autouse=True)
def _memory_on(monkeypatch):
    monkeypatch.delenv("GAIA_MEMORY_DISABLED", raising=False)


def _start(tmp_path, **kwargs):
    host = _Host()
    host.init_memory(db_path=tmp_path / "memory.db", **kwargs)
    return host


def test_a_missing_default_embedder_is_pulled_and_memory_starts(tmp_path):
    with _lemonade([NOT_FOUND, VECTOR]) as client_cls:
        host = _start(tmp_path)
    try:
        assert host.memory_store is not None
        assert host.memory_unavailable_message() is None
        pull = client_cls.return_value.ensure_model_downloaded
        pull.assert_called_once()
        # A user. model registers on its first pull: name-only 500s on Lemonade.
        args, kwargs = pull.call_args
        assert args == (DEFAULT_EMBEDDING_MODEL,)
        assert kwargs["checkpoint"] == DEFAULT_EMBEDDING_CHECKPOINT
        assert kwargs["recipe"] == "llamacpp"
        assert kwargs["embedding"] is True
    finally:
        host.memory_store.close()


def test_a_failed_pull_reports_its_reason_and_a_restart_retries(tmp_path):
    with _lemonade([NOT_FOUND], pulled=False, pull_error="disk full"):
        host = _start(tmp_path)
    assert host.memory_store is None
    assert host._memory_unavailable_reason == MEMORY_UNAVAILABLE_MODEL_NOT_PULLED
    message = host.memory_unavailable_message()
    assert DEFAULT_EMBEDDING_MODEL in message
    assert "downloading it failed: disk full" in message
    assert "Restart the agent to retry the download" in message
    assert "gaia " not in message
    assert "https://amd-gaia.ai/docs/reference/troubleshooting" in message


def test_a_pull_that_raises_is_still_reported_as_not_pulled(tmp_path):
    with _lemonade([NOT_FOUND]) as client_cls:
        client_cls.side_effect = ConnectionError("reset by peer")
        host = _start(tmp_path)
    assert host._memory_unavailable_reason == MEMORY_UNAVAILABLE_MODEL_NOT_PULLED
    assert "downloading it failed: reset by peer" in host.memory_unavailable_message()


def test_a_built_in_embedder_is_pulled_by_name_only(tmp_path):
    # Sending a recipe for a built-in makes Lemonade 400 the pull (#1655).
    with _lemonade([NOT_FOUND, VECTOR]) as client_cls:
        host = _start(tmp_path, embedding_model="embed-gemma-300m-FLM")
    try:
        pull = client_cls.return_value.ensure_model_downloaded
        args, kwargs = pull.call_args
        assert args == ("embed-gemma-300m-FLM",)
        assert set(kwargs) == {"show_progress", "on_progress"}
    finally:
        host.memory_store.close()


def test_an_unprefixed_registry_id_registers_under_its_user_name(tmp_path):
    with _lemonade([NOT_FOUND, VECTOR]) as client_cls:
        host = _start(tmp_path, embedding_model="embeddinggemma-300m-GGUF")
    try:
        args, kwargs = client_cls.return_value.ensure_model_downloaded.call_args
        assert args == (DEFAULT_EMBEDDING_MODEL,)
        assert kwargs["checkpoint"] == DEFAULT_EMBEDDING_CHECKPOINT
    finally:
        host.memory_store.close()


def test_the_download_is_announced_and_progress_reaches_the_console(tmp_path):
    host = _Host()
    host.console = MagicMock()

    def downloading(name, on_progress=None, **_kwargs):
        for percent in (0, 3, 5, 9, 10, 100):
            on_progress({"event": "progress", "percent": percent})
        return True

    with _lemonade([NOT_FOUND, VECTOR]) as client_cls:
        client_cls.return_value.ensure_model_downloaded.side_effect = downloading
        host.init_memory(db_path=tmp_path / "memory.db")
    try:
        notice = host.console.print_info.call_args_list[0].args[0]
        assert f"Downloading the embedding model '{DEFAULT_EMBEDDING_MODEL}'" in notice
        assert [
            call.args[0] for call in host.console.report_progress.call_args_list
        ] == [
            f"Downloading the embedding model '{DEFAULT_EMBEDDING_MODEL}' for memory: 0%",
            f"Downloading the embedding model '{DEFAULT_EMBEDDING_MODEL}' for memory: 5%",
            f"Downloading the embedding model '{DEFAULT_EMBEDDING_MODEL}' for memory: 10%",
            f"Downloading the embedding model '{DEFAULT_EMBEDDING_MODEL}' for memory: 100%",
        ]
    finally:
        host.memory_store.close()


def test_a_download_preserves_the_existing_retry_listener(tmp_path):
    host = _Host()
    host.console = MagicMock()
    listener = MagicMock()
    seen = []

    def downloading(*_args, **_kwargs):
        seen.append(current_retry_listener())
        return True

    with _lemonade([NOT_FOUND, VECTOR]) as client_cls:
        client_cls.return_value.ensure_model_downloaded.side_effect = downloading
        with model_retry_notices(listener):
            host.init_memory(db_path=tmp_path / "memory.db")

    assert seen == [listener]
    host.memory_store.close()


def test_a_cancelled_pull_leaves_memory_off_and_reports_the_reason(tmp_path):
    host = _Host()
    host.console = MagicMock()
    host.console.cancelled = threading.Event()
    host.console.cancelled.set()

    def cancelled(*_args, **_kwargs):
        cancel_check = current_cancel_check()
        assert cancel_check is not None and cancel_check()
        raise ModelDownloadCancelledError("Download stopped at your request.")

    with _lemonade([NOT_FOUND]) as client_cls:
        client_cls.return_value.ensure_model_downloaded.side_effect = cancelled
        host.init_memory(db_path=tmp_path / "memory.db")

    assert host.memory_store is None
    assert host._memory_unavailable_reason == MEMORY_UNAVAILABLE_MODEL_NOT_PULLED
    assert "was cancelled" in host.memory_unavailable_message()
    assert (
        "Restart the agent to retry the download" in host.memory_unavailable_message()
    )
    assert (
        host.console.print_info.call_args_list[-1]
        .args[0]
        .startswith("Embedding download cancelled")
    )


def test_a_pull_that_does_not_fix_the_probe_still_reports_not_pulled(tmp_path):
    with _lemonade([NOT_FOUND, NOT_FOUND]) as client_cls:
        host = _start(tmp_path)
    client_cls.return_value.ensure_model_downloaded.assert_called_once()
    assert host.memory_store is None
    assert host._memory_unavailable_reason == MEMORY_UNAVAILABLE_MODEL_NOT_PULLED
    assert "has not been pulled" in host.memory_unavailable_message()


def test_an_unregistered_custom_embedder_is_not_pulled(tmp_path):
    with _lemonade([NOT_FOUND]) as client_cls:
        host = _start(tmp_path, embedding_model="user.someone-elses-embed-GGUF")
    client_cls.return_value.ensure_model_downloaded.assert_not_called()
    assert host._memory_unavailable_reason == MEMORY_UNAVAILABLE_MODEL_NOT_PULLED
    message = host.memory_unavailable_message()
    assert "not in GAIA's model registry" in message
    assert (
        "Download 'user.someone-elses-embed-GGUF' in Lemonade's model manager"
        in message
    )


def test_an_unreachable_server_is_not_sent_a_pull(tmp_path):
    with _lemonade([ConnectionError("Connection refused")]) as client_cls:
        host = _start(tmp_path)
    client_cls.return_value.ensure_model_downloaded.assert_not_called()
    assert host._memory_unavailable_reason == MEMORY_UNAVAILABLE_SERVICE_UNREACHABLE


def _bare_host(reason, **attrs):
    host = _Host()
    host._memory_store = None
    host._memory_unavailable_reason = reason
    host._embedding_model = "embed-model"
    for name, value in attrs.items():
        setattr(host, name, value)
    return host


def test_failed_pull_reports_structured_parts_for_translation(tmp_path):
    with _lemonade([NOT_FOUND], pulled=False, pull_error="disk full"):
        host = _start(tmp_path)
    message, key, params = host.memory_unavailable_parts()
    assert message == host.memory_unavailable_message()
    assert key == "chat.memoryNotPulledRetry"
    assert params == {
        "model": DEFAULT_EMBEDDING_MODEL,
        "detailSuffix": (
            f" (Embedding model '{DEFAULT_EMBEDDING_MODEL}' was not found, "
            "and downloading it failed: disk full)"
        ),
        "url": "https://amd-gaia.ai/docs/reference/troubleshooting",
    }


def test_load_failed_reports_structured_parts():
    from gaia.agents.base.memory import MEMORY_UNAVAILABLE_MODEL_LOAD_FAILED

    host = _bare_host(MEMORY_UNAVAILABLE_MODEL_LOAD_FAILED)
    message, key, params = host.memory_unavailable_parts()
    assert message == host.memory_unavailable_message()
    assert "would not load" in message
    assert key == "chat.memoryLoadFailed"
    assert params == {"model": "embed-model"}


def test_unreachable_reports_structured_parts():
    from gaia.agents.base.memory import MEMORY_UNAVAILABLE_SERVICE_UNREACHABLE

    host = _bare_host(
        MEMORY_UNAVAILABLE_SERVICE_UNREACHABLE, _memory_unavailable_detail="timed out"
    )
    with patch("gaia.agents.base.memory.configured_lemonade_url", return_value=None):
        message, key, params = host.memory_unavailable_parts()
        assert message == host.memory_unavailable_message()
    assert key == "chat.memoryUnreachable"
    assert params == {"detailSuffix": " (timed out)"}

    with (
        patch(
            "gaia.agents.base.memory.configured_lemonade_url",
            return_value="http://myserver:1234",
        ),
        patch("gaia.agents.base.memory._endpoint_label", return_value="myserver:1234"),
    ):
        message, key, params = host.memory_unavailable_parts()
    assert key == "chat.memoryUnreachableAt"
    assert params == {"label": "myserver:1234", "detailSuffix": " (timed out)"}
    assert "myserver:1234" in message

    with (
        patch(
            "gaia.agents.base.memory.configured_lemonade_url",
            return_value="http://myserver:1234",
        ),
        patch("gaia.agents.base.memory._endpoint_label", return_value=None),
    ):
        _message, key, params = host.memory_unavailable_parts()
    assert key == "chat.memoryUnreachableConfigured"
    assert params == {"detailSuffix": " (timed out)"}


def _en_memory_templates():
    import json
    import re

    text = (
        Path(__file__).resolve().parents[1].parent
        / "src/gaia/apps/webui/src/i18n/locales/en.ts"
    ).read_text(encoding="utf-8")
    return {
        key: json.loads(f'"{raw}"')
        for key, raw in re.findall(
            r"'(chat\.memory[A-Za-z]+)':\s*\"((?:[^\"\\]|\\.)*)\"", text
        )
    }


def _render(template, params):
    import re

    return re.sub(r"\{(\w+)\}", lambda m: params[m.group(1)], template)


def test_the_english_warning_templates_render_the_backend_sentences(tmp_path):
    """The en locale copies carry backend prose; a drift on either side fails here."""
    templates = _en_memory_templates()
    checked = []

    def check(parts):
        message, key, params = parts
        assert _render(templates[key], params) == message
        checked.append(key)

    with _lemonade([NOT_FOUND], pulled=False, pull_error="disk full"):
        host = _start(tmp_path)
    check(host.memory_unavailable_parts())

    from gaia.agents.base.memory import (
        MEMORY_UNAVAILABLE_MODEL_LOAD_FAILED,
        MEMORY_UNAVAILABLE_MODEL_NOT_PULLED,
        MEMORY_UNAVAILABLE_SERVICE_UNREACHABLE,
    )

    # The not-registered embedder takes the download-it-yourself remedy.
    host = _bare_host(MEMORY_UNAVAILABLE_MODEL_NOT_PULLED)
    check(host.memory_unavailable_parts())

    check(_bare_host(MEMORY_UNAVAILABLE_MODEL_LOAD_FAILED).memory_unavailable_parts())

    host = _bare_host(
        MEMORY_UNAVAILABLE_SERVICE_UNREACHABLE, _memory_unavailable_detail="timed out"
    )
    with patch("gaia.agents.base.memory.configured_lemonade_url", return_value=None):
        check(host.memory_unavailable_parts())
    with (
        patch(
            "gaia.agents.base.memory.configured_lemonade_url",
            return_value="http://myserver:1234",
        ),
        patch("gaia.agents.base.memory._endpoint_label", return_value="myserver:1234"),
    ):
        check(host.memory_unavailable_parts())
    with (
        patch(
            "gaia.agents.base.memory.configured_lemonade_url",
            return_value="http://myserver:1234",
        ),
        patch("gaia.agents.base.memory._endpoint_label", return_value=None),
    ):
        check(host.memory_unavailable_parts())

    assert checked == [
        "chat.memoryNotPulledRetry",
        "chat.memoryNotPulledDownload",
        "chat.memoryLoadFailed",
        "chat.memoryUnreachable",
        "chat.memoryUnreachableAt",
        "chat.memoryUnreachableConfigured",
    ]
