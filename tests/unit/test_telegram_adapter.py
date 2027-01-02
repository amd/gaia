import asyncio
import inspect
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest

sys.path.insert(0, os.path.abspath("src"))

from gaia.llm.lemonade_client import InsufficientMemoryError
from gaia.messaging import telegram as telegram_module
from gaia.messaging.telegram import (
    DOWNLOAD_FAILED_REPLY,
    FILE_TOO_BIG_REPLY,
    FINAL_CONTENT_WARNING,
    FINAL_DELIVERY_WARNING,
    TELEGRAM_MESSAGE_LIMIT,
    UNAUTHORIZED_REPLY,
    TelegramAdapter,
)
from gaia.messaging.telegram_api import (
    TelegramAPIError,
    TelegramBotAPI,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramTimedOut,
    TelegramUpdate,
)


def test_run_telegram_scaffold_returns_adapter(mock_home, monkeypatch):
    from gaia.messaging.telegram import run_telegram

    # GAIA_TEST_MODE stops real polling; mock_home keeps the background pid/log
    # files out of the developer's real ~/.gaia (see test_telegram_background).
    monkeypatch.setenv("GAIA_TEST_MODE", "1")

    adapter = run_telegram(
        token="fake-token-123", allowed_users={12345}, background=True
    )
    assert adapter.token == "fake-token-123"
    assert 12345 in adapter.allowed_users
    # Test mode returns before any HTTP client exists, so none can leak.
    assert adapter.api is None


@pytest.mark.asyncio
async def test_unknown_user_is_refused_before_session_creation(monkeypatch, caplog):
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    reply_text = AsyncMock()
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=99999),
        message=SimpleNamespace(chat_type="private", reply_text=reply_text),
    )

    def fail_if_session_created(user_id):
        raise AssertionError(f"session created for unauthorized user {user_id}")

    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session", fail_if_session_created
    )

    with caplog.at_level(logging.WARNING, logger="gaia.messaging.telegram"):
        await adapter._handle_message(update, None)

    reply_text.assert_awaited_once_with(UNAUTHORIZED_REPLY)
    assert "Refused Telegram message from unauthorized user 99999" in caplog.text


@pytest.mark.asyncio
async def test_unknown_user_is_refused_by_start_command(caplog):
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    reply_text = AsyncMock()
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=99999),
        message=SimpleNamespace(chat_type="private", reply_text=reply_text),
    )

    with caplog.at_level(logging.WARNING, logger="gaia.messaging.telegram"):
        await adapter._handle_start(update, None)

    reply_text.assert_awaited_once_with(UNAUTHORIZED_REPLY)
    assert "Refused Telegram message from unauthorized user 99999" in caplog.text


@pytest.mark.asyncio
async def test_allowed_user_gets_start_greeting():
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    reply_text = AsyncMock()
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=12345),
        message=SimpleNamespace(chat_type="private", reply_text=reply_text),
    )

    await adapter._handle_start(update, None)

    assert reply_text.await_args.args[0].startswith("Hello! I'm Gaia.")


def test_every_dispatched_handler_enforces_the_allowlist():
    """Every handler ``_dispatch`` can route an update to must be guarded."""
    source = inspect.getsource(TelegramAdapter._dispatch)
    handlers = set(re.findall(r"self\.(_handle_\w+)\(", source))
    assert handlers, "no Telegram handlers are dispatched"
    unguarded = [
        name
        for name in sorted(handlers)
        if not getattr(
            getattr(TelegramAdapter, name), "__gaia_allowlist_guarded__", False
        )
    ]
    assert not unguarded, f"dispatched handlers missing @require_allowed: {unguarded}"


@pytest.mark.asyncio
async def test_allowed_user_streams_accumulated_response(monkeypatch):
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    streamed_reply = AsyncMock()
    reply_text = AsyncMock(return_value=streamed_reply)
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=12345),
        message=SimpleNamespace(
            chat_type="private",
            text="hello",
            photo=[],
            document=None,
            reply_text=reply_text,
        ),
    )
    requested_users = []
    sent_inputs = []

    class StubSession:
        def send_stream(self, text):
            sent_inputs.append(text)
            return iter(
                [
                    SimpleNamespace(text="Hello"),
                    SimpleNamespace(text=" from Gaia"),
                ]
            )

    def get_session(user_id):
        requested_users.append(user_id)
        return StubSession()

    monkeypatch.setattr("gaia.messaging.telegram.get_or_create_session", get_session)

    await adapter._handle_message(update, None)

    assert requested_users == [12345]
    assert sent_inputs == ["hello"]
    reply_text.assert_awaited_once_with("Thinking...")
    assert _final_edits(streamed_reply) == [call("Hello from Gaia")]


def _final_edits(reply):
    """The edits after the first progress one."""
    return [c for c in reply.edit_text.await_args_list if c != call("Hello")]


def _streaming_adapter(monkeypatch):
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    streamed_reply = AsyncMock()
    reply_text = AsyncMock(return_value=streamed_reply)
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=12345),
        message=SimpleNamespace(
            chat_type="private",
            text="hello",
            photo=[],
            document=None,
            reply_text=reply_text,
        ),
    )

    class StubSession:
        def send_stream(self, text):
            yield SimpleNamespace(text="Hello")
            # Finish once "Hello" was shown, so the whole answer is one edit.
            deadline = time.monotonic() + 5
            while not streamed_reply.edit_text.await_count:
                assert time.monotonic() < deadline, "no progress edit"
                time.sleep(0.005)
            yield SimpleNamespace(text=" from Gaia")

    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session", lambda user_id: StubSession()
    )
    return adapter, streamed_reply, reply_text, update


@pytest.mark.asyncio
async def test_a_failed_final_edit_posts_a_warning(monkeypatch, caplog):
    """The user sees a failed answer without the answer or the API error repeated."""
    adapter, reply, reply_text, update = _streaming_adapter(monkeypatch)

    async def fail_final(text):
        if text == "Hello from Gaia":
            raise TelegramNetworkError("offline", method="editMessageText")

    reply.edit_text = AsyncMock(side_effect=fail_final)
    with caplog.at_level(logging.WARNING, logger="gaia.messaging.telegram"):
        await adapter._handle_message(update, None)

    assert _final_edits(reply) == [call("Hello from Gaia")] * 2
    assert reply_text.await_args_list == [
        call("Thinking..."),
        call(FINAL_DELIVERY_WARNING),
    ]
    assert any(
        record.levelno == logging.WARNING
        and "Final Telegram message failed" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_a_rate_limited_final_edit_waits_as_told_then_arrives(monkeypatch):
    adapter, reply, reply_text, update = _streaming_adapter(monkeypatch)
    waits = AsyncMock()
    monkeypatch.setattr("gaia.messaging.telegram.asyncio.sleep", waits)
    refusals = [17, 4]

    async def rate_limited(text):
        if text == "Hello from Gaia" and refusals:
            raise TelegramRetryAfter(
                "slow down", method="editMessageText", retry_after=refusals.pop(0)
            )

    reply.edit_text = AsyncMock(side_effect=rate_limited)
    await adapter._handle_message(update, None)

    assert waits.await_args_list == [call(17), call(4)]
    assert _final_edits(reply)[-1] == call("Hello from Gaia")
    assert reply_text.await_args_list == [call("Thinking...")]


@pytest.mark.asyncio
async def test_a_rate_limit_that_never_lifts_ends_in_the_warning(monkeypatch, caplog):
    adapter, reply, reply_text, update = _streaming_adapter(monkeypatch)

    async def rate_limited(text):
        if text == "Hello from Gaia":
            raise TelegramRetryAfter(
                "slow down", method="editMessageText", retry_after=200
            )

    monkeypatch.setattr("gaia.messaging.telegram.asyncio.sleep", AsyncMock())
    reply.edit_text = AsyncMock(side_effect=rate_limited)
    with caplog.at_level(logging.WARNING, logger="gaia.messaging.telegram"):
        await adapter._handle_message(update, None)

    assert len(_final_edits(reply)) == 2
    assert reply_text.await_args_list == [
        call("Thinking..."),
        call(FINAL_DELIVERY_WARNING),
    ]
    assert any(
        record.levelno == logging.WARNING and "rate limited" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_a_rejected_final_edit_does_not_ask_the_user_to_resend(
    monkeypatch, caplog
):
    """A permanent Telegram 400 needs a warning that does not advise retrying."""
    adapter, reply, reply_text, update = _streaming_adapter(monkeypatch)

    async def reject(text):
        if text == "Hello from Gaia":
            raise TelegramAPIError(
                "message too long",
                method="editMessageText",
                status_code=400,
                error_code=400,
                description="message is too long",
            )

    reply.edit_text = AsyncMock(side_effect=reject)
    with caplog.at_level(logging.WARNING, logger="gaia.messaging.telegram"):
        await adapter._handle_message(update, None)

    assert _final_edits(reply) == [call("Hello from Gaia")]
    assert reply_text.await_args_list == [
        call("Thinking..."),
        call(FINAL_CONTENT_WARNING),
    ]
    assert "resend" not in FINAL_CONTENT_WARNING.lower()
    assert "too long" not in FINAL_CONTENT_WARNING.lower()
    assert any(
        record.levelno == logging.WARNING and "was rejected" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_a_timeout_then_not_modified_counts_as_delivered(monkeypatch, caplog):
    """A lost timeout response must not turn an applied edit into a warning."""
    adapter, reply, reply_text, update = _streaming_adapter(monkeypatch)
    attempts = 0

    async def timeout_then_not_modified(text):
        nonlocal attempts
        if text == "Hello from Gaia":
            attempts += 1
            if attempts == 1:
                raise TelegramTimedOut("timeout", method="editMessageText")
            raise TelegramAPIError(
                "message is not modified",
                method="editMessageText",
                status_code=400,
                error_code=400,
                description="message is not modified",
            )

    reply.edit_text = AsyncMock(side_effect=timeout_then_not_modified)
    with caplog.at_level(logging.WARNING, logger="gaia.messaging.telegram"):
        await adapter._handle_message(update, None)

    assert _final_edits(reply) == [call("Hello from Gaia")] * 2
    assert reply_text.await_args_list == [call("Thinking...")]
    assert not any(
        record.levelno == logging.WARNING and "Final Telegram" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_a_failed_fallback_post_is_logged_and_raises(monkeypatch, caplog):
    """A warning that cannot be posted is not hidden from the bridge either."""
    adapter, reply, reply_text, update = _streaming_adapter(monkeypatch)

    async def fail_final(text):
        raise TelegramNetworkError("offline", method="editMessageText")

    async def fail_warning(text):
        if text == FINAL_DELIVERY_WARNING:
            raise TelegramNetworkError("offline", method="sendMessage")
        return reply

    reply.edit_text = AsyncMock(side_effect=fail_final)
    reply_text.side_effect = fail_warning
    with (
        caplog.at_level(logging.WARNING, logger="gaia.messaging.telegram"),
        pytest.raises(TelegramNetworkError),
    ):
        await adapter._handle_message(update, None)

    assert any(
        record.levelno == logging.WARNING
        and "Could not post the final Telegram warning" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_a_final_edit_retries_before_telling_the_user(monkeypatch):
    """A transient failure that clears on the final retry needs no fallback."""
    adapter, reply, reply_text, update = _streaming_adapter(monkeypatch)
    failed = False

    async def flaky_final(text):
        nonlocal failed
        if text == "Hello from Gaia" and not failed:
            failed = True
            raise TelegramNetworkError("offline", method="editMessageText")

    reply.edit_text = AsyncMock(side_effect=flaky_final)
    await adapter._handle_message(update, None)

    assert _final_edits(reply) == [call("Hello from Gaia")] * 2
    assert reply_text.await_args_list == [call("Thinking...")]


@pytest.mark.asyncio
async def test_a_mid_stream_edit_failure_stays_tolerant(monkeypatch, caplog):
    """A failed progress edit is not retried or reported as a final failure."""
    adapter, reply, reply_text, update = _streaming_adapter(monkeypatch)
    edited = threading.Event()

    class Session:
        def send_stream(self, text):
            yield SimpleNamespace(text="Hello")
            edited.wait(10)
            yield SimpleNamespace(text=" from Gaia")

    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session", lambda user_id: Session()
    )

    async def fail_first(text):
        if text == "Hello":
            edited.set()
            raise TelegramNetworkError("offline", method="editMessageText")

    reply.edit_text = AsyncMock(side_effect=fail_first)
    with caplog.at_level(logging.WARNING, logger="gaia.messaging.telegram"):
        await adapter._handle_message(update, None)

    assert reply.edit_text.await_args_list == [
        call("Hello"),
        call("Hello from Gaia"),
    ]
    assert reply_text.await_args_list == [call("Thinking...")]
    assert not any(
        record.levelno == logging.WARNING and "Final Telegram" in record.getMessage()
        for record in caplog.records
    )


def _assert_private_download(downloaded_file, folder, suffix):
    """The upload went to a fresh random name, never one built from its file id."""
    downloaded_file.download_to_drive.assert_awaited_once()
    path = Path(downloaded_file.download_to_drive.await_args.args[0])
    assert path.parent == folder
    assert path.name.startswith("gaia_telegram_") and path.suffix == suffix
    assert downloaded_file.file_id not in path.name
    assert not path.exists(), "the temp copy is removed after ingest"


@pytest.mark.asyncio
async def test_photo_ingest_is_included_in_session_input(monkeypatch, tmp_path):
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    streamed_reply = AsyncMock()
    reply_text = AsyncMock(return_value=streamed_reply)
    downloaded_file = SimpleNamespace(
        file_id="photo-1",
        download_to_drive=AsyncMock(),
    )
    photo = SimpleNamespace(get_file=AsyncMock(return_value=downloaded_file))
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=12345),
        message=SimpleNamespace(
            chat_type="private",
            text="What is shown here?",
            photo=[photo],
            document=None,
            reply_text=reply_text,
        ),
    )
    sent_inputs = []

    class StubSession:
        def send_stream(self, text):
            sent_inputs.append(text)
            return iter([SimpleNamespace(text="Description")])

    monkeypatch.setattr(
        "gaia.messaging.telegram.tempfile.gettempdir", lambda: str(tmp_path)
    )
    monkeypatch.setattr(
        "gaia.messaging.telegram.ingest_image_to_vlm",
        lambda path: {"status": "success", "text": "A red bicycle"},
    )
    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session", lambda user_id: StubSession()
    )

    await adapter._handle_message(update, None)

    _assert_private_download(downloaded_file, tmp_path, ".jpg")
    assert sent_inputs == [
        "What is shown here? [photo uploaded and processed] - A red bicycle"
    ]


@pytest.mark.asyncio
async def test_unread_document_does_not_send_the_caption_to_chat(monkeypatch, tmp_path):
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    streamed_reply = AsyncMock()
    reply_text = AsyncMock(return_value=streamed_reply)
    downloaded_file = SimpleNamespace(
        file_id="document-1",
        download_to_drive=AsyncMock(),
    )
    document = SimpleNamespace(
        file_name="notes.pdf", get_file=AsyncMock(return_value=downloaded_file)
    )
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=12345),
        message=SimpleNamespace(
            chat_type="private",
            text="Summarize this",
            photo=[],
            document=document,
            reply_text=reply_text,
        ),
    )
    sent_inputs = []

    class StubSession:
        def send_stream(self, text):
            sent_inputs.append(text)
            return iter([SimpleNamespace(text="Unable to index")])

    monkeypatch.setattr(
        "gaia.messaging.telegram.tempfile.gettempdir", lambda: str(tmp_path)
    )
    monkeypatch.setattr(
        "gaia.messaging.telegram.index_uploaded_document",
        lambda path, session: (False, ""),
    )
    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session", lambda user_id: StubSession()
    )

    await adapter._handle_message(update, None)

    _assert_private_download(downloaded_file, tmp_path, ".pdf")
    assert not sent_inputs
    reply_text.assert_awaited_once_with(
        telegram_module.DOCUMENT_NOT_READ_REPLY + telegram_module.DOCUMENT_NOT_READ_HINT
    )
    streamed_reply.edit_text.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error, says",
    [
        (
            ConnectionError("http://10.0.0.5:13305 refused the key"),
            "Check that GAIA works on your PC, then send it again.",
        ),
        (
            InsufficientMemoryError("http://10.0.0.5:13305 has 2 GB free"),
            "Your PC doesn't have enough free memory. Close some apps, "
            "then send the photo again.",
        ),
    ],
)
async def test_photo_ingest_failure_tells_the_sender_why(
    monkeypatch, tmp_path, error, says
):
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    streamed_reply = AsyncMock()
    reply_text = AsyncMock(return_value=streamed_reply)
    downloaded_file = SimpleNamespace(
        file_id="photo-2",
        download_to_drive=AsyncMock(),
    )
    photo = SimpleNamespace(get_file=AsyncMock(return_value=downloaded_file))
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=12345),
        message=SimpleNamespace(
            chat_type="private",
            text="Describe this",
            photo=[photo],
            document=None,
            reply_text=reply_text,
        ),
    )
    sent_inputs = []

    class StubSession:
        def send_stream(self, text):
            sent_inputs.append(text)
            return iter([SimpleNamespace(text="Unable to describe")])

    monkeypatch.setattr(
        "gaia.messaging.telegram.tempfile.gettempdir", lambda: str(tmp_path)
    )
    monkeypatch.setattr("gaia.messaging.ingest.VLMClient", MagicMock(side_effect=error))
    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session",
        lambda user_id: StubSession(),
    )

    await adapter._handle_message(update, None)

    _assert_private_download(downloaded_file, tmp_path, ".jpg")
    assert sent_inputs == []
    reply_text.assert_awaited_once_with(
        "I couldn't read that photo, so I didn't answer. " + says
    )


@pytest.mark.asyncio
async def test_document_ingest_success_is_included_in_session_input(
    monkeypatch, tmp_path
):
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    streamed_reply = AsyncMock()
    reply_text = AsyncMock(return_value=streamed_reply)
    downloaded_file = SimpleNamespace(
        file_id="document-2",
        download_to_drive=AsyncMock(),
    )
    document = SimpleNamespace(
        file_name="report.pdf", get_file=AsyncMock(return_value=downloaded_file)
    )
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=12345),
        message=SimpleNamespace(
            chat_type="private",
            text="Review this",
            photo=[],
            document=document,
            reply_text=reply_text,
        ),
    )
    sent_inputs = []

    class StubSession:
        def send_stream(self, text):
            sent_inputs.append(text)
            return iter([SimpleNamespace(text="Indexed")])

    monkeypatch.setattr(
        "gaia.messaging.telegram.tempfile.gettempdir", lambda: str(tmp_path)
    )
    monkeypatch.setattr(
        "gaia.messaging.telegram.index_uploaded_document",
        lambda path, session: (True, ""),
    )
    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session", lambda user_id: StubSession()
    )

    await adapter._handle_message(update, None)

    _assert_private_download(downloaded_file, tmp_path, ".pdf")
    assert sent_inputs == ["Review this [file indexed: report.pdf]"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "media_type", ["video", "voice", "audio", "sticker", "animation", "video_note"]
)
async def test_unsupported_media_type_replies_directly(monkeypatch, media_type):
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    reply_text = AsyncMock()
    media = {
        "video": None,
        "voice": None,
        "audio": None,
        "sticker": None,
        "animation": None,
        "video_note": None,
    }
    media[media_type] = SimpleNamespace(file_id=f"{media_type}-1")
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=12345),
        message=SimpleNamespace(
            chat_type="private",
            text="",
            photo=[],
            document=None,
            reply_text=reply_text,
            **media,
        ),
    )

    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session",
        lambda user_id: (_ for _ in ()).throw(
            AssertionError("unsupported media should not create a session")
        ),
    )

    await adapter._handle_message(update, None)

    reply_text.assert_awaited_once_with(
        "Unsupported media type — I can handle photos and documents."
    )


def _text_update(user_id, text, reply):
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        message=SimpleNamespace(
            chat_type="private",
            text=text,
            photo=[],
            document=None,
            reply_text=AsyncMock(return_value=reply),
        ),
    )


@pytest.mark.asyncio
async def test_a_reply_that_stops_streaming_is_stopped_and_frees_the_bot(monkeypatch):
    """Updates are handled one at a time, so a wedged reply held every chat."""
    release = threading.Event()
    closed = threading.Event()

    class WedgedSession:
        def send_stream(self, text):
            try:
                yield SimpleNamespace(text="Partial")
                release.wait(10)
                yield SimpleNamespace(text=" more")
            finally:
                closed.set()

    stuck_session = WedgedSession()
    monkeypatch.setitem(telegram_module._USER_SESSIONS, 1, stuck_session)
    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session",
        lambda uid: telegram_module._USER_SESSIONS[uid],
    )
    adapter = TelegramAdapter(token="t", allowed_users={1}, idle_limit=1.0)
    reply = AsyncMock()
    update = _text_update(1, "hello", reply)

    started = time.monotonic()
    await asyncio.wait_for(adapter._handle_message(update, None), timeout=8)
    assert time.monotonic() - started < 8

    final = reply.edit_text.await_args_list[-1].args[0]
    assert final.startswith("Partial\n\n")
    assert "without progress" in final
    assert "new conversation" in final
    # The stuck generation keeps its session; the next message gets a new one.
    assert 1 not in telegram_module._USER_SESSIONS

    # Once the stream yields again it is closed, not read further.
    release.set()
    assert await asyncio.to_thread(closed.wait, 5)
    assert all(" more" not in c.args[0] for c in reply.edit_text.await_args_list)


@pytest.mark.parametrize(
    "bad_value", [0, -1, float("nan"), float("inf"), float("-inf")]
)
def test_idle_limit_must_be_positive(bad_value):
    with pytest.raises(ValueError, match="idle_limit"):
        TelegramAdapter(token="t", allowed_users={1}, idle_limit=bad_value)


@pytest.mark.asyncio
async def test_a_turn_stopped_before_its_thread_ran_never_sends_later(monkeypatch):
    """The executor was busy, so the stopped turn's thread starts late. It must
    not then send the old question, nor touch the user's session."""
    from concurrent.futures import ThreadPoolExecutor

    sent = []

    class Session:
        def send_stream(self, text):
            sent.append(text)
            yield SimpleNamespace(text="ok")

    session = Session()
    monkeypatch.setitem(telegram_module._USER_SESSIONS, 1, session)
    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session",
        lambda uid: telegram_module._USER_SESSIONS[uid],
    )
    loop = asyncio.get_running_loop()
    pool = ThreadPoolExecutor(1)
    loop.set_default_executor(pool)
    gate = threading.Event()
    loop.run_in_executor(None, gate.wait)  # the one worker is held elsewhere

    adapter = TelegramAdapter(token="t", allowed_users={1}, idle_limit=0.3)
    old = _text_update(1, "old question", AsyncMock())
    await adapter._handle_message(old, None)
    gate.set()
    await asyncio.sleep(0.3)  # the stale generation gets its thread now
    await adapter._handle_message(_text_update(1, "new question", AsyncMock()), None)
    pool.shutdown(wait=True)

    assert sent == ["new question"]
    assert telegram_module._USER_SESSIONS[1] is session


def _document_update(file_id, file_name, download):
    downloaded_file = SimpleNamespace(file_id=file_id, download_to_drive=download)
    document = SimpleNamespace(
        file_name=file_name, get_file=AsyncMock(return_value=downloaded_file)
    )
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=12345),
        message=SimpleNamespace(
            chat_type="private",
            text="",
            photo=[],
            document=document,
            reply_text=AsyncMock(return_value=AsyncMock()),
        ),
    )


@pytest.mark.asyncio
async def test_document_is_indexed_into_the_users_own_session(monkeypatch, tmp_path):
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    written = []

    async def download(path):
        written.append(Path(path))
        Path(path).write_text("quarterly numbers")

    indexed = []

    class StubSession:
        rag_enabled = False

        def enable_rag(self, **rag_kwargs):
            self.rag_enabled = True
            return True

        def index_document(self, path):
            indexed.append((self, Path(path).read_text()))
            return {"success": True}

        def send_stream(self, text):
            return iter([SimpleNamespace(text="ok")])

    session = StubSession()
    monkeypatch.setattr(
        "gaia.agents.registry.machine_embedding_model", lambda: "embedder"
    )
    monkeypatch.setattr(
        "gaia.messaging.telegram.tempfile.gettempdir", lambda: str(tmp_path)
    )
    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session", lambda user_id: session
    )

    await adapter._handle_message(
        _document_update("document-3", "q3.txt", download), None
    )

    assert indexed == [(session, "quarterly numbers")]
    assert written[0].parent == tmp_path and "document-3" not in written[0].name
    assert not written[0].exists(), "the temp download was left behind"


@pytest.mark.asyncio
async def test_document_index_error_is_reported_and_download_removed(
    monkeypatch, tmp_path
):
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    written = []

    async def download(path):
        written.append(Path(path))
        Path(path).write_text("x")

    sent_inputs = []

    class StubSession:
        def send_stream(self, text):
            sent_inputs.append(text)
            return iter([SimpleNamespace(text="ok")])

    def boom(path, session):
        raise ImportError("RAG dependencies not installed")

    monkeypatch.setattr(
        "gaia.messaging.telegram.tempfile.gettempdir", lambda: str(tmp_path)
    )
    monkeypatch.setattr("gaia.messaging.telegram.index_uploaded_document", boom)
    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session", lambda user_id: StubSession()
    )

    update = _document_update("document-4", "bad.pdf", download)
    await adapter._handle_message(update, None)

    assert not sent_inputs
    update.message.reply_text.assert_awaited_once_with(
        telegram_module.DOCUMENT_NOT_READ_REPLY + telegram_module.DOCUMENT_NOT_READ_HINT
    )
    assert not written[0].exists()


@pytest.mark.asyncio
async def test_indexing_an_upload_runs_off_the_event_loop(monkeypatch, tmp_path):
    adapter = TelegramAdapter(token="fake-token", allowed_users={12345})
    index_threads = []

    def record_thread(path, session):
        index_threads.append(threading.get_ident())
        return True, ""

    class StubSession:
        def send_stream(self, text):
            return iter([SimpleNamespace(text="ok")])

    monkeypatch.setattr(
        "gaia.messaging.telegram.tempfile.gettempdir", lambda: str(tmp_path)
    )
    monkeypatch.setattr(
        "gaia.messaging.telegram.index_uploaded_document", record_thread
    )
    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session", lambda user_id: StubSession()
    )

    await adapter._handle_message(
        _document_update("document-5", "big.pdf", AsyncMock()), None
    )

    # A slow index on the loop thread would stall every other chat.
    assert index_threads and index_threads[0] != threading.get_ident()


@pytest.mark.parametrize(
    "file_name, suffix",
    [
        ("Report.PDF", ".pdf"),
        ("notes.txt", ".txt"),
        ("no_extension", ""),
        ("../../evil.pdf", ".pdf"),
        ("odd.p/df", ""),
        ("weird.p df", ""),
        (None, ""),
    ],
)
def test_a_document_keeps_a_safe_extension_so_rag_can_read_its_type(file_name, suffix):
    assert telegram_module._upload_suffix(file_name) == suffix


def _reasoning_session(chunks, finish_reason):
    """A real AgentSDK whose model streams *chunks* as Lemonade does."""
    from unittest.mock import MagicMock, patch

    from gaia.chat.sdk import AgentConfig, AgentSDK

    client = MagicMock()
    client.generate.side_effect = lambda *_a, **_k: iter(chunks)
    client.get_last_usage.return_value = None
    client.get_last_finish_reason.return_value = finish_reason
    client.get_last_reasoning.return_value = None
    with patch("gaia.chat.sdk.create_client", return_value=client):
        sdk = AgentSDK(AgentConfig(model="m", max_tokens=512))
    sdk.get_stats = lambda: {}
    return sdk


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chunks, finish_reason, final",
    [
        (
            ["<think>", "Reply with BANANA.\n", "</think>", "\n\nBAN", "ANA"],
            "stop",
            "BANANA",
        ),
        (["<think>", "Reply with BANANA.\n"], "length", None),
    ],
)
async def test_the_chat_never_shows_the_models_reasoning(
    monkeypatch, chunks, finish_reason, final
):
    adapter, reply, _reply_text, update = _streaming_adapter(monkeypatch)
    session = _reasoning_session(chunks, finish_reason)
    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session", lambda user_id: session
    )

    await adapter._handle_message(update, None)

    edits = [c.args[0] for c in reply.edit_text.await_args_list]
    assert edits, "the reply was never edited"
    assert all("think>" not in e and "Reply with" not in e for e in edits)
    assert "" not in edits  # the placeholder stays while the model reasons
    if final is not None:
        assert edits[-1] == final
    else:
        assert edits[-1].startswith("Error: ")
        assert "512-token budget" in edits[-1]


def _answering(monkeypatch, chunks):
    """``_streaming_adapter`` with a session that streams *chunks*."""
    adapter, reply, reply_text, update = _streaming_adapter(monkeypatch)

    class Session:
        def send_stream(self, text):
            for chunk in chunks:
                yield SimpleNamespace(text=chunk)

    monkeypatch.setattr(
        "gaia.messaging.telegram.get_or_create_session", lambda user_id: Session()
    )
    return adapter, reply, reply_text, update


@pytest.mark.asyncio
async def test_progress_edits_are_merged_not_sent_once_per_token(monkeypatch):
    """Telegram allows about one edit a second, far fewer than a model's tokens."""
    now = [0.0]

    def tokens():
        # 0.6 s on the adapter's clock, inside one edit interval. The real
        # sleep gives a broken pacer the chance to edit once per token.
        for i in range(60):
            time.sleep(0.01)
            now[0] += 0.01
            yield f"{i} "

    async def pause_on_the_fake_clock(finished, seconds):
        until = now[0] + seconds
        while now[0] < until and not finished.is_set():
            await asyncio.sleep(0.001)

    adapter, reply, _, update = _answering(monkeypatch, tokens())
    adapter._clock = lambda: now[0]
    adapter._pause_unless_done = pause_on_the_fake_clock
    await adapter._handle_message(update, None)

    edits = [c.args[0] for c in reply.edit_text.await_args_list]
    # At most one progress edit, then the whole answer.
    assert len(edits) <= 2
    assert edits[-1] == "".join(f"{i} " for i in range(60))


@pytest.mark.asyncio
async def test_a_slow_down_mid_stream_pauses_the_progress_edits(monkeypatch):
    monkeypatch.setattr("gaia.messaging.telegram.EDIT_INTERVAL", 0.01)

    def tokens():
        for i in range(30):
            time.sleep(0.01)
            yield f"{i} "

    adapter, reply, reply_text, update = _answering(monkeypatch, tokens())
    whole = "".join(f"{i} " for i in range(30))

    async def limited(text):
        if text != whole:
            raise TelegramRetryAfter("slow", method="editMessageText", retry_after=60)

    reply.edit_text = AsyncMock(side_effect=limited)
    await asyncio.wait_for(adapter._handle_message(update, None), timeout=10)

    assert reply.edit_text.await_count == 2, "it kept editing while told to wait"
    assert reply.edit_text.await_args == call(whole)
    assert reply_text.await_args_list == [call("Thinking...")]


def _sent(reply, reply_text):
    """The answer as the chat ends up showing it, message by message."""
    posted = [c.args[0] for c in reply_text.await_args_list[1:]]
    return [reply.edit_text.await_args.args[0], *posted]


@pytest.mark.asyncio
async def test_a_long_answer_arrives_whole_as_several_messages(monkeypatch):
    # Emoji count twice for Telegram, so len() alone would overfill a message.
    lines = [f"{i} " + "\U0001f600" * 40 + "\n" for i in range(150)]
    adapter, reply, reply_text, update = _answering(monkeypatch, lines)
    await adapter._handle_message(update, None)

    sent = _sent(reply, reply_text)
    assert len(sent) > 2
    for text in [c.args[0] for c in reply.edit_text.await_args_list] + sent:
        assert len(text.encode("utf-16-le")) // 2 <= TELEGRAM_MESSAGE_LIMIT
    assert "".join(sent) == "".join(lines)


def test_preview_uses_the_bounded_page_even_if_padding_is_discarded():
    preview = telegram_module._preview("ok" + " " * 5000)
    assert preview.strip() == "ok"
    assert telegram_module.telegram_length(preview) <= TELEGRAM_MESSAGE_LIMIT


@pytest.mark.asyncio
async def test_blank_pages_do_not_block_the_answer(monkeypatch):
    adapter, reply, reply_text, update = _answering(monkeypatch, [" " * 5000 + "done"])
    await adapter._handle_message(update, None)
    sent = _sent(reply, reply_text)
    assert len(sent) == 1
    assert sent[0].strip() == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["", " " * 9000], ids=["empty", "spaces"])
async def test_empty_answer_replaces_the_placeholder(monkeypatch, answer):
    adapter, reply, reply_text, update = _answering(monkeypatch, [answer])
    await adapter._handle_message(update, None)
    assert _sent(reply, reply_text) == ["The model returned no text."]


@pytest.mark.asyncio
async def test_reopened_fences_fit_in_utf16(monkeypatch):
    answer = "```" + "\U0001f600" * 17 + "\n" + "a" * 9000 + "\n```"
    adapter, reply, reply_text, update = _answering(monkeypatch, [answer])
    await adapter._handle_message(update, None)
    sent = _sent(reply, reply_text)
    assert all(
        telegram_module.telegram_length(s) <= TELEGRAM_MESSAGE_LIMIT for s in sent
    )
    assert all(s.count("```") == 2 for s in sent)
    assert sum(s.count("a") for s in sent) == 9000


@pytest.mark.asyncio
async def test_a_split_code_block_is_closed_and_reopened(monkeypatch):
    code = "".join(f"print({i})\n" for i in range(900))
    adapter, reply, reply_text, update = _answering(
        monkeypatch, ["Here:\n```python\n", code, "```\nDone."]
    )
    await adapter._handle_message(update, None)

    sent = _sent(reply, reply_text)
    assert len(sent) > 1
    assert all(text.count("```") % 2 == 0 for text in sent)
    assert all(text.startswith("```python\n") for text in sent[1:])
    assert sent[-1].endswith("Done.")


@pytest.mark.asyncio
async def test_a_rest_of_the_answer_that_cannot_be_sent_is_reported(monkeypatch):
    adapter, reply, reply_text, update = _answering(monkeypatch, ["word " * 2000])

    async def only_short(text):
        if text not in ("Thinking...", FINAL_DELIVERY_WARNING):
            raise TelegramNetworkError("offline", method="sendMessage")
        return reply

    reply_text.side_effect = only_short
    await adapter._handle_message(update, None)
    assert reply_text.await_args == call(FINAL_DELIVERY_WARNING)


@pytest.mark.asyncio
async def test_a_page_whose_send_timed_out_is_not_posted_twice(monkeypatch):
    """Telegram may have posted it before the reply was lost."""
    adapter, reply, reply_text, update = _answering(monkeypatch, ["word " * 2000])

    async def times_out(text):
        if text not in ("Thinking...", FINAL_DELIVERY_WARNING):
            raise TelegramTimedOut("timed out", method="sendMessage")
        return reply

    reply_text.side_effect = times_out
    await adapter._handle_message(update, None)
    sent = [c.args[0] for c in reply_text.await_args_list]
    assert len(sent) == len(set(sent)) == 3, "a page was posted again"
    assert sent[-1] == FINAL_DELIVERY_WARNING


def _bot_api(get_file, file_status=200):
    """A real client whose Telegram is a fake transport; records what was sent."""
    import json

    import httpx

    sent = []

    def handle(request):
        if "/file/bot" in request.url.path:
            return httpx.Response(file_status, content=b"gone")
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "getFile":
            return httpx.Response(get_file.get("error_code", 200), json=get_file)
        sent.append(json.loads(request.content)["text"])
        message = {"message_id": 9, "chat": {"id": 1, "type": "private"}}
        return httpx.Response(200, json={"ok": True, "result": message})

    return TelegramBotAPI("1:x", transport=httpx.MockTransport(handle)), sent


TOO_BIG = {
    "ok": False,
    "error_code": 400,
    "description": "Bad Request: file is too big",
}
FOUND = {"ok": True, "result": {"file_id": "f", "file_path": "docs/a.pdf"}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "attachment",
    [
        {"document": {"file_id": "f", "file_name": "a.pdf"}},
        {"photo": [{"file_id": "f"}]},
    ],
    ids=["document", "photo"],
)
@pytest.mark.parametrize(
    "get_file, file_status, said",
    [
        (TOO_BIG, 200, FILE_TOO_BIG_REPLY),
        ({"ok": True, "result": {"file_id": "f"}}, 200, FILE_TOO_BIG_REPLY),
        (FOUND, 404, DOWNLOAD_FAILED_REPLY),
    ],
    ids=["too-big", "no-path", "download-fails"],
)
async def test_an_upload_that_cannot_be_fetched_says_why(
    monkeypatch, tmp_path, attachment, get_file, file_status, said
):
    api, sent = _bot_api(get_file, file_status)
    monkeypatch.setattr(
        "gaia.messaging.telegram.tempfile.gettempdir", lambda: str(tmp_path)
    )

    def no_session(_user_id):
        raise AssertionError("the model was asked about a missing file")

    monkeypatch.setattr("gaia.messaging.telegram.get_or_create_session", no_session)
    adapter = TelegramAdapter(token="1:x", allowed_users={1})
    message = {
        "message_id": 5,
        "from": {"id": 1},
        "chat": {"id": 1, "type": "private"},
        "caption": "Summarize this",
        **attachment,
    }
    update = TelegramUpdate(api, {"update_id": 1, "message": message})

    await adapter._handle_message(update, None)
    await api.aclose()

    assert sent == [said]
    assert list(tmp_path.iterdir()) == [], "the temp file was left behind"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure, remedy",
    [
        (None, "Send the file again with your question"),
        ({}, "Send the file again with your question"),
        ({"embedder_missing": True}, "Send the file again with your question"),
        ({"empty_file": True}, "file is empty"),
        ({"pdf_status": "encrypted"}, "unlocked copy"),
        ({"pdf_status": "empty"}, "searchable copy"),
        ({"error_type": "no_text"}, "searchable copy"),
        ({"xlsx_status": "empty_file"}, "no cell values"),
        (
            {"error_type": "embedding_unavailable", "embedder_missing": True},
            "gaia init --download-model",
        ),
        (
            {"error_type": "embedding_unavailable", "lemonade_unreachable": True},
            "couldn't reach Lemonade Server",
        ),
        (
            {"error_type": "embedding_unavailable", "embedder_busy": True},
            "didn't answer in time",
        ),
        ({"error_type": "embedding_unavailable"}, "Document search failed"),
    ],
)
async def test_failed_document_gets_one_explanation_without_a_chat(
    monkeypatch, tmp_path, failure, remedy
):
    from gaia.llm.lemonade_client import DEFAULT_EMBEDDING_MODEL

    api, sent = _bot_api(FOUND)
    adapter = TelegramAdapter(token="1:x", allowed_users={1})
    monkeypatch.setattr(telegram_module.tempfile, "gettempdir", lambda: str(tmp_path))
    attempts = []
    indexed = []
    prompts = []

    class Session:
        rag_enabled = True

        rag = SimpleNamespace(
            config=SimpleNamespace(
                embedding_model=DEFAULT_EMBEDDING_MODEL, base_url=None
            )
        )

        def index_document(self, path):
            indexed.append(Path(path).read_bytes())
            return {
                "success": False,
                "error": "PRIVATE /local/path http://server",
                **failure,
            }

        def send_stream(self, text):
            prompts.append(text)
            return iter([SimpleNamespace(text="answer without the file")])

    def session(user_id):
        attempts.append(user_id)
        if failure is None:
            raise RuntimeError("PRIVATE local setup failed")
        return Session()

    monkeypatch.setattr(telegram_module, "get_or_create_session", session)
    message = {
        "message_id": 5,
        "from": {"id": 1},
        "chat": {"id": 1, "type": "private"},
        "caption": "Summarize this",
        "document": {"file_id": "f", "file_name": "report.pdf"},
    }
    try:
        update = TelegramUpdate(api, {"update_id": 1, "message": message})
        await adapter._handle_message(update, None)
    finally:
        await api.aclose()

    assert attempts == [1]
    assert indexed == ([b"gone"] if failure is not None else [])
    assert not prompts
    assert len(sent) == 1
    assert sent[0].startswith("I couldn't read that file, so I didn't answer.")
    assert remedy in sent[0]
    assert "PRIVATE" not in sent[0] and "/local/path" not in sent[0]
    assert "http://server" not in sent[0]
    assert list(tmp_path.iterdir()) == []
