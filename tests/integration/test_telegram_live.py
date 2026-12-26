# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A Telegram message reaches a real model and its streamed answer comes back.

The adapter's tests fake the model, so none could see a real model's stream
fail to reach the chat. This runs the real adapter, poll loop and Bot API client
against a fake Bot API on 127.0.0.1 (no Telegram account), hands it one message
from an allowed user, and checks the model's answer is what the chat is left
showing.

Opt in with GAIA_RUN_TELEGRAM_LIVE=1. It needs a running Lemonade with the model
downloaded: Gemma-4-E4B by default, or the one GAIA_TELEGRAM_LIVE_MODEL names.
"""

import asyncio
import http.server
import json
import os
import re
import secrets
import threading
import time

import pytest

from gaia.llm.reasoning import strip_reasoning

pytestmark = pytest.mark.skipif(
    os.environ.get("GAIA_RUN_TELEGRAM_LIVE") != "1",
    reason="set GAIA_RUN_TELEGRAM_LIVE=1 to answer a Telegram message with a real model",
)

MODEL = os.environ.get("GAIA_TELEGRAM_LIVE_MODEL") or "Gemma-4-E4B-it-GGUF"
USER = 424242
#: A model load and one short answer.
ANSWER_SECONDS = 10 * 60
ASK = "Reply with only these three words:"
#: Plain words: a small model miscopies a random code often enough to fail the run.
WORDS = "apple bridge candle dolphin forest garden hammer island".split()
WORDS += "kettle lemon mirror orange pencil river saddle window".split()


def answers(text: str, word: str) -> bool:
    """Whether *text* gives the words in any case, not the question sent back."""
    said = strip_reasoning(text).casefold()
    in_order = " ".join(re.findall(r"[a-z]+", said))
    return word in in_order and ASK.casefold() not in said


class FakeBotAPI:
    """The few Bot API methods the adapter calls, with what it sent kept."""

    def __init__(self, text: str):
        self.lock = threading.Lock()
        self.pending = [
            {
                "update_id": 1,
                "message": {
                    "message_id": 10,
                    "date": int(time.time()),
                    "chat": {"id": USER, "type": "private"},
                    "from": {"id": USER, "is_bot": False, "first_name": "Test"},
                    "text": text,
                },
            }
        ]
        #: The chat as Telegram would show it: message id -> latest text.
        self.chat = {}
        self.next_id = 100

    def handle(self, method: str, payload: dict):
        with self.lock:
            if method == "getMe":
                return {"id": 1, "is_bot": True, "username": "gaia_live_test_bot"}
            if method == "deleteWebhook":
                return True
            if method == "getUpdates":
                offset = payload.get("offset") or 0
                ready = [u for u in self.pending if u["update_id"] >= offset]
                self.pending = ready
                return ready
            if method == "sendMessage":
                self.next_id += 1
                self.chat[self.next_id] = payload["text"]
                return self._message(self.next_id, payload)
            if method == "editMessageText":
                self.chat[payload["message_id"]] = payload["text"]
                return self._message(payload["message_id"], payload)
        raise AssertionError(f"the adapter called an unexpected method: {method}")

    @staticmethod
    def _message(message_id: int, payload: dict) -> dict:
        return {
            "message_id": message_id,
            "date": int(time.time()),
            "chat": {"id": payload["chat_id"], "type": "private"},
            "text": payload["text"],
        }

    def shown(self) -> list:
        with self.lock:
            return list(self.chat.values())


@pytest.fixture
def bot_api():
    word = " ".join(secrets.SystemRandom().sample(WORDS, 3))
    fake = FakeBotAPI(f"{ASK} {word}")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            method = self.path.rsplit("/", 1)[-1]
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
            if method == "getUpdates" and not fake.pending:
                # Long poll: hold an empty answer briefly, as Telegram does.
                time.sleep(1)
            body = json.dumps({"ok": True, "result": fake.handle(method, payload)})
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body.encode())
            except ConnectionError:
                # The test closed the client while a long poll was held open.
                return

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", fake, word
    finally:
        server.shutdown()
        server.server_close()


async def _serve_until_answered(adapter, fake: FakeBotAPI, word: str) -> list:
    poll = asyncio.create_task(adapter._poll())  # pylint: disable=protected-access
    try:
        deadline = time.monotonic() + ANSWER_SECONDS
        while time.monotonic() < deadline and not poll.done():
            shown = fake.shown()
            # The adapter edits a failed turn's reply to "Error: ..." and stops.
            # Reasoning that repeats the word is not the answer: wait past it.
            if any(answers(t, word) or t.startswith("Error") for t in shown):
                # Let the stream's last edit land before reading the chat.
                await asyncio.sleep(3)
                break
            await asyncio.sleep(1)
        if poll.done():
            poll.result()
    finally:
        poll.cancel()
        try:
            await poll
        except asyncio.CancelledError:
            pass
        await adapter.api.aclose()
    return fake.shown()


def test_a_telegram_message_is_answered_by_a_real_model(bot_api, monkeypatch):
    from gaia.messaging import telegram
    from gaia.messaging.telegram_api import TelegramBotAPI

    base_url, fake, word = bot_api
    monkeypatch.setattr(telegram, "resolve_default_chat_model", lambda: MODEL)
    monkeypatch.setattr(telegram, "_USER_SESSIONS", {})
    token = "123456:" + "A" * 35
    adapter = telegram.TelegramAdapter(token, allowed_users={USER})
    adapter.api = TelegramBotAPI(token, base_url=base_url)

    shown = asyncio.run(_serve_until_answered(adapter, fake, word))

    assert shown, "the adapter never replied in the chat"
    final = shown[-1]
    assert "think>" not in final, f"the model's reasoning reached the chat: {final!r}"
    assert answers(final, word) and not final.startswith("Error"), (
        f"the chat was left showing {final!r}, not the model's answer "
        f"{word}; every message: {shown}"
    )
